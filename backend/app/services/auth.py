from datetime import UTC, datetime, timedelta
from secrets import token_hex
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from psycopg.errors import UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.user import EMAIL_UNIQUE_CONSTRAINT, User
from app.schemas.auth import Credentials, Registration

JWT_ALGORITHM = "HS256"
password_hasher = PasswordHasher()
# Run a real verification even for an unknown email to reduce timing differences.
MISSING_USER_HASH = password_hasher.hash(token_hex(32))


class DuplicateEmailError(Exception):
    pass


def register_user(session: Session, data: Registration) -> User:
    password_hash = password_hasher.hash(data.password.get_secret_value())
    user = User(name=data.name, email=data.email, password_hash=password_hash)
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if isinstance(exc.orig, UniqueViolation) and exc.orig.diag.constraint_name == EMAIL_UNIQUE_CONSTRAINT:
            raise DuplicateEmailError from exc
        raise
    return user


def authenticate_user(session: Session, data: Credentials) -> User | None:
    user = session.scalar(select(User).where(User.email == data.email))
    try:
        password_hash = user.password_hash if user else MISSING_USER_HASH
        password_hasher.verify(password_hash, data.password.get_secret_value())
    except VerificationError:
        return None
    return user


def create_access_token(user: User, settings: Settings) -> str:
    expiry = datetime.now(UTC) + timedelta(minutes=settings.access_token_minutes)
    return jwt.encode(
        {"sub": str(user.id), "exp": expiry},
        settings.jwt_secret.get_secret_value(),
        algorithm=JWT_ALGORITHM,
    )


def read_access_token(token: str, settings: Settings) -> UUID | None:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        return UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError):
        return None
