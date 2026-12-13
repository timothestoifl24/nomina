"""Users, the audit trail and API tokens."""

from __future__ import annotations

from flask.views import MethodView
from sqlalchemy import func, select

from ..database import get_session
from ..models import AuditLog
from ..services import tokens as token_service
from ..services import users as user_service
from ..services._common import require_admin
from . import schemas
from ._common import PAGE_HEADERS, Blueprint, api_user, messages, via

USER_ID = {
    "in": "path",
    "name": "user_id",
    "required": True,
    "schema": {"type": "integer"},
    "description": "The user's id",
}

users_bp = Blueprint(
    "Users",
    __name__,
    url_prefix="/api/v1/users",
    description="Accounts and their zone grants (admin).",
)
audit_bp = Blueprint(
    "Audit",
    __name__,
    url_prefix="/api/v1/audit",
    description="Every change, newest first (admin).",
)
tokens_bp = Blueprint(
    "Tokens",
    __name__,
    url_prefix="/api/v1/tokens",
    description="Personal API tokens. Everyone manages their own; administrators see all.",
)


@users_bp.route("")
class Users(MethodView):
    @users_bp.response(200, schemas.User(many=True))
    def get(self):
        """Every account"""
        return user_service.list_users(api_user())

    @users_bp.arguments(schemas.UserCreate)
    @users_bp.response(201, schemas.User)
    def post(self, body):
        """Create a local account"""
        user = user_service.create_user(
            api_user(),
            username=body["username"],
            password=body["password"],
            confirm_password=body["password"],
            role=body["role"],
            email=body["email"],
            display_name=body["display_name"],
            via=via(),
        )
        return user, 201, {"Location": f"/api/v1/users/{user.id}"}


@users_bp.route("/<int:user_id>", parameters=[USER_ID])
class UserResource(MethodView):
    @users_bp.response(200, schemas.User)
    def get(self, user_id):
        """One account"""
        return user_service.get_user(api_user(), user_id)

    @users_bp.arguments(schemas.UserUpdate)
    @users_bp.response(200, schemas.Messages)
    def put(self, body, user_id):
        """Change an account's role, status, name, e-mail or password"""
        result = user_service.update_user(api_user(), user_id, **body, via=via())
        return {"messages": messages(result)}

    @users_bp.response(200, schemas.Messages)
    def delete(self, user_id):
        """Delete an account"""
        return {"messages": messages(user_service.delete_user(api_user(), user_id, via=via()))}


@users_bp.route("/<int:user_id>/zones", methods=["PUT"])
@users_bp.doc(parameters=[USER_ID])
@users_bp.arguments(schemas.ZoneGrants)
@users_bp.response(200, schemas.Messages)
def set_zones(body, user_id):
    """Replace the zones a user (role user) may edit"""
    result = user_service.set_zone_access(api_user(), user_id, body["zones"], via=via())
    return {"messages": messages(result)}


@audit_bp.route("", methods=["GET"])
@audit_bp.arguments(schemas.AuditArgs, location="query")
@audit_bp.response(200, schemas.AuditEntry(many=True), headers=PAGE_HEADERS)
def audit_log(args):
    """The audit trail, newest first"""
    require_admin(api_user(), "audit.view")
    db = get_session()
    query = select(AuditLog)
    if args["action"]:
        query = query.where(AuditLog.action == args["action"])
    if args["actor"]:
        query = query.where(AuditLog.actor_name == args["actor"].strip().lower())
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    page = db.scalars(
        query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((args["page"] - 1) * args["per_page"])
        .limit(args["per_page"])
    )
    return list(page), 200, {"X-Total-Count": str(total)}


@tokens_bp.route("")
class Tokens(MethodView):
    @tokens_bp.arguments(schemas.TokenListArgs, location="query")
    @tokens_bp.response(200, schemas.Token(many=True))
    def get(self, args):
        """Your tokens, or everyone's with all=true (admin)"""
        return token_service.list_tokens(api_user(), all_users=args["all"])

    @tokens_bp.arguments(schemas.TokenCreate)
    @tokens_bp.response(201, schemas.TokenCreated)
    def post(self, body):
        """Create a token for yourself (needs a write token)

        The response is the only time the token's value is shown.
        """
        result = token_service.create_token(
            api_user(), name=body["name"], scope=body["scope"], days=body["days"], via=via()
        )
        token = result.token
        token.token = result.value  # not a column: only this response carries it
        return token, 201


@tokens_bp.route("/<int:token_id>", methods=["DELETE"])
@tokens_bp.doc(
    parameters=[{"in": "path", "name": "token_id", "required": True, "schema": {"type": "integer"}}]
)
@tokens_bp.response(200, schemas.Messages)
def revoke(token_id):
    """Revoke a token: your own, or anyone's (admin)"""
    return {"messages": messages(token_service.revoke_token(api_user(), token_id, via=via()))}
