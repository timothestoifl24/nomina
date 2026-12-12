"""First-launch setup wizard.

Step 1 creates the first administrator (guarded by the setup token, see
``firstrun.py``) and signs them in. Steps 2 and 3 are ordinary admin pages
that only make sense straight after: name the instance, then point at the
first zone. Once anyone exists, step 1 is gone for good -- it answers 404.
"""

from __future__ import annotations

import logging

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from .. import audit, firstrun, runtime_settings
from ..config import AUTH_LOCAL, ROLE_ADMIN
from ..database import get_session
from ..models import User
from ..security import admin_required, hash_password, login_user, password_problems

log = logging.getLogger(__name__)

bp = Blueprint("setup", __name__, url_prefix="/setup")

SESSION_WIZARD = "setup_wizard"
USERNAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")


@bp.route("/", methods=["GET", "POST"])
def admin():
    if not firstrun.setup_required():
        abort(404)

    # Normally issued by `app.cli init` at container start; this covers a
    # panel started some other way (flask run, tests) so setup is never stuck.
    fresh = firstrun.ensure_setup_token()
    if fresh:
        firstrun.announce_setup_token(fresh, current_app.config.get("BASE_URL", ""))

    form = {"username": "admin", "email": "", "display_name": ""}
    if request.method == "POST":
        form = {
            "username": (request.form.get("username") or "").strip().lower(),
            "email": (request.form.get("email") or "").strip(),
            "display_name": (request.form.get("display_name") or "").strip(),
        }
        password = request.form.get("password") or ""
        confirm = request.form.get("password_confirm") or ""
        token = request.form.get("setup_token") or ""

        errors: list[str] = []
        if not firstrun.verify_setup_token(token):
            errors.append(
                "That setup token is not right. Copy it from the container log "
                "(docker compose logs app); it changes on every restart."
            )
        if not form["username"] or not set(form["username"]) <= USERNAME_CHARS:
            errors.append("Use letters, digits, dots, dashes or underscores for the username.")
        if form["email"] and "@" not in form["email"]:
            errors.append("That email address does not look right.")
        if password != confirm:
            errors.append("The two passwords do not match.")
        errors.extend(password_problems(password, form["username"]))

        if errors:
            for message in errors:
                flash(message, "danger")
            if errors and not firstrun.verify_setup_token(token):
                log.warning("setup attempt with a wrong token from %s", request.remote_addr)
            return render_template("setup/admin.html", form=form, step=1), 400

        db = get_session()
        user = User(
            username=form["username"],
            email=form["email"],
            display_name=form["display_name"] or "Administrator",
            auth_source=AUTH_LOCAL,
            password_hash=hash_password(password),
            role=ROLE_ADMIN,
            is_active=True,
        )
        db.add(user)
        db.commit()
        firstrun.clear_setup_token()
        audit.record("setup.admin_created", target=user.username, actor=user)
        log.info("setup: created the first administrator %r", user.username)
        if current_app.config.get("API_ENABLED", True) and current_app.config.get(
            "API_BOOTSTRAP_TOKEN"
        ):
            from ..services import tokens

            tokens.bootstrap(current_app.config)

        login_user(user)
        session[SESSION_WIZARD] = True
        return redirect(url_for("setup.instance"))

    return render_template("setup/admin.html", form=form, step=1)


@bp.route("/instance", methods=["GET", "POST"])
@admin_required
def instance():
    if not session.get(SESSION_WIZARD):
        return redirect(url_for("dashboard.index"))

    form = {
        "site_name": runtime_settings.site_name(),
        "nameservers": "\n".join(runtime_settings.default_nameservers()),
    }
    if request.method == "POST":
        site_name = (request.form.get("site_name") or "").strip()[:80]
        nameservers = [
            line.strip().rstrip(".") + "."
            for line in (request.form.get("nameservers") or "").replace(",", "\n").splitlines()
            if line.strip()
        ]
        if site_name:
            runtime_settings.put(runtime_settings.SITE_NAME, site_name)
        runtime_settings.put(runtime_settings.DEFAULT_NAMESERVERS, ",".join(nameservers))
        audit.record("setup.instance", detail=f"site name {site_name!r}")
        return redirect(url_for("setup.done"))

    return render_template("setup/instance.html", form=form, step=2)


@bp.route("/done")
@admin_required
def done():
    if not session.pop(SESSION_WIZARD, None):
        return redirect(url_for("dashboard.index"))
    flash("Your instance is ready.", "success")
    return render_template("setup/done.html", step=3)
