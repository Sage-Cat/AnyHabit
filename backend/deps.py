from dataclasses import replace

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from . import models
from .database import SessionLocal
from .security import ACCESS_COOKIE_NAME, decode_access_token, hash_api_token, looks_like_api_token
from .time_utils import PeriodContext, utcnow

bearer_scheme = HTTPBearer(auto_error=False)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _user_from_api_token(db: Session, plaintext: str) -> models.User | None:
    """Resolve a personal access token to its owner.

    Returns None for anything unusable — unknown, revoked or expired — so the
    caller reports a single generic failure rather than telling an attacker
    which of those it was.
    """
    token = (
        db.query(models.ApiToken)
        .filter(models.ApiToken.token_hash == hash_api_token(plaintext))
        .first()
    )
    if token is None or token.revoked_at is not None:
        return None

    now = utcnow()
    if token.expires_at is not None and token.expires_at.replace(tzinfo=token.expires_at.tzinfo or now.tzinfo) < now:
        return None

    user = db.query(models.User).filter(models.User.id == token.user_id).first()
    if user is None or not user.is_active:
        return None

    # Lets the UI show "last used 2 hours ago", which is how you spot a token
    # you forgot you issued.
    token.last_used_at = now
    db.commit()
    return user


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> models.User:
    presented: str | None = None

    if credentials is not None and credentials.scheme.lower() == "bearer":
        presented = credentials.credentials
    else:
        presented = request.cookies.get(ACCESS_COOKIE_NAME)

    if not presented:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Потрібно увійти")

    # Personal access tokens carry their own prefix, so they never reach the
    # JWT decoder and cannot produce a confusing "invalid token" error.
    if looks_like_api_token(presented):
        user = _user_from_api_token(db, presented)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API-токен недійсний або відкликаний",
            )
        # A token is accepted from the cookie too, so callers that need to
        # know who acted must read this rather than the Authorization header.
        request.state.auth_via = "api_token"
        request.state.token_scope = (
            db.query(models.ApiToken.scope).filter(models.ApiToken.token_hash == hash_api_token(presented)).scalar()
        )
        # A read-only token never changes anything, whichever route it asks: one
        # check here covers every router instead of each remembering its own.
        if request.state.token_scope == "read" and request.method not in SAFE_METHODS:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Токен лише для читання")
        return user

    payload = decode_access_token(presented)
    user_id = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Потрібно увійти")

    try:
        resolved_id = int(user_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Потрібно увійти") from None

    user = db.query(models.User).filter(models.User.id == resolved_id).first()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Потрібно увійти")
    request.state.auth_via = "session"
    return user


def get_period_context(current_user: models.User = Depends(get_current_user)) -> PeriodContext:
    """The calendar every analytics call for this request should use."""
    return PeriodContext.for_user(current_user)


def calendar_trackers(db: Session, user_id: int) -> set[int]:
    """Trackers of the user's sleep habits: a night counts on the calendar morning it ends on, whatever the day start.

    As for the tracker's day states, an active habit speaks for its tracker before an archived one.
    """
    rows = (
        db.query(models.CultivatedHabit.tracker_id, models.CultivatedHabit.kind)
        .filter(models.CultivatedHabit.user_id == user_id, models.CultivatedHabit.tracker_id.isnot(None))
        .order_by(models.CultivatedHabit.archived_at.isnot(None), models.CultivatedHabit.id)
        .all()
    )
    kinds: dict[int, str] = {}
    for tracker_id, kind in rows:
        kinds.setdefault(tracker_id, kind)
    return {tracker_id for tracker_id, kind in kinds.items() if kind == "sleep"}


def tracker_context(db: Session, user_id: int, tracker_id: int, context: PeriodContext) -> PeriodContext:
    """The calendar of one tracker: a sleep habit's tracker keeps midnight as its day's start."""
    if context.day_start_hour and tracker_id in calendar_trackers(db, user_id):
        return replace(context, day_start_hour=0)
    return context
