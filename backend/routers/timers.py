"""Habit timers: count the time of an accumulating habit kept in minutes or hours.

A timer runs or is paused. A pause, the day's goal or the end of the day adds
the run to the timer's own log of that day, so the facts stay in the tracker
like any other record. Setting the day's total (the slider) rewrites that log:
moved below the goal, the day is no longer done. A timer may ask every so
many minutes whether the user still works: unanswered, the run stops and
counts only up to the question.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import cultivation as cv
from .. import models, webhooks
from ..deps import get_current_user, get_db
from ..time_utils import PeriodContext, day_of, ensure_utc, resolve_timezone, user_day_start_hour, utcnow
from .cultivation import _get_habit, _load, _require_write, _today, _writable_habit
from .logs import _announce_streak_milestone

router = APIRouter(prefix="/cultivation", tags=["timers"])

TIMER_NOTE = "таймер"


class TimerTotal(BaseModel):
    minutes: float = Field(ge=0, le=24 * 60, description="The day's total in minutes, the timer's own log included")


class TimerCheck(BaseModel):
    minutes: int | None = Field(
        default=None, ge=5, le=240, description="Ask whether the user still works every so many minutes; null: never"
    )


def _day_bounds(user: models.User, day: date) -> tuple[datetime, datetime]:
    """The user's day, from their day start to the next, as UTC instants, so a DST day keeps its real length."""
    tz = resolve_timezone(user.timezone)
    start_at = time(user_day_start_hour(user))
    start = datetime.combine(day, start_at, tz)
    end = datetime.combine(day + timedelta(days=1), start_at, tz)
    return ensure_utc(start), ensure_utc(end)


def _local_day(user: models.User, moment: datetime) -> date:
    return day_of(ensure_utc(moment).astimezone(resolve_timezone(user.timezone)), user_day_start_hour(user))


def _setup(db: Session, user: models.User, habit: models.CultivatedHabit) -> tuple[models.Tracker, int, dict]:
    """The habit's tracker, minutes per unit and loaded data; 400 when the habit cannot have a timer."""
    tracker = (
        db.query(models.Tracker).filter(models.Tracker.id == habit.tracker_id).first()
        if habit.tracker_id is not None
        else None
    )
    per = cv.minutes_per_unit(tracker.unit if tracker else None)
    if habit.kind != "build" or tracker is None or per is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Таймер — лише для звички-накопичення в хвилинах чи годинах",
        )
    return tracker, per, _load(db, user, habit)


def _goal(habit: models.CultivatedHabit, data: dict, unit: str, day: date) -> float | None:
    return cv.timer_goal_minutes(habit.kind, cv.spec_for(data["staged"], day), unit)


def _timer(db: Session, habit: models.CultivatedHabit) -> models.CultivationTimer | None:
    return db.query(models.CultivationTimer).filter(models.CultivationTimer.habit_id == habit.id).first()


def _day_logs(db: Session, user: models.User, tracker: models.Tracker, day: date) -> list[models.HabitLog]:
    start, end = _day_bounds(user, day)
    return (
        db.query(models.HabitLog)
        .filter(
            models.HabitLog.tracker_id == tracker.id,
            models.HabitLog.user_id == user.id,
            models.HabitLog.timestamp >= start,
            models.HabitLog.timestamp < end,
        )
        .all()
    )


def _own_log(timer: models.CultivationTimer | None, logs: list[models.HabitLog]) -> models.HabitLog | None:
    if timer is None or timer.log_id is None:
        return None
    return next((log for log in logs if log.id == timer.log_id), None)


def _minutes(logs: list[models.HabitLog], per: int) -> float:
    return sum(float(log.amount or 0) for log in logs) * per


