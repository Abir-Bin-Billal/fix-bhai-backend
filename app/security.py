import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from fastapi import Cookie, Depends, HTTPException, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db, now
from .models import LoginSession, User

COOKIE = "fixbhai_session"
_SCRYPT = dict(n=2**14, r=8, p=1)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT).hex()
    return hmac.compare_digest(actual, digest)


# Hashing against this when the phone is unknown keeps both failures equally slow.
DUMMY_HASH = hash_password("nobody")

_failures: dict[str, list[float]] = defaultdict(list)


def guard_login(phone: str) -> None:
    recent = [t for t in _failures.get(phone, []) if time.monotonic() - t < 600]
    if recent:
        _failures[phone] = recent
    else:
        _failures.pop(phone, None)
    if len(recent) >= 8:
        raise HTTPException(429, "too_many_attempts")


def login_failed(phone: str) -> None:
    _failures[phone].append(time.monotonic())


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    life = timedelta(days=settings.session_days)
    db.execute(delete(LoginSession).where(LoginSession.expires_at < now()))
    db.add(LoginSession(token_hash=_hash_token(token), user_id=user.id, expires_at=now() + life))
    db.commit()
    response.set_cookie(
        COOKIE, token, max_age=int(life.total_seconds()), httponly=True, samesite="lax", secure=settings.cookie_secure
    )


def end_session(db: Session, token: str | None, response: Response) -> None:
    if token:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == _hash_token(token)))
        db.commit()
    response.delete_cookie(COOKIE)


def user_from_token(db: Session, token: str | None) -> User:
    s = db.get(LoginSession, _hash_token(token)) if token else None
    if not s or s.expires_at < now():
        raise HTTPException(401, "not_logged_in")
    return db.get(User, s.user_id)


def current_user(db: Session = Depends(get_db), fixbhai_session: str | None = Cookie(None)) -> User:
    return user_from_token(db, fixbhai_session)


def customer(user: User = Depends(current_user)) -> User:
    if user.role != "customer":
        raise HTTPException(403, "customers_only")
    return user


def technician(user: User = Depends(current_user)) -> User:
    if user.role != "technician":
        raise HTTPException(403, "technicians_only")
    return user
