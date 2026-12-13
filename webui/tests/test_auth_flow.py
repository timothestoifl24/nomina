"""Sign-in, sign-out, session handling and identity provisioning."""

from __future__ import annotations

import pytest

from app.auth.ldap_auth import escape_filter_value
from app.auth.provisioning import (
    IdentityClaim,
    ProvisioningError,
    normalise_username,
    resolve_identity,
)
from app.config import AUTH_LDAP, AUTH_LOCAL, AUTH_OAUTH, ROLE_ADMIN, ROLE_USER, GroupRoleMap
from app.database import get_session
from app.models import User


class TestLocalLogin:
    def test_correct_credentials_sign_in(self, client, users, login):
        response = login("admin")
        assert response.status_code == 302
        assert client.get("/").status_code == 200

    def test_wrong_password_is_refused(self, client, users, login):
        response = login("admin", "wrong-password")
        assert response.status_code == 401
        assert b"Incorrect username or password" in response.data

    def test_unknown_user_gets_the_same_message(self, client, users, login):
        """The response must not reveal whether the account exists."""
        unknown = login("no-such-user", "whatever")
        wrong = login("admin", "wrong-password")
        assert unknown.status_code == wrong.status_code == 401
        assert b"Incorrect username or password" in unknown.data

    def test_deactivated_user_cannot_sign_in(self, client, users, login):
        assert login("disabled", "disabled-password-123").status_code == 401

    def test_login_is_throttled(self, client, users, login, app):
        limit = app.config["LOGIN_MAX_ATTEMPTS"]
        for _ in range(limit):
            login("admin", "wrong-password")
        response = login("admin", "wrong-password")
        assert response.status_code == 429
        assert b"Too many failed attempts" in response.data

    def test_successful_login_clears_the_throttle(self, client, users, login):
        login("admin", "wrong-password")
        assert login("admin").status_code == 302

    def test_logout_ends_the_session(self, client, users, login, token):
        login("admin")
        assert client.get("/").status_code == 200
        client.post("/auth/logout", data={"csrf_token": token("/")})
        assert client.get("/").status_code == 302

    def test_session_is_rejected_once_the_user_is_deactivated(self, client, users, login, app):
        login("viewer")
        assert client.get("/").status_code == 200
        with app.app_context():
            session = get_session()
            user = session.get(User, users["viewer"])
            user.is_active = False
            session.commit()
        assert client.get("/").status_code == 302

    def test_next_parameter_stays_on_site(self, client, users, login):
        client.get("/auth/login")
        page = client.get("/auth/login?next=/zones/")
        from conftest import csrf_from

        response = client.post(
            "/auth/login",
            data={
                "username": "admin",
                "password": "admin-password-123",
                "csrf_token": csrf_from(page.data),
                "next": "https://evil.example.com/",
            },
        )
        assert response.status_code == 302
        assert "evil.example.com" not in response.headers["Location"]


class TestLoginPage:
    def test_shows_the_local_form_by_default(self, client):
        assert b"Sign in to your account" in client.get("/auth/login").data

    def test_shows_configured_oauth_providers(self, make_app):
        app = make_app(
            OAUTH_PROVIDERS="keycloak",
            OAUTH_KEYCLOAK_CLIENT_ID="id",
            OAUTH_KEYCLOAK_CLIENT_SECRET="secret",
            OAUTH_KEYCLOAK_DISCOVERY_URL="https://sso.test/.well-known/openid-configuration",
            OAUTH_KEYCLOAK_DISPLAY_NAME="Company SSO",
        )
        page = app.test_client().get("/auth/login")
        assert b"Company SSO" in page.data
        assert b"/auth/oauth/keycloak" in page.data

    def test_shows_saml_button(self, make_app):
        app = make_app(SAML_ENABLED="true", SAML_IDP_METADATA_URL="https://sso.test/descriptor")
        assert b"Single sign-on (SAML)" in app.test_client().get("/auth/login").data

    def test_unknown_oauth_provider_is_404(self, client):
        assert client.get("/auth/oauth/nope").status_code == 404

    def test_saml_routes_absent_when_disabled(self, client):
        assert client.get("/auth/saml/metadata").status_code == 404


class TestUsernameNormalisation:
    def test_lower_cased_and_trimmed(self):
        assert normalise_username("  JDoe ") == "jdoe"

    def test_email_addresses_are_kept_whole(self):
        assert normalise_username("J.Doe@Example.COM") == "j.doe@example.com"

    @pytest.mark.parametrize("bad", ["", "   ", "has space", "semi;colon", "back\\slash"])
    def test_invalid_names_rejected(self, bad):
        with pytest.raises(ProvisioningError):
            normalise_username(bad)


