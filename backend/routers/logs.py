from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models, schemas, webhooks
from ..access import require_tracker_access
from ..analytics import _calculate_streak_stats
from ..deps import get_current_user, get_db, get_period_context, tracker_context
from ..time_utils import PeriodContext, day_clock, to_utc, utcnow

router = APIRouter(prefix="/trackers/{tracker_id}/logs", tags=["logs"])


def _get_owned_log(db: Session, tracker: models.Tracker, tracker_id: int, log_id: int, user_id: int) -> models.HabitLog:
    log = (
        db.query(models.HabitLog)
        .filter(models.HabitLog.id == log_id, models.HabitLog.tracker_id == tracker_id)
        .first()
    )
    if not log:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Запис не знайдено")

    if tracker.owner_id != user_id and log.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Змінювати можна лише власні записи")
    return log


def _existing_by_ref(db: Session, tracker_id: int, user_id: int, client_ref: str) -> models.HabitLog | None:
    """The log this client already wrote under ``client_ref``, if any.

    A key somebody else used on a shared tracker is a clash, not a replay.
    """
    existing = (
        db.query(models.HabitLog)
        .filter(models.HabitLog.tracker_id == tracker_id, models.HabitLog.client_ref == client_ref)
        .first()
    )
    if existing is not None and existing.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ключ Idempotency-Key уже використано")
    return existing


@router.post("/", response_model=schemas.HabitLog, status_code=status.HTTP_201_CREATED)
def create_log(
    tracker_id: int,
    log: schemas.HabitLogCreate,
    response: Response,
    idempotency_key: str | None = Header(
        None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        description="A retry of the same key returns the log it created (200) instead of adding another.",
    ),
    timestamp: datetime | None = Query(
        None, description="When the activity happened. Defaults to now; may also be sent in the body."
    ),
    current_user: models.User = Depends(get_current_user),
    context: PeriodContext = Depends(get_period_context),
    db: Session = Depends(get_db),
):
    tracker = require_tracker_access(db, current_user.id, tracker_id)

    if idempotency_key is not None:
        replay = _existing_by_ref(db, tracker_id, current_user.id, idempotency_key)
        if replay is not None:
            response.status_code = status.HTTP_200_OK
            return replay

    # The query parameter is the historical interface and still wins; the body
    # field exists so newer clients do not have to build a URL to log a value.
    effective_timestamp = timestamp or log.timestamp or utcnow()

    db_log = models.HabitLog(
        amount=log.amount,
        note=log.note,
        tracker_id=tracker_id,
        user_id=current_user.id,
        timestamp=to_utc(effective_timestamp),
        client_ref=idempotency_key,
    )
    db.add(db_log)
    try:
        db.commit()
    except IntegrityError:
        # A parallel request with the same key won the race: this one is its replay.
        db.rollback()
        replay = _existing_by_ref(db, tracker_id, current_user.id, idempotency_key) if idempotency_key else None
        if replay is None:
            raise
        response.status_code = status.HTTP_200_OK
        return replay
    db.refresh(db_log)

    webhooks.dispatch(
        db,
        current_user.id,
        "log.created",
        {
            "log": {"id": db_log.id, "amount": db_log.amount, "note": db_log.note, "timestamp": db_log.timestamp},
            "tracker": {"id": tracker.id, "name": tracker.name, "unit": tracker.unit, "type": tracker.type},
        },
    )
    _announce_streak_milestone(db, tracker, current_user, context, db_log.timestamp)

    return db_log


def _announce_streak_milestone(
    db: Session, tracker: models.Tracker, user: models.User, context: PeriodContext, logged_at: datetime | None = None
) -> None:
    """Fire `streak.milestone` when this log pushed the streak onto a round number.

    Only round numbers, so the event stays useful as a notification trigger
    rather than firing every single day.
    """
    from .cultivation import tracker_evaluation_schedule

    context = tracker_context(db, user.id, tracker.id, context)
    day_off = tracker_evaluation_schedule(db, user.id, tracker.id)
    now = utcnow()
    if day_off and (day_off(day_clock(now, context).date()) or day_off(day_clock(logged_at or now, context).date())):
        return
    logs = (
        db.query(models.HabitLog)
        .filter(models.HabitLog.tracker_id == tracker.id, models.HabitLog.user_id == user.id)
        .all()
    )
    journals = (
        db.query(models.JournalEntry)
        .filter(models.JournalEntry.tracker_id == tracker.id, models.JournalEntry.user_id == user.id)
        .all()
    )

    streak = _calculate_streak_stats(tracker, logs, journals, context, day_off)
    if not webhooks.milestone_reached(streak.current):
        return

    webhooks.dispatch(
        db,
        user.id,
        "streak.milestone",
        {
            "tracker": {"id": tracker.id, "name": tracker.name, "type": tracker.type},
            "streak": {"current": streak.current, "longest": streak.longest, "unit": streak.period_label},
        },
    )


@router.get("/", response_model=list[schemas.HabitLog])
def read_logs(
    tracker_id: int,
    mine_only: bool = Query(False, description="Restrict to the signed-in user's own logs"),
    limit: int = Query(1000, ge=1, le=5000),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_tracker_access(db, current_user.id, tracker_id)

    query = db.query(models.HabitLog).filter(models.HabitLog.tracker_id == tracker_id)
    if mine_only:
        query = query.filter(models.HabitLog.user_id == current_user.id)

    return query.order_by(models.HabitLog.timestamp.desc()).limit(limit).all()


@router.patch("/{log_id}", response_model=schemas.HabitLog)
def update_log(
    tracker_id: int,
    log_id: int,
    payload: schemas.HabitLogUpdate,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Correct a log entry instead of deleting and re-adding it."""
    tracker = require_tracker_access(db, current_user.id, tracker_id)
    log = _get_owned_log(db, tracker, tracker_id, log_id, current_user.id)

    if payload.amount is not None:
        log.amount = payload.amount
    if payload.note is not None:
        log.note = payload.note
    if payload.timestamp is not None:
        log.timestamp = to_utc(payload.timestamp)

    db.commit()
    db.refresh(log)

    webhooks.dispatch(
        db,
        current_user.id,
        "log.updated",
        {
            "log": {"id": log.id, "amount": log.amount, "note": log.note, "timestamp": log.timestamp},
            "tracker": {"id": tracker.id, "name": tracker.name, "unit": tracker.unit, "type": tracker.type},
        },
    )
    return log


@router.delete("/{log_id}")
def delete_log(
    tracker_id: int,
    log_id: int,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    tracker = require_tracker_access(db, current_user.id, tracker_id)
    log = _get_owned_log(db, tracker, tracker_id, log_id, current_user.id)
    removed = {"id": log.id, "amount": log.amount, "timestamp": log.timestamp}

    db.delete(log)
    db.commit()

    webhooks.dispatch(
        db,
        current_user.id,
        "log.deleted",
        {"log": removed, "tracker": {"id": tracker.id, "name": tracker.name}},
    )
    return {"message": "Запис видалено"}
