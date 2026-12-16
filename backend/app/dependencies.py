from typing import Generator

import jwt
from fastapi import Depends, Header, HTTPException
from pwdlib import PasswordHash
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal
from .models import User

password_hasher = PasswordHash.recommended()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_access_token(user: User) -> str:
    return jwt.encode({"sub": str(user.id)}, settings.jwt_secret, algorithm="HS256")


def authenticated_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Sign in to continue")

    try:
        payload = jwt.decode(
            authorization.split(" ", 1)[1],
            settings.jwt_secret,
            algorithms=["HS256"],
        )
        user_id = int(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Your session has expired. Sign in again.")

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Account not found")
    return user
