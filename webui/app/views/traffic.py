"""Traffic: everything dnsdist does, managed from the panel.

Operators can look; changes need an administrator. The rules, and the
validate-then-commit path every change takes, live in
:mod:`app.services.traffic`; these views read the form, call the service and
turn its result into flashes, a redirect or a page.
"""

from __future__ import annotations

import logging
import os

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from .. import dnsdist_managed as dm
from ..security import admin_required, current_user, operator_required
from ..services import traffic as service
from ..services._common import Outcome
from ..services.errors import NotFound, ServiceError, ValidationError
from ._common import abort_on_access, flash_error, flash_notices

log = logging.getLogger(__name__)

bp = Blueprint("traffic", __name__, url_prefix="/traffic")

TABS = (
    ("overview", "Overview", "fa-solid fa-chart-line"),
    ("pools", "Load balancing", "fa-solid fa-scale-balanced"),
    ("rules", "Rules", "fa-solid fa-filter"),
    ("blocklists", "Blocklists", "fa-solid fa-ban"),
    ("protection", "Protection", "fa-solid fa-shield-halved"),
    ("encrypted", "Encrypted DNS", "fa-solid fa-lock"),
    ("logging", "Logging & metrics", "fa-solid fa-chart-column"),
    ("advanced", "Advanced", "fa-solid fa-code"),
)

#: Kept here under its old name for existing imports.
_dnscrypt_stamp = service.dnscrypt_stamp
CONSOLE_VIEWS = service.CONSOLE_VIEWS


@bp.context_processor
def _tabs() -> dict:
    return {"traffic_tabs": TABS}


def _config():
    return current_app.config


def _form_int(name: str, default: int | None = 0) -> int | None:
    try:
        return int(request.form.get(name, default) or default)
    except (TypeError, ValueError):
        return default


def _form_bool(name: str) -> bool:
    return request.form.get(name) in ("1", "on", "true", "yes")


def _run(call, *args, **kwargs) -> Outcome | None:
    """Call a service write, flashing its notices or its error."""
    try:
        result = call(current_user(), *args, **kwargs)
    except ServiceError as exc:
        abort_on_access(exc)
        flash_error(exc)
        return None
    flash_notices(result)
    return result


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


@bp.route("/")
@operator_required
def overview():
    page = service.overview(current_user())
    return render_template(
        "traffic/overview.html",
        active="overview",
        error=page.error,
        stats=page.stats,
        cache_rate=page.cache_rate,
        servers=page.servers,
        frontends=page.frontends,
        rules=page.rules,
        dynblocks=page.dynblocks,
    )


@bp.route("/console/<view>")
@operator_required
def console_view(view: str):
    """Read-only console output for the overview's live panels."""
    try:
        output = service.console_view(current_user(), view, request.args.get("q") or "")
    # Fixed texts only: exception messages are logged, never sent back.
    except ValidationError:
        return jsonify({"error": "Enter a name, an address or a network."}), 400
    except NotFound:
        return jsonify({"error": "There is no such console view."}), 404
    except ServiceError as exc:
        abort_on_access(exc)
        log.warning("console view %s failed: %s", view, exc)
        return jsonify({"error": "The dnsdist console could not be read; see the panel log."}), 502
    return jsonify({"output": output})


@bp.route("/dynblocks/clear", methods=["POST"])
@admin_required
def clear_dynblocks():
    _run(service.clear_dynblocks)
    return redirect(url_for("traffic.overview"))


@bp.route("/dynblocks/add", methods=["POST"])
@admin_required
def add_dynblock():
    _run(
        service.add_dynblock,
        request.form.get("network", ""),
        request.form.get("seconds", 3600),
    )
    return redirect(url_for("traffic.overview"))


# ---------------------------------------------------------------------------
# Pools and backends
# ---------------------------------------------------------------------------


@bp.route("/pools")
@operator_required
def pools():
    page = service.pools(current_user())
    flash_notices(page.notices)
    return render_template(
        "traffic/pools.html",
        active="pools",
        pools=page.pools,
        backends=page.backends,
        live=page.live,
        policies=dm.POLICIES,
        health_modes=dm.HEALTH_MODES,
        transports=dm.TRANSPORTS,
    )


@bp.route("/pools/save", methods=["POST"])
@admin_required
def save_pool():
    form = request.form
    _run(
        service.save_pool,
        name=form.get("name") or "",
        original=form.get("original") or "",
        description=form.get("description") or "",
        policy=form.get("policy") or "",
        cache_size=_form_int("cache_size"),
        cache_max_ttl=_form_int("cache_max_ttl", 86400),
        cache_min_ttl=_form_int("cache_min_ttl"),
        failover_pool=form.get("failover_pool") or "",
    )
    return redirect(url_for("traffic.pools"))


