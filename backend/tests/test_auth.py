from datetime import UTC, datetime, timedelta
from secrets import token_hex
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.user import User
from app.services.auth import password_hasher

ACCOUNT = {"name": "  Anu Singh  ", "email": "  Anu@Example.com  ", "password": "choose a long password "}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_registration_hashes_password_and_normalized_email_is_unique(client: TestClient, session: Session) -> None:
    response = client.post("/auth/register", json=ACCOUNT)
    assert response.status_code == 201
    identity = response.json()
    assert identity == {"id": identity["id"], "name": "Anu Singh", "email": "anu@example.com"}
    user = session.get(User, UUID(identity["id"]))
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")
    assert password_hasher.verify(user.password_hash, ACCOUNT["password"])

    duplicate = client.post("/auth/register", json={**ACCOUNT, "email": "anu@example.com"})
    assert duplicate.status_code == 409
    assert client.post("/auth/register", json={**ACCOUNT, "email": "other@example.com"}).status_code == 201


def test_login_token_identifies_only_its_owner(client: TestClient) -> None:
    identities = {}
    for email in ("anu@example.com", "other@example.com"):
        registration = client.post("/auth/register", json={**ACCOUNT, "email": email})
        assert registration.status_code == 201
        identities[email] = registration.json()

    for email, identity in identities.items():
        other_id = next(user["id"] for user in identities.values() if user != identity)
        login = client.post("/auth/login", json={"email": email.upper(), "password": ACCOUNT["password"]})
        assert login.status_code == 200
        assert login.json()["token_type"] == "bearer"
        assert login.json()["expires_in"] == 1800
        assert login.headers["Cache-Control"] == "no-store"
        response = client.get("/auth/me", params={"user_id": other_id}, headers=bearer(login.json()["access_token"]))
        assert response.status_code == 200
        assert response.json() == identity


def test_invalid_credentials_return_the_same_error(client: TestClient) -> None:
    assert client.post("/auth/register", json=ACCOUNT).status_code == 201
    wrong_password = client.post("/auth/login", json={**ACCOUNT, "password": ACCOUNT["password"].strip()})
    unknown_user = client.post("/auth/login", json={**ACCOUNT, "email": "unknown@example.com"})
    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


@pytest.mark.parametrize("overrides", [{"name": "   "}, {"email": "not-an-email"}, {"password": "secret"}])
def test_validation_does_not_echo_password(client: TestClient, overrides: dict[str, str]) -> None:
    payload = {**ACCOUNT, **overrides}
    response = client.post("/auth/register", json=payload)
    assert response.status_code == 422
    assert payload["password"] not in response.text


@pytest.mark.parametrize(
    "case", ["missing", "malformed", "expired", "bad-signature", "wrong-algorithm", "without-exp", "bad-subject", "unknown-user"]
)
def test_me_rejects_invalid_tokens(client: TestClient, settings: Settings, case: str) -> None:
    registration = client.post("/auth/register", json=ACCOUNT)
    assert registration.status_code == 201
    claims = {"sub": registration.json()["id"], "exp": datetime.now(UTC) + timedelta(minutes=5)}
    secret = settings.jwt_secret.get_secret_value()
    algorithm = "HS256"
    if case == "expired":
        claims["exp"] = datetime.now(UTC) - timedelta(minutes=1)
    elif case == "bad-signature":
        secret = token_hex(32)
    elif case == "wrong-algorithm":
        algorithm = "HS384"
    elif case == "without-exp":
        del claims["exp"]
    elif case == "bad-subject":
        claims["sub"] = "not-a-uuid"
    elif case == "unknown-user":
        claims["sub"] = str(uuid4())

    token = "not-a-token" if case == "malformed" else jwt.encode(claims, secret, algorithm=algorithm)
    response = client.get("/auth/me", headers={} if case == "missing" else bearer(token))
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
