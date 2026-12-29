"""Accounts, sign-in and sessions."""
import hashlib
import hmac
import re
import secrets
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy import delete, select, update

from .db import Login, Session, User, now
from .evidence import audit

ROLES = ("officer", "supervisor")
COOKIE = "celltrace_session"
IDLE, LONGEST = 3600, 12 * 3600
MAX_FAILED, LOCK = 5, 300
MIN_PASSWORD = 12
SCRYPT = dict(n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024)


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()}"


def password_ok(password, stored):
    return hmac.compare_digest(hash_password(password, bytes.fromhex(stored.split("$")[0])), stored)


_NOBODY = hash_password(secrets.token_hex(16))  # so an unknown username takes as long as a known one


def save_user(db, username, name, role, password):
    """Create an account, or replace its name, role and password. Ends its open sessions."""
    if not re.fullmatch(r"[a-z0-9._-]{3,30}", username):
        raise ValueError("Use 3 to 30 characters for the username: a-z, 0-9, dot, dash or underscore")
    if not 2 <= len(name.strip()) <= 60:
        raise ValueError("Use 2 to 60 characters for the name")
    if role not in ROLES:
        raise ValueError("The role must be officer or supervisor")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters for the password")
    user = db.scalar(select(User).where(User.username == username))
    action = "account.updated" if user else "account.created"
    if not user:
        user = User(username=username)
        db.add(user)
    user.name, user.role, user.password, user.active = name.strip(), role, hash_password(password), True
    user.failed = user.locked_until = 0
    db.flush()
    db.execute(delete(Login).where(Login.user_id == user.id))
    audit(db, None, "command line", action, username=username, role=role)
    return user


def disable_user(db, username):
    user = db.scalar(select(User).where(User.username == username))
    if not user:
        raise ValueError("No such account")
    user.active = False
    db.execute(delete(Login).where(Login.user_id == user.id))
    audit(db, None, "command line", "account.disabled", username=username)


def sign_in(db, username, password):
    """Returns a session token, or None. Commits, so failed attempts are always counted."""
    ts, user = now(), db.scalar(select(User).where(User.username == username.strip().lower(), User.active))
    if not user:
        password_ok(password, _NOBODY)
        return None
    # Count the attempt before checking it, so parallel guesses cannot pass the limit.
    failed = db.scalar(update(User).where(User.id == user.id, User.locked_until <= ts, User.failed < MAX_FAILED)
                       .values(failed=User.failed + 1).returning(User.failed))
    db.commit()
    if failed is None:
        return None
    if not password_ok(password, user.password):
        if failed >= MAX_FAILED:
            db.execute(update(User).where(User.id == user.id).values(failed=0, locked_until=ts + LOCK))
        audit(db, None, user.label, "login.failed", locked=failed >= MAX_FAILED)
        db.commit()
        return None
    token = secrets.token_urlsafe(32)
    db.execute(update(User).where(User.id == user.id).values(failed=0))
    db.execute(delete(Login).where((Login.expires <= ts) | (Login.last_seen <= ts - IDLE)))
    db.add(Login(token_hash=_token_hash(token), user_id=user.id, last_seen=ts, expires=ts + LONGEST))
    audit(db, None, user.label, "login.ok")
    db.commit()
    return token


def sign_out(db, token):
    db.execute(delete(Login).where(Login.token_hash == _token_hash(token)))
    db.commit()


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def get_db():
    with Session() as db:
        yield db


def same_origin(request: Request):
    """Refuse changes sent by another website, including one on a different local port."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin is not None \
            and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "This request came from another site")


def current_user(request: Request, db=Depends(get_db)):
    ts, token = now(), request.cookies.get(COOKIE, "")
    row = db.execute(select(Login, User).join(User, User.id == Login.user_id).where(
        Login.token_hash == _token_hash(token), Login.expires > ts, Login.last_seen > ts - IDLE, User.active)).first()
    if not row:
        raise HTTPException(401, "Sign in first")
    login, user = row
    # The Live tab refreshes by itself, so that must not keep an unattended browser signed in.
    polling = request.method == "GET" and request.url.path.endswith("/live")
    if ts - login.last_seen > 60 and not polling:
        login.last_seen = ts
        db.commit()
    return user


def officer(user: User = Depends(current_user)):
    if user.role != "officer":
        raise HTTPException(403, "Only an officer can do this")
    return user


def supervisor(user: User = Depends(current_user)):
    if user.role != "supervisor":
        raise HTTPException(403, "Only a supervisor can do this")
    return user