class TestProvisioning:
    def test_creates_a_user_on_first_sign_in(self, app):
        claim = IdentityClaim(
            username="newperson",
            auth_source=AUTH_OAUTH,
            provider="keycloak",
            external_id="sub-123",
            email="new@example.com",
            display_name="New Person",
            groups=["dns-admins"],
        )
        with app.test_request_context():
            user = resolve_identity(claim, GroupRoleMap(admin_groups=("dns-admins",)))
            assert user.username == "newperson"
            assert user.role == ROLE_ADMIN
            assert user.auth_source == AUTH_OAUTH

    def test_matches_a_returning_user_by_subject_not_username(self, app):
        """A rename at the IdP must not create a second account."""
        first = IdentityClaim("olduser", AUTH_OAUTH, "keycloak", "sub-123", groups=["staff"])
        renamed = IdentityClaim("newuser", AUTH_OAUTH, "keycloak", "sub-123", groups=["staff"])
        roles = GroupRoleMap(default_role=ROLE_USER)
        with app.test_request_context():
            created = resolve_identity(first, roles)
            updated = resolve_identity(renamed, roles)
            assert created.id == updated.id
            assert updated.username == "newuser"
            assert get_session().query(User).count() == 1

    def test_role_follows_group_membership_on_each_sign_in(self, app):
        roles = GroupRoleMap(admin_groups=("dns-admins",), default_role=ROLE_USER)
        with app.test_request_context():
            promoted = resolve_identity(
                IdentityClaim("someone", AUTH_OAUTH, "kc", "sub-1", groups=["dns-admins"]), roles
            )
            assert promoted.role == ROLE_ADMIN
            demoted = resolve_identity(
                IdentityClaim("someone", AUTH_OAUTH, "kc", "sub-1", groups=["staff"]), roles
            )
            assert demoted.role == ROLE_USER

    def test_user_in_no_mapped_group_is_refused(self, app):
        roles = GroupRoleMap(admin_groups=("dns-admins",), default_role=None)
        with (
            app.test_request_context(),
            pytest.raises(ProvisioningError, match="not a member of any group"),
        ):
            resolve_identity(
                IdentityClaim("outsider", AUTH_OAUTH, "kc", "sub-9", groups=["other"]), roles
            )

    def test_sso_cannot_take_over_an_existing_local_account(self, app, users):
        """Otherwise anyone able to create a matching name at the IdP becomes admin."""
        claim = IdentityClaim("admin", AUTH_OAUTH, "keycloak", "sub-evil", groups=["staff"])
        with (
            app.test_request_context(),
            pytest.raises(ProvisioningError, match="local account named"),
        ):
            resolve_identity(claim, GroupRoleMap(default_role=ROLE_USER))

    def test_other_provider_cannot_take_over_by_username(self, app):
        """A same-named login at a second IdP must not inherit the account."""
        roles = GroupRoleMap(admin_groups=("dns-admins",), default_role=ROLE_USER)
        with app.test_request_context():
            victim = resolve_identity(
                IdentityClaim("alice", AUTH_LDAP, "ldap", "uid=alice", groups=["dns-admins"]),
                roles,
            )
            victim_id = victim.id
            for attacker in (
                IdentityClaim("alice", AUTH_OAUTH, "github", "gh-666", groups=["staff"]),
                IdentityClaim("alice", AUTH_LDAP, "other-ldap", "uid=alice", groups=["staff"]),
            ):
                with pytest.raises(ProvisioningError, match="another sign-in method"):
                    resolve_identity(attacker, roles)
            get_session().rollback()
            user = get_session().get(User, victim_id)
            assert user.auth_provider == "ldap"
            assert user.external_id == "uid=alice"
            assert user.role == ROLE_ADMIN

    def test_reused_oauth_name_with_new_subject_is_refused(self, app):
        roles = GroupRoleMap(default_role=ROLE_USER)
        with app.test_request_context():
            resolve_identity(IdentityClaim("bob", AUTH_OAUTH, "kc", "sub-1"), roles)
            with pytest.raises(ProvisioningError, match="another sign-in method"):
                resolve_identity(IdentityClaim("bob", AUTH_OAUTH, "kc", "sub-2"), roles)

    def test_ldap_user_moved_to_another_ou_still_signs_in(self, app):
        roles = GroupRoleMap(default_role=ROLE_USER)
        with app.test_request_context():
            first = resolve_identity(
                IdentityClaim("carol", AUTH_LDAP, "ldap", "uid=carol,ou=a,dc=x"), roles
            )
            moved = resolve_identity(
                IdentityClaim("carol", AUTH_LDAP, "ldap", "uid=carol,ou=b,dc=x"), roles
            )
            assert first.id == moved.id
            assert moved.external_id == "uid=carol,ou=b,dc=x"

    def test_deactivated_external_user_is_refused(self, app):
        claim = IdentityClaim("someone", AUTH_LDAP, "ldap", "uid=someone", groups=["staff"])
        roles = GroupRoleMap(default_role=ROLE_USER)
        with app.test_request_context():
            user = resolve_identity(claim, roles)
            user.is_active = False
            get_session().commit()
            with pytest.raises(ProvisioningError, match="deactivated"):
                resolve_identity(claim, roles)

    def test_local_accounts_are_untouched_by_provisioning(self, app, users):
        with app.app_context():
            user = get_session().get(User, users["admin"])
            assert user.auth_source == AUTH_LOCAL
            assert user.password_hash is not None