def _write_own(
    db: Session,
    user: models.User,
    tracker: models.Tracker,
    timer: models.CultivationTimer,
    own: models.HabitLog | None,
    minutes: float,
    per: int,
    at: datetime,
) -> models.HabitLog | None:
    """Set the timer's own log of ``at``'s day to ``minutes``; none at all for zero."""
    if minutes <= 0:
        if own is not None:
            db.delete(own)
        timer.log_id = None
        return None
    amount = minutes / per
    if own is None:
        own = models.HabitLog(tracker_id=tracker.id, user_id=user.id, amount=amount, note=TIMER_NOTE, timestamp=at)
        db.add(own)
        db.flush()
        timer.log_id = own.id
        webhooks.dispatch(
            db,
            user.id,
            "log.created",
            {
                "log": {"id": own.id, "amount": own.amount, "note": own.note, "timestamp": own.timestamp},
                "tracker": {"id": tracker.id, "name": tracker.name, "unit": tracker.unit, "type": tracker.type},
            },
        )
    else:
        own.amount = amount
        own.timestamp = at
    return own


def _check_at(timer: models.CultivationTimer) -> datetime | None:
    """When a running timer asks whether the user still works: the interval after the start or the last answer."""
    if not timer.check_minutes or timer.started_at is None:
        return None
    since = ensure_utc(timer.started_at)
    if timer.confirmed_at is not None:
        since = max(since, ensure_utc(timer.confirmed_at))
    return since + timedelta(minutes=timer.check_minutes)


def _claim(db: Session, timer: models.CultivationTimer) -> bool:
    """Take the run for writing; ``False`` when another request has already written it."""
    taken = (
        db.query(models.CultivationTimer)
        .filter(models.CultivationTimer.id == timer.id, models.CultivationTimer.started_at == timer.started_at)
        .update({models.CultivationTimer.started_at: None}, synchronize_session=False)
    )
    if not taken:
        db.expire(timer)
    return bool(taken)


def close_run(
    db: Session, user: models.User, habit: models.CultivatedHabit, now: datetime, force: bool = False
) -> bool:
    """Write a run that ended by itself (goal, end of its day, unanswered check), or any run with ``force``.

    Nothing is committed here. The time already recorded is never lowered.
    """
    timer = _timer(db, habit)
    if timer is None or timer.started_at is None or habit.tracker_id is None:
        return False
    tracker, per, data = _setup(db, user, habit)
    started = ensure_utc(timer.started_at)
    day = _local_day(user, started)
    _, day_end = _day_bounds(user, day)
    logs = _day_logs(db, user, tracker, day)
    logged = _minutes(logs, per)
    goal = _goal(habit, data, tracker.unit, day)
    left = (goal - logged) if goal is not None else (day_end - started).total_seconds() / 60
    check_at = _check_at(timer)
    end, reason = cv.timer_run_end(started, now, left, day_end, check_at)
    if not (reason or force) or not _claim(db, timer):
        return False
    own = _own_log(timer, logs)
    own_minutes = _minutes([own], per) if own else 0.0
    if goal is not None and end < day_end and end >= started + timedelta(minutes=max(left, 0.0)):
        # The goal is met exactly, not to the hundredth; a goal already met adds nothing.
        minutes = own_minutes + max(goal - logged, 0.0)
    else:
        minutes = own_minutes + max(0.0, (end - started).total_seconds()) / 60
    # The log must stay inside its day: a run cut at the day's end is written a moment before it.
    _write_own(db, user, tracker, timer, own, minutes, per, min(end, day_end - timedelta(microseconds=1)))
    timer.started_at = None
    if reason == "check":
        timer.missed_at = end
    return True


def settle_timers(db: Session, user: models.User) -> None:
    """Close every run that ended by itself, so the days read from the logs are up to date."""
    now = utcnow()
    running = (
        db.query(models.CultivatedHabit)
        .join(models.CultivationTimer, models.CultivationTimer.habit_id == models.CultivatedHabit.id)
        .filter(models.CultivatedHabit.user_id == user.id, models.CultivationTimer.started_at.isnot(None))
        .all()
    )
    written = []
    for habit in running:
        try:
            if close_run(db, user, habit, now):
                written.append(habit)
        except HTTPException:
            continue  # the habit can no longer have a timer: leave the run as it is
    if written:
        db.commit()
        for habit in written:
            _announce(db, user, habit)


