from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..dependencies import authenticated_user, create_access_token, get_db, password_hasher
from ..models import User
from ..schemas import Credentials

router = APIRouter()


@router.post("/auth/signup")
def signup(data: Credentials, db: Session = Depends(get_db)):
    email = data.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    user = User(email=email, password_hash=password_hasher.hash(data.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"access_token": create_access_token(user), "user": {"id": user.id, "email": user.email}}


@router.post("/auth/login")
def login(data: Credentials, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == data.email.lower()))
    if user is None or not password_hasher.verify(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    return {"access_token": create_access_token(user), "user": {"id": user.id, "email": user.email}}


@router.get("/me")
def me(user: User = Depends(authenticated_user)):
    return {"id": user.id, "email": user.email}