class TestLdapFilterEscaping:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("*)(uid=admin", r"\2a\29\28uid=admin"),
            ("normal", "normal"),
            ("a\\b", r"a\5cb"),
            ("(paren)", r"\28paren\29"),
        ],
    )
    def test_injection_characters_are_escaped(self, raw, expected):
        assert escape_filter_value(raw) == expected

    def test_escaped_value_cannot_break_out_of_the_filter(self):
        from app.config import LdapConfig

        template = LdapConfig().user_filter
        built = template.format(
            username=escape_filter_value("*)(uid=admin"), username_attribute="uid"
        )
        # The injected parentheses must not appear as filter syntax.
        assert built == r"(&(objectClass=person)(uid=\2a\29\28uid=admin))"
        assert built.count("(") == 3


class TestProvisioningIsAudited:
    """Auto-creating an account and changing a role are security-relevant
    events, so they belong in the audit table rather than on stderr: it is
    access-controlled, queryable, and survives log rotation."""

    @staticmethod
    def _entries(action: str):
        from sqlalchemy import select

        from app.database import get_session
        from app.models import AuditLog

        return list(get_session().scalars(select(AuditLog).filter(AuditLog.action == action)))

    def test_creating_an_account_writes_an_audit_entry(self, app):
        claim = IdentityClaim(
            username="newperson",
            auth_source=AUTH_OAUTH,
            provider="keycloak",
            external_id="sub-9",
            groups=["dns-admins"],
        )
        with app.test_request_context():
            resolve_identity(claim, GroupRoleMap(admin_groups=("dns-admins",)))
            entries = self._entries("user.provision")
            assert len(entries) == 1
            assert entries[0].target == "newperson"
            assert "role=admin" in entries[0].detail
            assert f"source={AUTH_OAUTH}" in entries[0].detail

    def test_a_returning_user_is_not_provisioned_twice(self, app):
        claim = IdentityClaim("repeat", AUTH_OAUTH, "kc", "sub-10", groups=["staff"])
        roles = GroupRoleMap(default_role=ROLE_USER)
        with app.test_request_context():
            resolve_identity(claim, roles)
            resolve_identity(claim, roles)
            assert len(self._entries("user.provision")) == 1

    def test_a_role_change_is_audited_with_both_roles(self, app):
        roles_admin = GroupRoleMap(admin_groups=("dns-admins",), default_role=ROLE_USER)
        with app.test_request_context():
            resolve_identity(
                IdentityClaim("mover", AUTH_OAUTH, "kc", "sub-11", groups=["staff"]), roles_admin
            )
            resolve_identity(
                IdentityClaim("mover", AUTH_OAUTH, "kc", "sub-11", groups=["dns-admins"]),
                roles_admin,
            )
            entries = self._entries("user.role_change")
            assert len(entries) == 1
            assert entries[0].detail == "user -> admin (from group mapping)"
            assert entries[0].target == "mover"

    def test_the_audit_entry_commits_with_the_user(self, app):
        """commit=False means both land in one transaction: there must be no
        audit entry for a user that failed to save, nor a user with no entry."""
        from sqlalchemy import select

        from app.database import get_session
        from app.models import AuditLog, User

        claim = IdentityClaim("atomic", AUTH_OAUTH, "kc", "sub-12", groups=["staff"])
        with app.test_request_context():
            resolve_identity(claim, GroupRoleMap(default_role=ROLE_USER))

        with app.app_context():
            session = get_session()
            user = session.scalars(select(User).filter(User.username == "atomic")).first()
            entry = session.scalars(
                select(AuditLog).filter(AuditLog.action == "user.provision")
            ).first()
            assert user is not None, "the user was not committed"
            assert entry is not None, "the audit entry was not committed"


IDP_ENTITY_ID = "https://idp.example.com"