def _state(db: Session, user: models.User, habit: models.CultivatedHabit, *, require_active: bool = False) -> dict:
    tracker, per, data = _setup(db, user, habit)
    today = _today(user)
    timer = _timer(db, habit)
    logged = _minutes(_day_logs(db, user, tracker, today), per)
    goal = _goal(habit, data, tracker.unit, today)
    running = timer is not None and timer.started_at is not None
    started = ensure_utc(timer.started_at) if running else None
    spec = cv.spec_for(data["staged"], today) or {}
    day_off = cv.off_schedule(spec, today)
    goal_reached = goal is not None and logged + 1e-9 >= goal
    # A check is shown only when it comes before the goal and the day's end would end the run anyway.
    check_at = _check_at(timer) if running else None
    if check_at is not None:
        stop = _day_bounds(user, _local_day(user, started))[1]
        if goal is not None:
            stop = min(stop, started + timedelta(minutes=max(goal - logged, 0.0)))
        if check_at >= stop:
            check_at = None
    missed = ensure_utc(timer.missed_at) if timer is not None and timer.missed_at and not running else None
    if missed is not None and _local_day(user, missed) != today:
        missed = None  # a check missed on another day is old news
    if require_active:
        if spec.get(cv.PAUSED):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Звичку призупинено")
        if spec.get("stage") not in cv.ACTIVE_STAGES:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Звичка ще не активна")
    return {
        "habit_id": habit.id,
        "name": spec.get("name", ""),
        "unit": tracker.unit,
        "date": today.isoformat(),
        "goal_minutes": goal,
        "logged_minutes": logged,
        "running": running,
        "started_at": started.isoformat() if started else None,
        "elapsed_seconds": max(0.0, (utcnow() - started).total_seconds()) if started else 0.0,
        "done": goal_reached and not day_off,
        "goal_reached": goal_reached,
        "off_schedule": day_off,
        "paused_habit": bool(spec.get(cv.PAUSED)),
        "check_minutes": timer.check_minutes if timer is not None else None,
        "check_at": check_at.isoformat() if check_at else None,
        "check_answer_by": ((check_at + timedelta(minutes=cv.CHECK_ANSWER_MINUTES)).isoformat() if check_at else None),
        "missed_at": missed.isoformat() if missed else None,
        "now": utcnow().isoformat(),
    }


def _timer_habits(db: Session, user: models.User) -> list[models.CultivatedHabit]:
    """Active, unpaused habits whose day can be counted by a timer."""
    habits = (
        db.query(models.CultivatedHabit)
        .filter(
            models.CultivatedHabit.user_id == user.id,
            models.CultivatedHabit.archived_at.is_(None),
            models.CultivatedHabit.kind == "build",
        )
        .order_by(models.CultivatedHabit.id)
        .all()
    )
    out = []
    today = _today(user)
    for habit in habits:
        tracker = db.query(models.Tracker).filter(models.Tracker.id == habit.tracker_id).first()
        if tracker is None or cv.minutes_per_unit(tracker.unit) is None:
            continue
        spec = cv.spec_for(_load(db, user, habit)["staged"], today) or {}
        if spec.get("stage") in cv.ACTIVE_STAGES and not spec.get(cv.PAUSED):
            out.append(habit)
    return out


def _announce(db: Session, user: models.User, habit: models.CultivatedHabit) -> None:
    """Tell webhooks when the added time pushed the streak onto a round number."""
    tracker = db.query(models.Tracker).filter(models.Tracker.id == habit.tracker_id).first()
    if tracker is not None:
        _announce_streak_milestone(db, tracker, user, PeriodContext.for_user(user))


def _commit_state(db: Session, user: models.User, habit: models.CultivatedHabit, added: bool) -> dict:
    db.commit()
    if added:
        _announce(db, user, habit)
    return _state(db, user, habit)


