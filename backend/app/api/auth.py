from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from jose import jwt
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.passwords import dummy_verify, verify_password
from app.models.user import User

router = APIRouter()

_TOKEN_EXPIRE_HOURS = 24


class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/auth/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    rep = db.query(User).filter(User.email == body.email).first()
    if rep is None:
        dummy_verify()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    # NUM-1565: raw bcrypt.checkpw raised ValueError("Invalid salt") -> 500 for
    # any user whose hash was upgraded to argon2id by the v2 login write-back.
    # verify_password() handles both formats; rehash write-back stays v2-only.
    ok, _needs_rehash = verify_password(body.password, rep.password_hash)
    if not ok:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    exp = datetime.now(timezone.utc) + timedelta(hours=_TOKEN_EXPIRE_HOURS)
    token = jwt.encode(
        {"sub": str(rep.id), "rep_id": str(rep.id), "name": rep.name, "role": rep.role, "exp": exp},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    return {"access_token": token, "role": rep.role, "rep_id": str(rep.id), "name": rep.name}