@bp.route("/pools/<name>/delete", methods=["POST"])
@admin_required
def delete_pool(name: str):
    _run(service.delete_pool, name)
    return redirect(url_for("traffic.pools"))


@bp.route("/backends/save", methods=["POST"])
@admin_required
def save_backend():
    form = request.form
    _run(
        service.save_backend,
        backend_id=_form_int("id"),
        pool=form.get("pool") or "",
        address=form.get("address", ""),
        name=form.get("name") or "",
        enabled=_form_bool("enabled"),
        weight=_form_int("weight", 1),
        order=_form_int("order", 1),
        transport=form.get("transport") or "",
        tls_subject=form.get("tls_subject") or "",
        doh_path=form.get("doh_path") or "",
        tls_verify=_form_bool("tls_verify"),
        health_mode=form.get("health_mode") or "",
        check_name=form.get("check_name") or "",
        check_interval=_form_int("check_interval", 1),
        max_in_flight=_form_int("max_in_flight"),
        use_client_subnet=_form_bool("use_client_subnet"),
    )
    return redirect(url_for("traffic.pools"))


@bp.route("/backends/<int:backend_id>/<op>", methods=["POST"])
@admin_required
def backend_op(backend_id: int, op: str):
    _run(service.backend_op, backend_id, op)
    return redirect(url_for("traffic.pools"))


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


@bp.route("/rules")
@operator_required
def rules():
    page = service.rules(current_user(), request.args.get("edit", type=int))
    return render_template(
        "traffic/rules.html",
        active="rules",
        query_rules=page.query_rules,
        response_rules=page.response_rules,
        edit=page.edit,
        query_matches=dm.QUERY_MATCHES,
        response_matches=dm.RESPONSE_MATCHES,
        query_actions=dm.QUERY_ACTIONS,
        response_actions=dm.RESPONSE_ACTIONS,
        pools=page.pools,
    )


@bp.route("/rules/save", methods=["POST"])
@admin_required
def save_rule():
    form = request.form
    matches = []
    for index in range(4):
        kind = form.get(f"match_type_{index}") or ""
        if kind:
            matches.append(
                {"type": kind, "value": (form.get(f"match_value_{index}") or "").strip()}
            )
    _run(
        service.save_rule,
        rule_id=_form_int("id"),
        direction=form.get("direction") or "",
        matches=matches,
        action=form.get("action") or "",
        action_value=form.get("action_value") or "",
        description=form.get("description") or "",
        enabled=_form_bool("enabled"),
    )
    return redirect(url_for("traffic.rules"))


@bp.route("/rules/<int:rule_id>/<op>", methods=["POST"])
@admin_required
def rule_op(rule_id: int, op: str):
    _run(service.rule_op, rule_id, op)
    return redirect(url_for("traffic.rules"))


# ---------------------------------------------------------------------------
# Blocklists
# ---------------------------------------------------------------------------


@bp.route("/blocklists")
@operator_required
def blocklists():
    page = service.blocklists(current_user(), request.args.get("edit", type=int))
    return render_template(
        "traffic/blocklists.html",
        active="blocklists",
        items=page.items,
        edit=page.edit,
        actions=dm.BLOCK_ACTIONS,
    )


@bp.route("/blocklists/save", methods=["POST"])
@admin_required
def save_blocklist():
    form = request.form
    _run(
        service.save_blocklist,
        item_id=_form_int("id"),
        name=form.get("name") or "",
        kind=form.get("kind") or "",
        source=form.get("source") or "",
        url=form.get("url") or "",
        entries=form.get("entries") or "",
        list_format=form.get("list_format") or "",
        action=form.get("action") or "",
        action_value=form.get("action_value") or "",
        refresh_hours=_form_int("refresh_hours", 24),
        enabled=_form_bool("enabled"),
    )
    return redirect(url_for("traffic.blocklists"))


@bp.route("/blocklists/<int:item_id>/<op>", methods=["POST"])
@admin_required
def blocklist_op(item_id: int, op: str):
    _run(service.blocklist_op, item_id, op)
    return redirect(url_for("traffic.blocklists"))


# ---------------------------------------------------------------------------
# Settings pages: protection and logging
# ---------------------------------------------------------------------------


def _require_admin() -> None:
    if not current_user().is_admin:
        abort(403)