@router.get("/timers")
def list_timers(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Timers of the active habits counted in time, each with today's total and goal."""
    settle_timers(db, current_user)
    return [_state(db, current_user, habit) for habit in _timer_habits(db, current_user)]


@router.get("/habits/{habit_id}/timer")
def get_timer(habit_id: int, current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    habit = _get_habit(db, current_user, habit_id)
    settle_timers(db, current_user)
    return _state(db, current_user, habit)


@router.post("/habits/{habit_id}/timer/start")
def start_timer(
    habit_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_write(request)
    settle_timers(db, current_user)
    habit = _writable_habit(db, current_user, habit_id, lock=True)
    state = _state(db, current_user, habit, require_active=True)
    if state["running"]:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Таймер уже йде")
    if state["goal_reached"]:
        detail = "Досягнуто ліміту таймера" if state["off_schedule"] else "Ціль на сьогодні вже досягнуто"
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    timer = _timer(db, habit)
    if timer is None:
        timer = models.CultivationTimer(habit_id=habit.id)
        db.add(timer)
    timer.started_at = utcnow()
    timer.missed_at = None
    db.commit()
    return _state(db, current_user, habit)


@router.post("/habits/{habit_id}/timer/pause")
def pause_timer(
    habit_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_write(request)
    habit = _writable_habit(db, current_user, habit_id, lock=True)
    if not close_run(db, current_user, habit, utcnow(), force=True):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Таймер не йде")
    return _commit_state(db, current_user, habit, added=True)


@router.put("/habits/{habit_id}/timer")
def set_timer_total(
    habit_id: int,
    payload: TimerTotal,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Set today's total (the slider): a run keeps going from the new value; below the goal the day is not done."""
    _require_write(request)
    settle_timers(db, current_user)
    habit = _writable_habit(db, current_user, habit_id, lock=True)
    tracker, per, data = _setup(db, current_user, habit)
    now = utcnow()
    today = _local_day(current_user, now)
    timer = _timer(db, habit)
    if timer is None:
        timer = models.CultivationTimer(habit_id=habit.id)
        db.add(timer)
        db.flush()
    logs = _day_logs(db, current_user, tracker, today)
    own = _own_log(timer, logs)
    others = _minutes(logs, per) - (_minutes([own], per) if own else 0.0)
    if payload.minutes + 1e-9 < others:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Інші записи за сьогодні вже дають {round(others, 2):g} хв",
        )
    goal = _goal(habit, data, tracker.unit, today)
    minutes = goal if goal is not None and abs(payload.minutes - goal) < 1e-6 else payload.minutes
    timer.missed_at = None  # the total is set by hand now
    before = _minutes(logs, per)
    _write_own(db, current_user, tracker, timer, own, minutes - others, per, own.timestamp if own else now)
    if timer.started_at is not None:
        # A run goes on from the new total; it ends at once when the goal is already reached.
        timer.started_at = None if goal is not None and minutes + 1e-9 >= goal else now
    return _commit_state(db, current_user, habit, added=minutes > before + 1e-9)


@router.post("/habits/{habit_id}/timer/confirm")
def confirm_timer(
    habit_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The user still works: the next presence check comes a full interval from now."""
    _require_write(request)
    settle_timers(db, current_user)
    habit = _writable_habit(db, current_user, habit_id, lock=True)
    _setup(db, current_user, habit)
    timer = _timer(db, habit)
    if timer is None or timer.started_at is None:
        # A check left unanswered has already stopped the run; a late answer brings no time back.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Таймер не йде")
    timer.confirmed_at = utcnow()
    db.commit()
    # A goal reached while the check waited for its answer ends the run now.
    settle_timers(db, current_user)
    return _state(db, current_user, habit)


@router.put("/habits/{habit_id}/timer/check")
def set_timer_check(
    habit_id: int,
    payload: TimerCheck,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Set how often a running timer asks whether the user still works; null turns the check off."""
    _require_write(request)
    settle_timers(db, current_user)
    habit = _writable_habit(db, current_user, habit_id, lock=True)
    _setup(db, current_user, habit)
    timer = _timer(db, habit)
    if timer is None:
        timer = models.CultivationTimer(habit_id=habit.id)
        db.add(timer)
    timer.check_minutes = payload.minutes
    if timer.started_at is not None:
        timer.confirmed_at = utcnow()  # changing the check is an answer too
    db.commit()
    return _state(db, current_user, habit)
