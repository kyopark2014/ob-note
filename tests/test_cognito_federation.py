"""ob-note: Cognito ID token (Bearer) identifies the user; legacy paths stay closed."""
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from application import cognito_federation as cf
from application.api import routes_auth

POOL, REGION, CLIENT = "us-west-2_TESTPOOL", "us-west-2", "ob-client"
OTHER_CLIENT = "agentic-client"


@pytest.fixture
def idp(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        cf,
        "_cfg",
        lambda: {
            "pool": POOL,
            "region": REGION,
            "domain": "d.auth.us-west-2.amazoncognito.com",
            "client_id": CLIENT,
            "audiences": [CLIENT, OTHER_CLIENT],
        },
    )

    class _Jwk:
        def get_signing_key_from_jwt(self, _t):
            class K:
                key = key_pub
            return K()

    key_pub = key.public_key()
    cf._jwks_clients[cf.issuer()] = _Jwk()
    return key


def _token(key, **over):
    claims = {
        "iss": cf.issuer(), "aud": CLIENT, "sub": "s", "token_use": "id",
        "email": "Alice@X.com", "email_verified": True,
        "iat": int(time.time()), "exp": int(time.time()) + 600, **over,
    }
    return jwt.encode(claims, key, algorithm="RS256")


class _Req:
    def __init__(self, auth): self.headers = {"authorization": auth} if auth else {}; self.cookies = {}


def test_bearer_id_token_resolves_lowercase_email(idp):
    assert routes_auth._resolve_user_id(_Req(f"Bearer {_token(idp)}")) == "alice@x.com"


def test_either_allowed_audience_accepted(idp):
    assert cf.verify_authorization(f"Bearer {_token(idp, aud=OTHER_CLIENT)}") == "alice@x.com"


@pytest.mark.parametrize("over", [
    {"aud": "someone-else"}, {"token_use": "access"}, {"email_verified": False},
    {"iss": "https://evil.example/pool"}, {"exp": int(time.time()) - 5},
])
def test_bad_tokens_rejected(idp, over):
    assert cf.verify_authorization(f"Bearer {_token(idp, **over)}") is None


def test_other_signer_rejected(idp):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert cf.verify_authorization(f"Bearer {_token(other)}") is None


def test_non_jwt_bearer_ignored(idp):
    assert cf.verify_authorization("Bearer not-a-jwt") is None
    assert cf.verify_authorization("VaultUser v1.a.b") is None


def test_shared_hmac_closed_when_cognito_configured(idp):
    assert routes_auth._shared_hmac_user_auth_enabled() is False