@bp.route("/protection", methods=["GET", "POST"])
@operator_required
def protection():
    if request.method == "POST":
        _require_admin()
        _run(
            service.save_protection,
            dyn_enabled=_form_bool("dyn_enabled"),
            limits={key: _form_int(key, None) for key in service.DYNBLOCK_LIMITS},
            dyn_action=request.form.get("dyn_action") or "",
            exclude=request.form.get("exclude", ""),
            truncate_any_udp=_form_bool("truncate_any_udp"),
            refuse_unknown_opcodes=_form_bool("refuse_unknown_opcodes"),
            ecs_v4=_form_int("ecs_v4", 24),
            ecs_v6=_form_int("ecs_v6", 56),
        )
        return redirect(url_for("traffic.protection"))
    return render_template(
        "traffic/protection.html", active="protection", settings=service.settings(current_user())
    )


@bp.route("/logging", methods=["GET", "POST"])
@operator_required
def logging_page():
    if request.method == "POST":
        _require_admin()
        _run(
            service.save_logging,
            dnstap=request.form.get("dnstap") or "",
            protobuf=request.form.get("protobuf") or "",
            sample=_form_int("sample", 100),
            responses=_form_bool("responses"),
            identity=request.form.get("identity") or "",
        )
        return redirect(url_for("traffic.logging_page"))
    base = (_config().get("BASE_URL") or request.host_url.rstrip("/")).rstrip("/")
    return render_template(
        "traffic/logging.html",
        active="logging",
        settings=service.settings(current_user()),
        metrics_urls=[
            f"{base}{url_for('traffic_metrics.metrics', target=t)}" for t in METRICS_TARGETS
        ],
        metrics_enabled=bool(_config().get("METRICS_TOKEN")),
        carbon=os.environ.get("DNSDIST_CARBON_SERVER", ""),
        snmp=os.environ.get("DNSDIST_SNMP", "false"),
    )


# ---------------------------------------------------------------------------
# Encrypted DNS
# ---------------------------------------------------------------------------


@bp.route("/encrypted", methods=["GET", "POST"])
@operator_required
def encrypted():
    if request.method == "POST":
        _require_admin()
        _run(service.request_acme_renewal)
        return redirect(url_for("traffic.encrypted"))

    page = service.encrypted(current_user(), request.args.get("host") or request.host.split(":")[0])
    return render_template(
        "traffic/encrypted.html",
        active="encrypted",
        listeners=page.listeners,
        source=page.source,
        cert=page.cert,
        acme_domains=page.acme_domains,
        acme_challenge=page.acme_challenge,
        acme_log=page.acme_log,
        stamp=page.stamp,
        doh_paths=page.doh_paths,
    )


# ---------------------------------------------------------------------------
# Advanced: custom Lua
# ---------------------------------------------------------------------------


@bp.route("/advanced", methods=["GET", "POST"])
@operator_required
def advanced():
    if request.method == "POST":
        _require_admin()
        _run(
            service.save_lua,
            request.form.get("content") or "",
            request.form.get("note") or "",
        )
        return redirect(url_for("traffic.advanced"))
    page = service.advanced(current_user())
    return render_template(
        "traffic/advanced.html",
        active="advanced",
        revisions=page.revisions,
        current=page.current,
        managed=page.managed,
    )


@bp.route("/advanced/<int:revision_id>/restore", methods=["POST"])
@admin_required
def restore_lua(revision_id: int):
    _run(service.restore_lua, revision_id)
    return redirect(url_for("traffic.advanced"))


# ---------------------------------------------------------------------------
# Prometheus
# ---------------------------------------------------------------------------

METRICS_TARGETS = ("dnsdist", "recursor", "authoritative")
metrics_bp = Blueprint("traffic_metrics", __name__)


@metrics_bp.route("/metrics/<target>")
def metrics(target: str):
    """Prometheus metrics of each server, behind a bearer token.

    dnsdist and both PowerDNS servers only listen on loopback; the panel
    fetches their /metrics with their API keys and passes the text on, so
    one published port and one token cover all three.
    """
    import hmac

    import requests

    config = _config()
    token = config.get("METRICS_TOKEN") or ""
    supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not token or not hmac.compare_digest(token, supplied):
        abort(401)
    sources = {
        "dnsdist": (config.get("DNSDIST_API_URL"), config.get("DNSDIST_API_KEY")),
        "recursor": (config.get("RECURSOR_API_URL"), config.get("RECURSOR_API_KEY")),
        "authoritative": (config.get("PDNS_API_URL"), config.get("PDNS_API_KEY")),
    }
    if target not in sources or not sources[target][0]:
        abort(404)
    base, key = sources[target]
    try:
        upstream = requests.get(f"{base}/metrics", headers={"X-API-Key": key or ""}, timeout=10)
        upstream.raise_for_status()
    except requests.RequestException as exc:
        log.warning("%s metrics could not be fetched: %s", target, exc)
        return "# metrics unavailable\n", 502, {"Content-Type": "text/plain"}
    return upstream.text, 200, {"Content-Type": "text/plain; version=0.0.4"}