@pytest.fixture(scope="module")
def idp_keypair() -> tuple[str, str]:
    """A throwaway RSA key and self-signed certificate for the test IdP, as PEM."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.example.com")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()
    return key_pem, cert.public_bytes(serialization.Encoding.PEM).decode()


def _signed_saml_response(urls, key_pem, cert_pem, sign_algorithm, digest_algorithm) -> str:
    """A base64 SAML response whose assertion the test IdP signs as asked."""
    import base64
    import datetime

    from onelogin.saml2.utils import OneLogin_Saml2_Utils

    now = datetime.datetime.now(datetime.UTC)
    issued = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    later = (now + datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = (now - datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assertion = f"""<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" \
ID="_assertion1" Version="2.0" IssueInstant="{issued}">
<saml:Issuer>{IDP_ENTITY_ID}</saml:Issuer>
<saml:Subject>
<saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified">alice</saml:NameID>
<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
<saml:SubjectConfirmationData NotOnOrAfter="{later}" Recipient="{urls["acs"]}"/>
</saml:SubjectConfirmation>
</saml:Subject>
<saml:Conditions NotBefore="{earlier}" NotOnOrAfter="{later}">
<saml:AudienceRestriction><saml:Audience>{urls["entity_id"]}</saml:Audience></saml:AudienceRestriction>
</saml:Conditions>
<saml:AuthnStatement AuthnInstant="{issued}" SessionIndex="_session1">
<saml:AuthnContext><saml:AuthnContextClassRef>\
urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef></saml:AuthnContext>
</saml:AuthnStatement>
<saml:AttributeStatement>
<saml:Attribute Name="username"><saml:AttributeValue>alice</saml:AttributeValue></saml:Attribute>
</saml:AttributeStatement>
</saml:Assertion>"""
    signed = OneLogin_Saml2_Utils.add_sign(
        assertion,
        key_pem,
        cert_pem,
        sign_algorithm=sign_algorithm,
        digest_algorithm=digest_algorithm,
    )
    if isinstance(signed, bytes):
        signed = signed.decode()
    signed = signed.split("?>", 1)[-1] if signed.startswith("<?xml") else signed
    response = f"""<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" \
xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_response1" Version="2.0" \
IssueInstant="{issued}" Destination="{urls["acs"]}">
<saml:Issuer>{IDP_ENTITY_ID}</saml:Issuer>
<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>
{signed}
</samlp:Response>"""
    return base64.b64encode(response.encode()).decode()


class TestSamlSettings:
    def test_sha1_from_the_idp_is_refused_and_sha256_is_used(self, app):
        from onelogin.saml2.constants import OneLogin_Saml2_Constants as C

        from app.auth.saml import build_settings
        from app.config import SamlConfig

        config = SamlConfig(
            enabled=True,
            idp_entity_id="https://idp.example.com",
            idp_sso_url="https://idp.example.com/sso",
            idp_x509_cert="MIIB",
        )
        with app.test_request_context("/"):
            security = build_settings(config)["security"]
        assert security["rejectDeprecatedAlgorithm"] is True
        assert security["signatureAlgorithm"] == C.RSA_SHA256
        assert security["digestAlgorithm"] == C.SHA256


class TestSamlSignedResponses:
    """Signed responses through complete_login, as the ACS endpoint handles them."""

    def _login(self, app, idp_keypair, sign_algorithm, digest_algorithm):
        from app.auth.saml import complete_login, sp_urls
        from app.config import SamlConfig

        key_pem, cert_pem = idp_keypair
        config = SamlConfig(
            enabled=True,
            idp_entity_id=IDP_ENTITY_ID,
            idp_sso_url=f"{IDP_ENTITY_ID}/sso",
            idp_x509_cert=cert_pem,
        )
        with app.test_request_context("/"):
            urls = sp_urls()
        acs_path = urls["acs"].split("://", 1)[1].split("/", 1)[1]
        body = _signed_saml_response(urls, key_pem, cert_pem, sign_algorithm, digest_algorithm)
        with app.test_request_context("/" + acs_path, method="POST", data={"SAMLResponse": body}):
            from flask import request

            return complete_login(config, request)

    def test_sha256_signed_response_is_accepted(self, app, idp_keypair):
        from onelogin.saml2.constants import OneLogin_Saml2_Constants as C

        claim = self._login(app, idp_keypair, C.RSA_SHA256, C.SHA256)
        assert claim.username == "alice"

    def test_sha1_signature_is_refused(self, app, idp_keypair):
        from onelogin.saml2.constants import OneLogin_Saml2_Constants as C

        from app.auth.saml import SamlError

        with pytest.raises(SamlError, match="Deprecated signature algorithm"):
            self._login(app, idp_keypair, C.RSA_SHA1, C.SHA256)

    def test_sha1_digest_is_refused(self, app, idp_keypair):
        from onelogin.saml2.constants import OneLogin_Saml2_Constants as C

        from app.auth.saml import SamlError

        with pytest.raises(SamlError, match="Deprecated digest algorithm"):
            self._login(app, idp_keypair, C.RSA_SHA256, C.SHA1)
