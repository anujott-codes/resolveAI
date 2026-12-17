from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import get_session
from app.models.user import User
from app.schemas.auth import AccessToken, Credentials, Registration, UserIdentity
from app.services.auth import (
    DuplicateEmailError,
    authenticate_user,
    create_access_token,
    read_access_token,
    register_user,
)

router = APIRouter(prefix="/auth", tags=["auth"])
bearer = HTTPBearer(auto_error=False)
DatabaseSession = Annotated[Session, Depends(get_session)]


def unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    session: DatabaseSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    user_id = read_access_token(credentials.credentials, request.app.state.settings) if credentials else None
    user = session.get(User, user_id) if user_id is not None else None
    if user is None:
        raise unauthorized("Sign in to continue.")
    return user


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(data: Registration, session: DatabaseSession) -> UserIdentity:
    try:
        user = register_user(session, data)
    except DuplicateEmailError as exc:
        raise HTTPException(status_code=409, detail="An account already uses this email.") from exc
    return UserIdentity.model_validate(user)


@router.post("/login")
def login(data: Credentials, request: Request, response: Response, session: DatabaseSession) -> AccessToken:
    user = authenticate_user(session, data)
    if user is None:
        raise unauthorized("Incorrect email or password.")
    response.headers["Cache-Control"] = "no-store"
    settings: Settings = request.app.state.settings
    return AccessToken(
        access_token=create_access_token(user, settings),
        expires_in=settings.access_token_minutes * 60,
    )


@router.get("/me")
def me(response: Response, user: Annotated[User, Depends(get_current_user)]) -> UserIdentity:
    response.headers["Cache-Control"] = "no-store"
    return UserIdentity.model_validate(user)
