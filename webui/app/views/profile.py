"""The signed-in user's own account."""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import audit
from ..database import get_session
from ..security import (
    current_user,
    flash_errors,
    hash_password,
    invalidate_sessions,
    keep_this_session,
    login_required,
    password_problems,
    verify_password,
)
from ..services import tokens as token_service
from ..services.errors import ServiceError

bp = Blueprint("profile", __name__, url_prefix="/profile")


# A rejected password change lands back on the profile with its window open.
_PASSWORD_ANCHOR = "change-password"


def _render(user):
    return render_template(
        "profile.html",
        user=user,
        history=audit.recent(25, actor_id=user.id),
        api_enabled=current_app.config.get("API_ENABLED", True),
    )


def _render_tokens(user, **extra):
    return render_template(
        "profile_tokens.html",
        user=user,
        api_docs_enabled=current_app.config.get("API_DOCS_ENABLED", True),
        api_max_days=current_app.config.get("API_TOKEN_MAX_DAYS", 365),
        tokens=token_service.list_tokens(user),
        **extra,
    )


@bp.route("/")
@login_required
def index():
    return _render(current_user())


@bp.route("/tokens")
@login_required
def tokens():
    if not current_app.config.get("API_ENABLED", True):
        abort(404)
    return _render_tokens(current_user())


@bp.route("/tokens", methods=["POST"])
@login_required
def create_token():
    """Create an API token and show it once.

    The page is rendered directly rather than after a redirect: the value
    would otherwise have to wait in the session cookie, which is signed but
    not encrypted.
    """
    user = current_user()
    assert user is not None
    if not current_app.config.get("API_ENABLED", True):
        abort(404)
    raw_days = (request.form.get("days") or "").strip()
    try:
        days = int(raw_days) if raw_days else None
    except ValueError:
        days = -1
    try:
        result = token_service.create_token(
            user,
            name=request.form.get("name") or "",
            scope=request.form.get("scope") or "read",
            days=days,
        )
    except ServiceError as exc:
        flash_errors(exc.messages)
        return redirect(url_for("profile.tokens"))
    response = make_response(
        _render_tokens(user, new_token=result.value, new_token_name=result.token.name)
    )
    # Never cache a page that carries a secret.
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/tokens/<int:token_id>/revoke", methods=["POST"])
@login_required
def revoke_token(token_id: int):
    user = current_user()
    assert user is not None
    try:
        result = token_service.revoke_token(user, token_id)
    except ServiceError as exc:
        flash_errors(exc.messages)
    else:
        for message, category in result.notices:
            flash(message, category)
    return redirect(url_for("profile.tokens"))


@bp.route("/", methods=["POST"])
@login_required
def update():
    user = current_user()
    assert user is not None

    if not user.is_local:
        # Name and e-mail are overwritten from the directory on every sign-in,
        # so letting them be edited here would be misleading.
        flash(
            "Your name and e-mail address come from your identity provider and "
            "cannot be changed here.",
            "warning",
        )
        return redirect(url_for("profile.index"))

    user.display_name = (request.form.get("display_name") or "").strip()[:190]
    user.email = (request.form.get("email") or "").strip()[:254]
    get_session().commit()
    audit.record("profile.update", target=user.username, actor=user)
    flash("Your profile has been saved.", "success")
    return redirect(url_for("profile.index"))


@bp.route("/password", methods=["POST"])
@login_required
def change_password():
    user = current_user()
    assert user is not None

    if not user.is_local:
        flash("Your password is managed by your identity provider.", "warning")
        return redirect(url_for("profile.index"))

    current = request.form.get("current_password") or ""
    new = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""

    if not verify_password(user, current):
        audit.record("profile.password_change", target=user.username, actor=user, success=False)
        flash("Your current password is not correct.", "danger")
        return redirect(url_for("profile.index", _anchor=_PASSWORD_ANCHOR))

    if new != confirm:
        flash("The new passwords do not match.", "danger")
        return redirect(url_for("profile.index", _anchor=_PASSWORD_ANCHOR))

    problems = password_problems(new, user.username)
    if problems:
        flash_errors(problems)
        return redirect(url_for("profile.index", _anchor=_PASSWORD_ANCHOR))

    user.password_hash = hash_password(new)
    # Anyone holding an older cookie or an API token is locked out; this
    # browser stays in.
    invalidate_sessions(user)
    token_service.revoke_all(user)
    get_session().commit()
    keep_this_session(user)
    audit.record("profile.password_change", target=user.username, actor=user)
    flash("Your password has been changed.", "success")
    return redirect(url_for("profile.index"))
