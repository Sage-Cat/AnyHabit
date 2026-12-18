"""Habit cultivation API: passports, day states, recovery metrics, stages and ranks."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import cultivation as cv
from .. import models, schemas, webhooks
from ..access import require_tracker_access
from ..analytics import DayOff
from ..deps import get_current_user, get_db, get_period_context
from ..time_utils import PeriodContext, day_of, ensure_utc, resolve_timezone, user_day_start_hour, utcnow
from .logs import create_log

router = APIRouter(prefix="/cultivation", tags=["cultivation"])

KIND_TRACKER_TYPES = {"sleep": "build", "build": "build", "boolean": "boolean", "quit": "quit"}


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class HabitCreate(BaseModel):
    kind: Literal["sleep", "build", "boolean", "quit"]
    spec: dict[str, Any]
    reason: str = Field(default="Створення звички", max_length=2000)
    tracker_id: Optional[int] = None
    create_tracker: bool = Field(default=True, description="Create a matching tracker when tracker_id is not given")
    effective_from: Optional[date] = None
    confirmed_by_user: bool = False


class PassportChange(BaseModel):
    spec: Optional[dict[str, Any]] = Field(default=None, description="Complete new passport")
    patch: Optional[dict[str, Any]] = Field(default=None, description="Merge patch applied to the current passport")
    reason: str = Field(min_length=1, max_length=2000)
    effective_from: Optional[date] = None
    confirmed_by_user: bool = Field(
        default=False, description="Required for API tokens: the user explicitly approved this change"
    )


class StageChange(BaseModel):
    stage: Literal["planned", "formation", "stabilization", "integrated"]
    reason: str = Field(min_length=1, max_length=2000)
    effective_from: Optional[date] = None
    confirmed_by_user: bool = False


class LevelChange(BaseModel):
    direction: Literal["up", "down"]
    reason: str = Field(min_length=1, max_length=2000)
    effective_from: date | None = None
    confirmed_by_user: bool = False


class AttemptStart(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    effective_from: date | None = None
    confirmed_by_user: bool = False


class DayMarkCreate(BaseModel):
    date: date
    status: Literal["success", "minimum", "fail", "exception", "clear"]
    reason: str = Field(default="", max_length=2000)


class ModeStart(BaseModel):
    start_date: Optional[date] = None
    reason: str = Field(min_length=1, max_length=2000)
    confirmed_by_user: bool = Field(
        default=False, description="Required for API tokens: the minimum becomes the requirement"
    )


class ModeEnd(BaseModel):
    end_date: Optional[date] = None
    reason: str = Field(default="", max_length=2000)
    confirmed_by_user: bool = False


class SleepEntry(BaseModel):
    bedtime: datetime = Field(description="When you fell asleep; a naive value is read in your timezone")
    wake: datetime = Field(description="When you woke up; a naive value is read in your timezone")
    reason: str = Field(default="", max_length=500, description="Reason for a deviation, if any")
    state: str = Field(default="", max_length=200, description="How the next day felt")
    note: str = Field(default="", max_length=1000)


class ProfileUpdate(BaseModel):
    ranks: Optional[list[dict[str, Any]]] = Field(default=None, description="Rank ladder; null restores the default")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _author(request: Request) -> str:
    """Who acted: ``api`` for a personal access token (header or cookie), else ``user``."""
    return "api" if getattr(request.state, "auth_via", None) == "api_token" else "user"


def _require_write(request: Request) -> str:
    author = _author(request)
    if author == "api" and getattr(request.state, "token_scope", None) == "read":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Токен лише для читання")
    return author


def _require_user_confirmation(request: Request, confirmed: bool) -> str:
    """Goals and criteria change only with the user's consent.

    The web UI acts for the user directly; a script or AI agent using an API
    token must state that the user approved this exact change.
    """
    author = _require_write(request)
    if author == "api" and not confirmed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Зміну паспорта звички має погодити користувач: передайте confirmed_by_user=true "
            "лише після його явної згоди.",
        )
    return author


def _today(user: models.User) -> date:
    """The user's day: before their day start it is still the day before."""
    return day_of(utcnow().astimezone(resolve_timezone(user.timezone)), user_day_start_hour(user))


def _stop_timer(db: Session, user: models.User, habit: models.CultivatedHabit) -> None:
    """A habit that is paused or archived stops its timer: the run so far is written, nothing after it."""
    from .timers import close_run  # the timers build on this module

    try:
        close_run(db, user, habit, utcnow(), force=True)
    except HTTPException:
        pass  # not a timed habit


def _settle_timers(db: Session, user: models.User) -> None:
    """Write the runs of timers that reached their goal while nobody looked, before reading the days."""
    from .timers import settle_timers  # the timers build on this module

    settle_timers(db, user)


def _get_habit(db: Session, user: models.User, habit_id: int, *, lock: bool = False) -> models.CultivatedHabit:
    query = db.query(models.CultivatedHabit).filter(
        models.CultivatedHabit.id == habit_id, models.CultivatedHabit.user_id == user.id
    )
    if lock:
        # SQLite does not support SELECT FOR UPDATE. Acquire the write lock
        # before reading the state, even when the habit has no timer row yet.
        query.update({models.CultivatedHabit.id: models.CultivatedHabit.id}, synchronize_session=False)
        query = query.populate_existing()
    habit = query.first()
    if habit is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звичку не знайдено")
    return habit


def _writable_habit(db: Session, user: models.User, habit_id: int, *, lock: bool = False) -> models.CultivatedHabit:
    habit = _get_habit(db, user, habit_id, lock=lock)
    if habit.archived_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Звичку архівовано: спершу поверніть її з архіву"
        )
    return habit


def _check_day(label: str, value: date, today: date) -> None:
    if value < cv.MIN_DATE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{label}: дата раніша за {cv.MIN_DATE.isoformat()}",
        )
    if value > today:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"{label}: дата ще не настала")


def _versions(db: Session, habit: models.CultivatedHabit) -> list[dict]:
    rows = (
        db.query(models.CultivationPassportVersion)
        .filter(models.CultivationPassportVersion.habit_id == habit.id)
        .order_by(models.CultivationPassportVersion.effective_from, models.CultivationPassportVersion.id)
        .all()
    )
    return [
        {
            "id": row.id,
            "effective_from": date.fromisoformat(row.effective_from),
            "created_at": ensure_utc(row.created_at),
            "reason": row.reason,
            "author": row.author or "user",
            "spec": json.loads(row.spec_json),
        }
        for row in rows
    ]


RECENT_MARKS = 10  # as many as the tracker's recent entries table shows
PLANNED_MARK_DAYS = 366  # how far ahead a day off can be marked


def _marks(db: Session, habit: models.CultivatedHabit) -> dict[date, dict]:
    out: dict[date, dict] = {}
    rows = (
        db.query(models.CultivationDayMark)
        .filter(models.CultivationDayMark.habit_id == habit.id)
        .order_by(models.CultivationDayMark.id)
        .all()
    )
    for row in rows:
        day = date.fromisoformat(row.date)
        if row.status == "clear":
            out.pop(day, None)
        else:
            out[day] = {"status": row.status, "reason": row.reason or "", "author": row.author or "user"}
    return out


def _modes(db: Session, habit: models.CultivatedHabit) -> list[dict]:
    rows = (
        db.query(models.CultivationMode)
        .filter(models.CultivationMode.habit_id == habit.id)
        .order_by(models.CultivationMode.start_date, models.CultivationMode.id)
        .all()
    )
    return [
        {
            "id": row.id,
            "start_date": date.fromisoformat(row.start_date),
            "end_date": date.fromisoformat(row.end_date) if row.end_date else None,
            "reason": row.reason,
            "end_reason": row.end_reason or "",
            "author": row.author or "user",
        }
        for row in rows
    ]


def _observations(
    db: Session, habit: models.CultivatedHabit, user: models.User, versions: list[dict] | None = None
) -> dict[date, cv.Observation]:
    if habit.tracker_id is None:
        return {}
    tz = resolve_timezone(user.timezone)
    start_hour = user_day_start_hour(user)
    out: dict[date, cv.Observation] = {}
    if habit.kind == "quit":
        relapses = (
            db.query(models.JournalEntry)
            .filter(
                models.JournalEntry.tracker_id == habit.tracker_id,
                models.JournalEntry.user_id == user.id,
                models.JournalEntry.is_relapse.is_(True),
            )
            .all()
        )
        for entry in relapses:
            local = ensure_utc(entry.timestamp).astimezone(tz)
            obs = out.setdefault(day_of(local, start_hour), cv.Observation())
            obs.events += 1
            obs.notes.append(entry.content or "")
        return out

    logs = (
        db.query(models.HabitLog)
        .filter(models.HabitLog.tracker_id == habit.tracker_id, models.HabitLog.user_id == user.id)
        .order_by(models.HabitLog.timestamp)
        .all()
    )
    # A log before the day start belongs to the day before. An evening "done by" habit done
    # after midnight belongs to the evening before until 06:00, judged by the passport of that
    # evening: a later passport does not regroup history. A night belongs to the morning it ends on.
    versions = versions if versions is not None else _versions(db, habit)
    evenings: dict[date, bool] = {}

    def evening_on(day: date) -> bool:
        if day not in evenings:
            evenings[day] = cv.evening_habit(habit.kind, cv.spec_for(versions, day))
        return evenings[day]

    for log in logs:
        wake_utc = ensure_utc(log.timestamp)
        local = wake_utc.astimezone(tz)
        # Only when that day is an evening habit's too: a new morning passport keeps its early logs.
        evening_late = (
            local.time() < cv.EVENING_DAY_END
            and evening_on(local.date() - timedelta(days=1))
            and evening_on(local.date())
        )
        if habit.kind == "sleep":
            day = local.date()
        elif evening_late:
            day = local.date() - timedelta(days=1)
        else:
            day = day_of(local, start_hour)
        late = day < local.date()
        obs = out.get(day)
        if obs is None:
            obs = out[day] = cv.Observation(evening=evening_on(day), day_start=start_hour)
        obs.events += 1
        obs.amount += float(log.amount or 0)
        obs.notes.append(log.note or "")
        if obs.first_at is None and habit.kind != "sleep":
            obs.first_at, obs.first_late = local.time(), late  # logs are ordered, so this is the earliest
        if habit.kind == "sleep" and log.amount and log.amount > 0:
            # Subtract in UTC: local wall-clock arithmetic is off by an hour across DST.
            # The amount is stored rounded to 0.01 h, so snap back to whole minutes.
            bedtime = (wake_utc - timedelta(minutes=round(float(log.amount) * 60))).astimezone(tz)
            obs.nights.append(cv.Night(log.id, bedtime, local, log.note or ""))
    return out


def _profile(db: Session, user: models.User) -> tuple[list[dict], bool]:
    row = db.query(models.CultivationProfile).filter(models.CultivationProfile.user_id == user.id).first()
    if row is None or not row.ranks_json:
        return cv.DEFAULT_RANKS, False
    return json.loads(row.ranks_json), True


# ---------------------------------------------------------------------------
# Assembling responses
# ---------------------------------------------------------------------------


def _tracker_info(db: Session, habit: models.CultivatedHabit) -> dict | None:
    if habit.tracker_id is None:
        return None
    tracker = db.query(models.Tracker).filter(models.Tracker.id == habit.tracker_id).first()
    if tracker is None:
        return None
    return {
        "id": tracker.id,
        "name": tracker.name,
        "type": tracker.type,
        "unit": tracker.unit or "",
        "color": tracker.color or "",
    }


def _version_out(version: dict, with_spec: bool = True, keep_internal: bool = False) -> dict:
    """``keep_internal`` leaves the ``stage_set`` flag in: a backup needs it to read the stage back."""
    out = {
        "id": version["id"],
        "effective_from": version["effective_from"].isoformat(),
        "created_at": version["created_at"].isoformat() if version["created_at"] else None,
        "reason": version["reason"],
        "author": version["author"],
    }
    if with_spec:
        spec = version["spec"]
        out["spec"] = (
            spec
            if keep_internal
            else {k: v for k, v in spec.items() if k not in (cv.STAGE_SET, cv.LEVEL_SET, cv.PAUSED)}
        )
    return out


def _load(db: Session, user: models.User, habit: models.CultivatedHabit) -> dict:
    """A habit's versions, days and the stages it really had: they move by themselves."""
    today = _today(user)
    versions = _versions(db, habit)
    tracker = _tracker_info(db, habit)
    modes = _modes(db, habit)
    marks = _marks(db, habit)
    days = cv.build_days(
        habit.kind,
        versions,
        _observations(db, habit, user, versions),
        marks,
        modes,
        today,
        tracked=tracker is not None,
        unit=tracker["unit"] if tracker else "",
    )
    attempts: dict[date, cv.AttemptDay] = {}
    level_log: list[dict] = []
    staged, changes = cv.staged_versions(versions, days, today, attempts, level_log)
    return {
        "attempts": attempts,
        "level_log": level_log,
        "today": today,
        "versions": versions,
        "staged": staged,
        "stage_changes": changes,
        "tracker": tracker,
        "modes": modes,
        "marks": marks,
        "days": days,
    }


def _stage_now(data: dict, day: date | None = None) -> str | None:
    staged = data["staged"]
    spec = (cv.spec_for(staged, day) if day else None) or cv.latest_spec(staged) or {}
    return spec.get("stage")


def _attempt_on(data: dict, day: date | None = None) -> cv.AttemptDay | None:
    """The attempt the habit was on at the end of ``day`` (today by default)."""
    attempts = data["attempts"]
    return attempts.get(day or data["today"]) or (attempts[max(attempts)] if attempts else None)


def _attempt_out(data: dict, stage: str | None, level: int) -> dict:
    """The current attempt: when it began, how long formation may last and what to do once it ran out."""
    today, att = data["today"], _attempt_on(data)
    first = data["versions"][0]["effective_from"] if data["versions"] else today
    forming = stage == "formation" and att is not None and att.formation_since is not None
    running = forming and not data["staged"][-1]["spec"].get(cv.PAUSED)  # no count of days or deadline while paused
    failed = att.failed_on if att else None
    return {
        "start": ((att.start if att else None) or first).isoformat(),
        "formation_since": att.formation_since.isoformat() if forming else None,
        "deadline": att.deadline.isoformat() if running else None,
        "day": att.formation_day if running else None,
        "days": att.formation_days if running else None,
        "failed_on": failed.isoformat() if failed else None,
        "level": level,
        "action": None if not failed else ("new_attempt" if level <= 1 else "fallback"),
        "fallback_level": level - 1 if failed and level > 1 else None,
    }


def _analyse(
    db: Session,
    user: models.User,
    habit: models.CultivatedHabit,
    history_days: int = 60,
    loaded: dict | None = None,
) -> dict:
    data = loaded or _load(db, user, habit)
    today, versions, days = data["today"], data["versions"], data["days"]
    tracker, modes, marks = data["tracker"], data["modes"], data["marks"]
    spec = cv.latest_spec(data["staged"]) or {}
    unit = (tracker or {}).get("unit", "")
    all_episodes = cv.find_episodes(days, versions)
    att = _attempt_on(data)
    # The criteria, the readiness and the integration rate see only the current attempt.
    seen_days, episodes = cv.clip_attempt(days, versions, att.start if att else None)
    rules = cv.section(spec, "rules", cv.DEFAULT_RULES)
    today_spec = cv.spec_for(data["staged"], today) or spec
    active_mode = next((m for m in modes if m["end_date"] is None), None)
    degraded_today = cv.mode_on(modes, today) is not None
    today_day = days[-1] if days and days[-1].date == today else None
    # The day a record is awaited for: an evening habit before 06:00 still waits for the evening before.
    now = utcnow().astimezone(resolve_timezone(user.timezone)).time()
    awaited = cv.current_day(habit.kind, data["staged"], today, now, user_day_start_hour(user))
    awaited_day = next((d for d in reversed(days) if d.date == awaited), None)
    subgoals = spec.get("subgoals") or []
    integration = cv.integration_check(spec, seen_days, episodes, today) if spec else None
    stage = spec.get("stage")
    level = cv.current_level_number(spec)
    credit = cv.simulate_stages(habit.id, data["staged"], today).get(today)
    failed = bool(att and att.failed_on)
    paused = bool(spec.get(cv.PAUSED))
    day_off = cv.off_schedule(today_spec, today)
    shown = {k: v for k, v in spec.items() if k != cv.PAUSED}
    ladder = cv.build_ladder(habit.kind, spec, stage, unit, att.streak if att else None, failed)
    attempt = _attempt_out(data, stage, level)
    earned = credit.credit if credit else 0  # the level a step down lands in integration on

    return {
        "id": habit.id,
        "kind": habit.kind,
        "tracker": tracker,
        "archived": habit.archived_at is not None,
        "name": spec.get("name", ""),
        "stage": stage,
        "stage_label": cv.STAGE_LABELS.get(stage, ""),
        "paused": paused,
        "passport": shown,
        "versions": [_version_out(v) for v in versions],
        "ladder": ladder,
        "level_changes": data["level_log"],
        "attempt": attempt,
        # Both machines as graphs: where the habit is and what moves it, with each move's condition.
        "machine": {
            "stages": cv.stage_map(spec, seen_days, episodes, today, ladder, attempt, paused, earned),
            "levels": cv.level_map(ladder, stage, failed, paused, earned, day_off),
        }
        if spec
        else None,
        "rank_level": credit.credit if credit and not credit.paused else 0,
        # Every stage change, made by the criteria ("auto") or by hand.
        "stage_changes": [
            {
                **change,
                "date": change["date"].isoformat(),
                "from_label": cv.STAGE_LABELS.get(change["from"], ""),
                "to_label": cv.STAGE_LABELS.get(change["to"], ""),
            }
            for change in data["stage_changes"]
        ],
        "today": {
            "date": today.isoformat(),
            "requirement": cv.level_text(habit.kind, (today_spec or {}).get("level"), unit),
            "minimum": cv.level_text(habit.kind, (today_spec or {}).get("minimum"), unit)
            if (today_spec or {}).get("minimum")
            else None,
            "tolerance": cv.level_text(habit.kind, (today_spec or {}).get("tolerance"), unit)
            if cv.tolerance_defined(habit.kind, (today_spec or {}).get("tolerance"))
            else None,
            "degraded": degraded_today,
            "day": today_day.as_dict() if today_day else None,
            "pending": cv.pending_on(habit.kind, cv.spec_for(data["staged"], awaited), awaited_day, awaited),
            "pending_for": awaited.isoformat(),
        },
        "next_subgoal": None
        if not subgoals
        else {
            **subgoals[0],
            "requirement": cv.level_text(habit.kind, (subgoals[0] or {}).get("level"), unit),
        },
        "mode": None
        if active_mode is None
        else {
            **active_mode,
            "start_date": active_mode["start_date"].isoformat(),
            "end_date": None,
        },
        "modes": [
            {
                **m,
                "start_date": m["start_date"].isoformat(),
                "end_date": m["end_date"].isoformat() if m["end_date"] else None,
            }
            for m in modes
        ],
        "rates": {
            "7": cv.rate(days, 7, today),
            "30": cv.rate(days, 30, today),
            "integration": cv.rate(
                seen_days, int(cv.section(spec, "integration", cv.DEFAULT_INTEGRATION)["window_days"]), today
            ),
        },
        "recovery": cv.recovery_summary(all_episodes, days, today, int(rules["recovery_ok_days"])),
        "episodes": [e.as_dict(today) for e in all_episodes[-30:]],
        "monthly": cv.monthly(all_episodes, days),
        "integration": integration,
        # Nothing moves a habit whose formation failed, so nothing is recommended either.
        "recommendation": cv.recommendation(spec, seen_days, episodes, today)
        if spec and not (failed or paused or day_off)
        else None,
        "readiness": cv.stage_readiness(spec, seen_days, episodes, today, failed) if spec else None,
        "days": [d.as_dict() for d in days[-history_days:]] if history_days else [],
        # A day marked by hand has no log, so the tracker's recent entries list these beside its logs.
        "recent_marks": [
            {
                "date": day.isoformat(),
                "status": mark["status"],
                "reason": mark["reason"],
                **({"off_schedule": True} if cv.off_schedule(cv.spec_for(versions, day), day) else {}),
            }
            for day, mark in sorted(((d, m) for d, m in marks.items() if d <= today), reverse=True)[:RECENT_MARKS]
        ],
        # Days off marked ahead; each one counts once its day comes.
        "planned_marks": [
            {"date": day.isoformat(), "status": mark["status"], "reason": mark["reason"]}
            for day, mark in sorted(marks.items())
            if day > today
        ],
    }


def _compact(analysis: dict) -> dict:
    keep = (
        "id",
        "kind",
        "tracker",
        "name",
        "stage",
        "stage_label",
        "paused",
        "today",
        "next_subgoal",
        "ladder",
        "attempt",
        "rank_level",
        "mode",
        "recommendation",
        "integration",
        "readiness",
        "recent_marks",
        "planned_marks",
    )
    out = {key: analysis[key] for key in keep}
    out["success_rate_30"] = analysis["rates"]["30"]["success_rate"]
    out["recovery"] = {
        key: analysis["recovery"][key]
        for key in (
            "current_deviation",
            "last_recovery",
            "first_ok_median",
            "confirmed_median",
            "in_term_share",
            "tested",
        )
    }
    out["priority"] = analysis["passport"].get("priority")
    out["description"] = analysis["passport"].get("description") or ""
    # The current thresholds, for the charts that draw them against the days.
    out["level"] = analysis["passport"].get("level") or {}
    out["tolerance"] = analysis["passport"].get("tolerance") or {}
    # The days a record is expected: one a week makes a weekly habit.
    out["weekdays"] = analysis["passport"].get("weekdays") or None
    out["days"] = analysis["days"][-14:]
    return out


def _rank(
    db: Session,
    user: models.User,
    readiness: dict[int, float | None] | None = None,
    loaded: dict[int, dict] | None = None,
) -> dict:
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == user.id, models.CultivatedHabit.archived_at.is_(None))
        .all()
    )
    ranks, custom = _profile(db, user)
    data = {h.id: (loaded or {}).get(h.id) or _load(db, user, h) for h in habits}
    if readiness is None:
        readiness = {h.id: _analyse(db, user, h, history_days=0, loaded=data[h.id])["readiness"] for h in habits}
    report = cv.compute_rank({hid: d["staged"] for hid, d in data.items()}, _today(user), ranks, readiness)
    report["custom_ladder"] = custom
    return report


# How long a habit that dropped out of integration is flagged on the home screen.
DROP_NOTICE_DAYS = 7


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/overview")
def overview(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Everything the home screen needs: active, integrated and planned habits plus the rank."""
    _settle_timers(db, current_user)
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == current_user.id, models.CultivatedHabit.archived_at.is_(None))
        .order_by(models.CultivatedHabit.id)
        .all()
    )
    loaded = {h.id: _load(db, current_user, h) for h in habits}
    analyses = [_compact(_analyse(db, current_user, h, history_days=14, loaded=loaded[h.id])) for h in habits]

    def priority_key(item: dict) -> tuple:
        priority = item["priority"]
        numeric = isinstance(priority, (int, float)) and not isinstance(priority, bool)
        return (not numeric, priority if numeric else 0, item["id"])

    by_priority = sorted(analyses, key=priority_key)
    today = _today(current_user)
    warnings = []
    for item in analyses:
        for change in loaded[item["id"]]["stage_changes"]:
            if change["auto"] and change["from"] == "integrated" and (today - change["date"]).days < DROP_NOTICE_DAYS:
                warnings.append(
                    {
                        "habit_id": item["id"],
                        "message": f"«{item['name']}» повернулася у стабілізацію "
                        f"{change['date'].strftime('%d.%m')}. {change['reason']}",
                    }
                )
    return {
        "date": today.isoformat(),
        "timezone": current_user.timezone or "UTC",
        "active": [a for a in by_priority if a["stage"] in ("formation", "stabilization")],
        "integrated": [a for a in by_priority if a["stage"] == "integrated"],
        "planned": [a for a in by_priority if a["stage"] == "planned"],
        "warnings": warnings,
        "rank": _rank(db, current_user, {a["id"]: a["readiness"] for a in analyses}, loaded),
    }


@router.get("/stats")
def stats(
    days: int = Query(84, ge=7, le=366, description="How many days of series to return"),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """All non-planned habits together: day states, 7-day rolling success and totals."""
    _settle_timers(db, current_user)
    today = _today(current_user)
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == current_user.id, models.CultivatedHabit.archived_at.is_(None))
        .order_by(models.CultivatedHabit.id)
        .all()
    )
    items = []
    for habit in habits:
        data = _load(db, current_user, habit)
        spec = cv.latest_spec(data["staged"]) or {}
        if spec.get("stage") == "planned":
            continue
        tracker = data["tracker"]
        items.append(
            {
                "id": habit.id,
                "name": spec.get("name", ""),
                "kind": habit.kind,
                "stage": spec.get("stage"),
                "stage_label": cv.STAGE_LABELS.get(spec.get("stage"), ""),
                "tracker_id": tracker["id"] if tracker else None,
                "color": tracker["color"] if tracker else "",
                "days": data["days"],
            }
        )
    since = today - timedelta(days=days - 1)
    return {
        "date": today.isoformat(),
        "timezone": current_user.timezone or "UTC",
        **cv.combined_stats(items, since, today),
    }


@router.get("/progress")
def progress(
    days: int = Query(90, ge=7, le=366, description="How many days of history to return"),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cultivation progress: «Прорив» per day, readiness and stage path per habit, deviations per month."""
    _settle_timers(db, current_user)
    today = _today(current_user)
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == current_user.id, models.CultivatedHabit.archived_at.is_(None))
        .order_by(models.CultivatedHabit.id)
        .all()
    )
    rows, episodes = [], []
    for habit in habits:
        data = _load(db, current_user, habit)
        found = cv.find_episodes(data["days"], data["versions"])
        episodes.extend(found)
        att = _attempt_on(data)
        seen_days, seen = cv.clip_attempt(data["days"], data["versions"], att.start if att else None)
        # The staged versions: the stage path follows the stages the habit really had.
        rows.append(
            {
                "id": habit.id,
                "versions": data["staged"],
                "days": data["days"],
                "episodes": seen,
                "seen_days": seen_days,
                "attempts": data["attempts"],
                "failed": bool(att and att.failed_on),
                "tracker": data["tracker"],
            }
        )
    ranks, _custom = _profile(db, current_user)
    history = cv.progress_history(rows, today - timedelta(days=days - 1), today, ranks)
    held = {
        h["habit_id"]: h["held_days"]
        for h in cv.compute_rank({r["id"]: r["versions"] for r in rows}, today, ranks)["habits"]
    }
    out_habits = []
    for row in rows:
        spec = cv.latest_spec(row["versions"]) or {}
        stage = spec.get("stage")
        out_habits.append(
            {
                "id": row["id"],
                "name": spec.get("name", ""),
                "color": row["tracker"]["color"] if row["tracker"] else "",
                "stage": stage,
                "stage_label": cv.STAGE_LABELS.get(stage, ""),
                "paused": bool(spec.get("paused")),
                "progress": cv.stage_progress(spec, row["seen_days"], row["episodes"], today, row["failed"])
                if spec
                else None,
                "held_days": held.get(row["id"], 0),
                "readiness": history["readiness"][row["id"]],
                "segments": history["segments"][row["id"]],
            }
        )
    return {
        "since": history["days"][0]["date"] if history["days"] else today.isoformat(),
        "until": today.isoformat(),
        "days": history["days"],
        "habits": out_habits,
        "deviations": cv.deviations_by_month(episodes, today),
    }


@router.get("/habits")
def list_habits(
    include_archived: bool = False,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _settle_timers(db, current_user)
    query = db.query(models.CultivatedHabit).filter(models.CultivatedHabit.user_id == current_user.id)
    if not include_archived:
        query = query.filter(models.CultivatedHabit.archived_at.is_(None))
    return [_compact(_analyse(db, current_user, h, history_days=14)) for h in query.order_by(models.CultivatedHabit.id)]


@router.post("/habits", status_code=status.HTTP_201_CREATED)
def create_habit(
    payload: HabitCreate,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    spec = dict(payload.spec)
    spec.setdefault("stage", "formation")
    spec[cv.STAGE_SET] = True
    spec[cv.LEVEL_SET] = False
    spec[cv.PAUSED] = False
    today = _today(current_user)
    spec.setdefault("start_date", today.isoformat())
    if payload.effective_from is not None:
        _check_day("effective_from", payload.effective_from, today)
    try:
        cv.validate_spec(payload.kind, spec)
    except cv.PassportError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    if spec.get("levels"):
        spec = cv.apply_rung(spec, cv.current_level_number(spec))
    # A planned habit starts forming by itself on its start date.
    if spec["stage"] == "planned" and date.fromisoformat(str(spec["start_date"])) <= today:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Запланованій звичці потрібна дата початку в майбутньому",
        )

    tracker_type = KIND_TRACKER_TYPES[payload.kind]
    if payload.tracker_id is not None:
        tracker = require_tracker_access(db, current_user.id, payload.tracker_id, write=True)
        if tracker.type != tracker_type:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Для звички типу «{payload.kind}» потрібна звичка-трекер типу «{tracker_type}»",
            )
        tracker_id = tracker.id
        spec[cv.PAUSED] = not tracker.is_active  # a habit on a stopped tracker starts paused
    elif payload.create_tracker:
        level = spec.get("level") or {}
        tracker = models.Tracker(
            owner_id=current_user.id,
            name=str(spec["name"]).strip(),
            description=str(spec.get("description") or ""),
            category="Культивація",
            type=tracker_type,
            unit="год" if payload.kind == "sleep" else str(spec.get("unit") or ""),
            units_per_amount=float(level.get("min_sleep_h") or level.get("min_amount") or 0),
            units_per="day",
            units_per_interval=1,
            impact_per="day",
            start_date=utcnow(),
            current_streak_start_date=utcnow(),
        )
        db.add(tracker)
        db.flush()
        tracker_id = tracker.id
    else:
        tracker_id = None

    habit = models.CultivatedHabit(user_id=current_user.id, tracker_id=tracker_id, kind=payload.kind)
    db.add(habit)
    db.flush()
    db.add(
        models.CultivationPassportVersion(
            habit_id=habit.id,
            effective_from=(payload.effective_from or today).isoformat(),
            reason=payload.reason.strip() or "Створення звички",
            author=author,
            spec_json=json.dumps(spec, ensure_ascii=False),
        )
    )
    analysis = _analyse_or_rollback(db, current_user, habit)
    webhooks.enqueue(
        db,
        current_user.id,
        "habit.created",
        {
            "habit_id": habit.id,
            "tracker_id": habit.tracker_id,
            "kind": habit.kind,
            "name": str(spec.get("name") or ""),
            "stage": spec.get("stage"),
        },
    )
    db.commit()
    return analysis


@router.get("/habits/{habit_id}")
def get_habit(
    habit_id: int,
    history_days: int = Query(90, ge=0, le=3650),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _settle_timers(db, current_user)
    return _analyse(db, current_user, _get_habit(db, current_user, habit_id), history_days=history_days)


@router.get("/habits/{habit_id}/days")
def habit_days(
    habit_id: int,
    start: Optional[date] = None,
    end: Optional[date] = None,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _settle_timers(db, current_user)
    habit = _get_habit(db, current_user, habit_id)
    today = _today(current_user)
    days = _days_until(db, current_user, habit, min(end or today, today), today)
    return [d.as_dict() for d in days if (start is None or d.date >= start)]


def _days_until(db: Session, user: models.User, habit: models.CultivatedHabit, until: date, today: date) -> list[cv.Day]:
    versions = _versions(db, habit)
    tracker = _tracker_info(db, habit)
    return cv.build_days(
        habit.kind,
        versions,
        _observations(db, habit, user, versions),
        _marks(db, habit),
        _modes(db, habit),
        until,
        today=today,
        tracked=tracker is not None,
        unit=tracker["unit"] if tracker else "",
    )


def _tracker_habit(db: Session, user_id: int, tracker_id: int) -> models.CultivatedHabit | None:
    """The user's habit fed by this tracker: an active one before an archived one."""
    return (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.tracker_id == tracker_id, models.CultivatedHabit.user_id == user_id)
        .order_by(models.CultivatedHabit.archived_at.isnot(None), models.CultivatedHabit.id)
        .first()
    )


def _evaluation_schedule(db: Session, habit: models.CultivatedHabit) -> DayOff | None:
    try:
        versions = _versions(db, habit)
        if any(v["spec"].get(cv.STRICT_WEEKDAYS) is True and v["spec"].get("weekdays") for v in versions):
            return lambda day: cv.off_schedule(cv.spec_for(versions, day), day)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None  # an unreadable passport must not break generic tracker statistics
    return None


def tracker_evaluation_schedule(db: Session, user_id: int, tracker_id: int) -> DayOff | None:
    habit = _tracker_habit(db, user_id, tracker_id)
    return _evaluation_schedule(db, habit) if habit else None


def tracker_evaluation_schedules(db: Session, user_id: int, tracker_ids: list[int]) -> dict[int, DayOff]:
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == user_id, models.CultivatedHabit.tracker_id.in_(tracker_ids))
        .order_by(models.CultivatedHabit.archived_at.isnot(None), models.CultivatedHabit.id)
        .all()
    )
    by_tracker = {}
    for habit in habits:
        by_tracker.setdefault(habit.tracker_id, habit)
    return {
        tracker_id: day_off
        for tracker_id, habit in by_tracker.items()
        if (day_off := _evaluation_schedule(db, habit)) is not None
    }


def _evening_window(db: Session, user: models.User, habit: models.CultivatedHabit) -> tuple[datetime, datetime] | None:
    """The current day of an evening "done by" habit, in UTC: from 06:00 to 06:00 local; None for any other habit.

    Done after midnight, such a habit still counts for the evening before, so
    its tracker's "today" must not start at midnight either.
    """
    tz = resolve_timezone(user.timezone)
    now = utcnow().astimezone(tz)
    day = now.date() - timedelta(days=1) if now.time() < cv.EVENING_DAY_END else now.date()
    try:
        versions = _versions(db, habit)
        if not (
            cv.evening_habit(habit.kind, cv.spec_for(versions, day))
            and cv.evening_habit(habit.kind, cv.spec_for(versions, now.date()))
        ):
            return None
    except (cv.PassportError, ValueError, TypeError, KeyError):
        return None  # an unreadable passport must not break the tracker page or the dashboard
    start = datetime.combine(day, cv.EVENING_DAY_END, tz)
    end = datetime.combine(day + timedelta(days=1), cv.EVENING_DAY_END, tz)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def tracker_evening_window(db: Session, user: models.User, tracker_id: int) -> tuple[datetime, datetime] | None:
    """The day window of the evening habit this tracker feeds, if it feeds one."""
    habit = _tracker_habit(db, user.id, tracker_id)
    return _evening_window(db, user, habit) if habit is not None else None


def evening_windows(db: Session, user: models.User) -> dict[int, tuple[datetime, datetime]]:
    """``{tracker_id: day window}`` for every tracker of the user that feeds an evening habit."""
    out: dict[int, tuple[datetime, datetime]] = {}
    tracker_ids = {
        row.tracker_id
        for row in db.query(models.CultivatedHabit.tracker_id).filter(
            models.CultivatedHabit.user_id == user.id, models.CultivatedHabit.kind == "boolean"
        )
        if row.tracker_id is not None
    }
    for tracker_id in tracker_ids:
        window = tracker_evening_window(db, user, tracker_id)
        if window is not None:
            out[tracker_id] = window
    return out


def tracker_day_states(
    db: Session, user: models.User, tracker_id: int
) -> Optional[dict[str, tuple[str, str, str | None, bool]]]:
    """``{date: (status, warning, first_at, first_next_day)}`` of the user's habit on this tracker, for its heatmap.

    The amount alone hides a failure: a late wake still logs hours of sleep.
    ``first_at`` is the HH:MM of the day's first log, which a "done by" goal
    is judged by. None when no readable habit feeds the tracker; a habit that
    has not started yet gives an empty dict, and its map is still one of day states.
    """
    habit = _tracker_habit(db, user.id, tracker_id)
    if habit is None:
        return None
    tracker = _tracker_info(db, habit)
    today = _today(user)
    if habit.kind == "sleep":
        # Its heatmap runs on the calendar, as its nights do: the morning a night ends on comes even before the day start.
        today = max(today, utcnow().astimezone(resolve_timezone(user.timezone)).date())
    try:
        days = cv.build_days(
            habit.kind,
            _versions(db, habit),
            _observations(db, habit, user),
            _marks(db, habit),
            _modes(db, habit),
            today,
            unit=tracker["unit"] if tracker else "",
        )
    except (cv.PassportError, ValueError, TypeError, KeyError):
        return None  # an unreadable passport must not break the tracker page
    return {
        day.date.isoformat(): (
            day.status,
            day.warning,
            f"{day.first_at:%H:%M}" if day.first_at else None,
            day.first_late,
        )
        for day in days
    }


def _analyse_or_rollback(db: Session, user: models.User, habit: models.CultivatedHabit) -> dict:
    """Analyse pending changes before commit, so nothing unreadable is ever stored."""
    db.flush()
    try:
        return _analyse(db, user, habit)
    except (cv.PassportError, ValueError, TypeError, KeyError) as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Паспорт не вдається застосувати: {exc}"
        ) from None


def _announce_habit(db: Session, user: models.User, habit: models.CultivatedHabit, change: str, **details: Any) -> None:
    """Queue ``habit.updated``: ``change`` says what moved (passport, pause or mode)."""
    webhooks.enqueue(
        db,
        user.id,
        "habit.updated",
        {"habit_id": habit.id, "tracker_id": habit.tracker_id, "change": change, **details},
    )


def _add_version(
    db: Session,
    habit: models.CultivatedHabit,
    user: models.User,
    spec: dict,
    reason: str,
    effective_from: Optional[date],
    author: str,
    level_move: tuple[int, int] | None = None,
    paused: bool | None = None,
) -> dict:
    # Like stage_set, the level_set mark belongs to this version alone: only the level button writes a move.
    spec = {k: v for k, v in spec.items() if k != cv.LEVEL_SET}
    spec[cv.LEVEL_SET] = {"from": level_move[0], "to": level_move[1]} if level_move else False
    # The pause is the tracker switch's alone: every other writer keeps the value in force.
    spec[cv.PAUSED] = bool((cv.latest_spec(_versions(db, habit)) or {}).get(cv.PAUSED)) if paused is None else paused
    try:
        cv.validate_spec(habit.kind, spec)
    except cv.PassportError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    versions = _versions(db, habit)
    today = _today(user)
    effective = effective_from or today
    # A future date would show the new stage now but count the old one in ranks,
    # and could not be undone, because history only moves forward.
    _check_day("effective_from", effective, today)
    if versions and effective < versions[-1]["effective_from"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Дата чинності раніша за останню версію ({versions[-1]['effective_from'].isoformat()}): "
            "історію паспорта не переписуємо",
        )
    db.add(
        models.CultivationPassportVersion(
            habit_id=habit.id,
            effective_from=effective.isoformat(),
            reason=reason.strip(),
            author=author,
            spec_json=json.dumps(spec, ensure_ascii=False),
        )
    )
    analysis = _analyse_or_rollback(db, user, habit)
    if spec.get(cv.STAGE_SET):
        # The criteria act the same day: a stage they move away from at once
        # would only leave a version nobody can take back.
        data = _load(db, user, habit)
        held = _stage_now(data, effective)
        if held != spec.get("stage"):
            why = next(
                (c["reason"] for c in reversed(data["stage_changes"]) if c["auto"] and c["date"] == effective), ""
            )
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Критерії одразу переводять звичку на етап «{cv.STAGE_LABELS.get(held, held)}». {why}".strip(),
            )
    _announce_habit(
        db,
        user,
        habit,
        "passport",
        stage=spec.get("stage"),
        paused=bool(spec.get(cv.PAUSED)),
        effective_from=effective.isoformat(),
        author=author,
    )
    db.commit()
    return analysis


@router.post("/habits/{habit_id}/versions", status_code=status.HTTP_201_CREATED)
def change_passport(
    habit_id: int,
    payload: PassportChange,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record a new passport version.  Nothing is overwritten: the old one stays in history."""
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    if (payload.spec is None) == (payload.patch is None):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Передайте або spec, або patch")
    current, stage = _current_spec(db, current_user, habit, payload.effective_from)
    spec = dict(payload.spec) if payload.spec is not None else cv.merge_patch(current, payload.patch)
    spec = _keep_ladder(current, spec, set(payload.spec if payload.spec is not None else payload.patch))
    # Only a stage other than the one the habit has then is a move by hand.
    spec[cv.STAGE_SET] = spec.get("stage") != stage
    return _add_version(db, habit, current_user, spec, payload.reason, payload.effective_from, author)


def _keep_ladder(current: dict, spec: dict, touched: set[str]) -> dict:
    """An edited passport whose own level fields still match its current rung.

    The level moves only through ``/level``, where the stage rules apply; an edit
    of the ladder carries its current rung into the passport, and an edit of the
    passport's own fields is written back into that rung.
    """
    levels = spec.get("levels")
    if not levels:
        if cv.current_level_number(current) > 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.LEVEL_MOVE_REFUSED)
        spec.pop("current_level", None)
        return spec
    had = bool(current.get("levels"))
    number = cv.current_level_number(spec)
    if had and number != cv.current_level_number(current):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.LEVEL_MOVE_REFUSED)
    if not had and number != 1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.NEW_LADDER_AT_ONE)
    if not isinstance(levels, list) or not all(isinstance(rung, dict) for rung in levels):
        return spec  # validate_spec names the problem
    if number > len(levels):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.CURRENT_RUNG_KEPT)
    if "levels" in touched or not had:
        return cv.apply_rung(spec, number)
    if touched & set(cv.LEVEL_FIELDS):
        return cv.mirror_rung(spec)
    return spec


def _current_spec(
    db: Session, user: models.User, habit: models.CultivatedHabit, effective_from: date | None
) -> tuple[dict, str | None]:
    """The latest passport with the stage the habit has on ``effective_from`` (today by default)."""
    data = _load(db, user, habit)
    day = effective_from or data["today"]
    # The staged passport carries the derived level and rung, so every edit builds on what the habit really has.
    found = cv.spec_for(data["staged"], day) or cv.latest_spec(data["staged"]) or {}
    current = copy.deepcopy(found)
    return current, current.get("stage")


def sync_habit_pause(db: Session, habit: models.CultivatedHabit, paused: bool, author: str) -> bool:
    """Bring one habit's pause in step with its tracker: a version from today, only on a change.

    Nothing is committed here and the passport is not validated again, so an old passport cannot
    block the tracker switch; the caller commits the tracker and the version together.
    """
    user = db.get(models.User, habit.user_id)
    raw = cv.latest_spec(_versions(db, habit)) or {}
    if user is None or not raw or bool(raw.get(cv.PAUSED)) == paused:
        return False
    if paused:
        _stop_timer(db, user, habit)
    spec, _stage = _current_spec(db, user, habit, None)
    # Not a hand-made move: a resume after a whole paused day begins a new attempt by itself.
    spec[cv.STAGE_SET] = False
    spec[cv.LEVEL_SET] = False
    spec[cv.PAUSED] = paused
    db.add(
        models.CultivationPassportVersion(
            habit_id=habit.id,
            effective_from=_today(user).isoformat(),
            reason="Звичку призупинено" if paused else "Звичку відновлено",
            author=author,
            spec_json=json.dumps(spec, ensure_ascii=False),
        )
    )
    db.flush()
    _announce_habit(db, user, habit, "pause", paused=paused, author=author)
    return True


def sync_pause(db: Session, tracker: models.Tracker, request: Request) -> None:
    """Pause or resume the habits a tracker feeds so that they follow it (a stopped or archived tracker pauses)."""
    # Publish the pending tracker change within this transaction before reading
    # timers, so a concurrent start sees either the active or the paused habit.
    db.flush()
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.tracker_id == tracker.id, models.CultivatedHabit.archived_at.is_(None))
        .all()
    )
    changes = [h for h in habits if bool((cv.latest_spec(_versions(db, h)) or {}).get(cv.PAUSED)) == tracker.is_active]
    if not changes:
        return
    author = _require_write(request)
    for habit in changes:
        sync_habit_pause(db, habit, not tracker.is_active, author)


@router.post("/habits/{habit_id}/stage", status_code=status.HTTP_201_CREATED)
def change_stage(
    habit_id: int,
    payload: StageChange,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Put the habit on a stage by hand; the criteria then move it on from there."""
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    current, stage = _current_spec(db, current_user, habit, payload.effective_from)
    if stage == payload.stage:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Звичка вже на цьому етапі")
    spec = cv.merge_patch(current, {"stage": payload.stage, cv.STAGE_SET: True})
    return _add_version(db, habit, current_user, spec, payload.reason, payload.effective_from, author)


@router.post("/habits/{habit_id}/level", status_code=status.HTTP_201_CREATED)
def change_level(
    habit_id: int,
    payload: LevelChange,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Move the habit one rung of its ladder; the day states then follow the new level."""
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    current, stage = _current_spec(db, current_user, habit, payload.effective_from)
    levels = current.get("levels") or []
    number = cv.current_level_number(current)
    if payload.direction == "up":
        if number >= len(levels):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.NO_NEXT_LEVEL)
        if levels[number].get("streak_days") is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=cv.auto_level_text(int(levels[number]["streak_days"]))
            )
        if stage != "integrated":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=cv.UPGRADE_NEEDS_INTEGRATION)
        target = number + 1
    else:
        if number <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Звичка вже на першому рівні")
        target = number - 1
    spec = cv.apply_rung(current, target)
    if payload.direction == "up":
        # The harder level is a new attempt: it starts in formation and has to earn its way back to integration.
        spec["stage"] = "formation"
        spec[cv.STAGE_SET] = True
    else:
        data = _load(db, current_user, habit)
        day = payload.effective_from or data["today"]
        att = _attempt_on(data, day)
        if att is not None and att.failed_on is not None:
            # The fallback after a failed attempt: back to stabilization on the easier level.
            spec["stage"] = "stabilization"
            spec[cv.STAGE_SET] = True
        else:
            # A voluntary step back: a habit that earned the level is integrated there, any other keeps its stage.
            credit = cv.simulate_stages(habit.id, data["staged"], day).get(day)
            earned = credit is not None and credit.credit >= target
            if earned:
                spec["stage"] = "integrated"
            spec[cv.STAGE_SET] = earned
    return _add_version(
        db, habit, current_user, spec, payload.reason, payload.effective_from, author, level_move=(number, target)
    )


ABOVE_FIRST_LEVEL = "Вище рівня 1 провалена спроба повертає на попередній рівень"


@router.post("/habits/{habit_id}/attempt", status_code=status.HTTP_201_CREATED)
def new_attempt(
    habit_id: int,
    payload: AttemptStart,
    request: Request,
    current_user: Annotated[models.User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    """Begin a new attempt in formation once the previous one ran out of time."""
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    data = _load(db, current_user, habit)
    att = _attempt_on(data, payload.effective_from or data["today"])
    if att is None or att.failed_on is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Спроба ще триває")
    if att.level > 1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ABOVE_FIRST_LEVEL)
    current, _stage = _current_spec(db, current_user, habit, payload.effective_from)
    spec = cv.merge_patch(current, {"stage": "formation", cv.STAGE_SET: True})
    return _add_version(db, habit, current_user, spec, payload.reason, payload.effective_from, author)


@router.post("/habits/{habit_id}/marks", status_code=status.HTTP_201_CREATED)
def mark_day(
    habit_id: int,
    payload: DayMarkCreate,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(
        None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        description="A retry of the same key returns the mark it created (200) instead of adding another.",
    ),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record a manual verdict for one day (``clear`` removes the previous one).

    A day yet to come takes only an exception (a planned day off) or its removal.
    """
    author = _require_write(request)
    habit = _writable_habit(db, current_user, habit_id)
    today = _today(current_user)
    if idempotency_key is not None:
        replay = _mark_by_ref(db, habit, idempotency_key)
        if replay is not None:
            response.status_code = status.HTTP_200_OK
            return _mark_result(db, current_user, habit, today, replay)
    planned = payload.date > today
    if planned and payload.status not in ("exception", "clear"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Наперед можна позначити лише виняток",
        )
    _check_day("date", payload.date, today + timedelta(days=PLANNED_MARK_DAYS) if planned else today)
    if payload.status != "clear" and not payload.reason.strip():
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Вкажіть причину позначки")
    mark = models.CultivationDayMark(
        habit_id=habit.id,
        date=payload.date.isoformat(),
        status=payload.status,
        reason=payload.reason.strip(),
        author=author,
        client_ref=idempotency_key,
    )
    db.add(mark)
    db.flush()
    webhooks.enqueue(
        db,
        current_user.id,
        "day.marked",
        {
            "habit_id": habit.id,
            "tracker_id": habit.tracker_id,
            "date": payload.date.isoformat(),
            "status": payload.status,
            "reason": mark.reason,
            "author": author,
            "mark_id": mark.id,
        },
    )
    try:
        db.commit()
    except IntegrityError:
        # A parallel request with the same key won the race: this one is its replay.
        db.rollback()
        replay = _mark_by_ref(db, habit, idempotency_key) if idempotency_key else None
        if replay is None:
            raise
        response.status_code = status.HTTP_200_OK
        return _mark_result(db, current_user, habit, today, replay)
    return _mark_result(db, current_user, habit, today, mark)


def _mark_by_ref(db: Session, habit: models.CultivatedHabit, client_ref: str) -> models.CultivationDayMark | None:
    return (
        db.query(models.CultivationDayMark)
        .filter(models.CultivationDayMark.habit_id == habit.id, models.CultivationDayMark.client_ref == client_ref)
        .first()
    )


def _mark_result(
    db: Session, user: models.User, habit: models.CultivatedHabit, today: date, mark: models.CultivationDayMark
) -> dict:
    """The day as the caller sees it after a mark: the evaluated day, or the plan for a day ahead."""
    day = date.fromisoformat(mark.date)
    reason = mark.reason
    if day > today:
        state = "no_data" if mark.status == "clear" else mark.status
        off = cv.off_schedule(cv.spec_for(_versions(db, habit), day), day)
        day_status = cv.OFF_SCHEDULE if off else state
        return {
            "date": day.isoformat(),
            "status": day_status,
            "status_label": cv.DAY_STATUS_LABELS[day_status],
            "reason": reason,
            "marked": state != "no_data",
            "planned": True,
        }
    days = habit_days(habit.id, day, day, user, db)
    return days[0] if days else {"date": day.isoformat(), "status": "no_data"}


@router.post("/habits/{habit_id}/modes/start", status_code=status.HTTP_201_CREATED)
def start_mode(
    habit_id: int,
    payload: ModeStart,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Enter controlled degradation: the minimum level becomes the requirement until it ends.

    That changes what counts as success, so an API token needs the user's consent.
    """
    author = _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    start = payload.start_date or _today(current_user)
    _check_day("start_date", start, _today(current_user))
    if any(m["end_date"] is None for m in _modes(db, habit)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Режим мінімуму вже активний")
    db.add(
        models.CultivationMode(
            habit_id=habit.id,
            start_date=start.isoformat(),
            reason=payload.reason.strip(),
            author=author,
        )
    )
    _announce_habit(db, current_user, habit, "mode", minimum_mode=True, start_date=start.isoformat(), author=author)
    db.commit()
    return _analyse(db, current_user, habit, history_days=14)


@router.post("/habits/{habit_id}/modes/end")
def end_mode(
    habit_id: int,
    payload: ModeEnd,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_user_confirmation(request, payload.confirmed_by_user)
    habit = _writable_habit(db, current_user, habit_id)
    row = (
        db.query(models.CultivationMode)
        .filter(models.CultivationMode.habit_id == habit.id, models.CultivationMode.end_date.is_(None))
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Режим мінімуму не активний")
    end = payload.end_date or _today(current_user)
    _check_day("end_date", end, _today(current_user))
    if end < date.fromisoformat(row.start_date):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Дата завершення раніша за початок"
        )
    row.end_date = end.isoformat()
    row.end_reason = payload.reason.strip()
    row.ended_at = utcnow()
    _announce_habit(db, current_user, habit, "mode", minimum_mode=False, end_date=end.isoformat())
    db.commit()
    return _analyse(db, current_user, habit, history_days=14)


@router.post("/habits/{habit_id}/sleep", status_code=status.HTTP_201_CREATED)
def log_sleep(
    habit_id: int,
    payload: SleepEntry,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    context: PeriodContext = Depends(get_period_context),
    db: Session = Depends(get_db),
):
    """Record one night: stored as a tracker log (amount = hours, timestamp = wake-up)."""
    _require_write(request)
    habit = _writable_habit(db, current_user, habit_id)
    if habit.kind != "sleep" or habit.tracker_id is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Це не звичка сну з трекером")
    tz = resolve_timezone(current_user.timezone)

    def aware(value: datetime) -> datetime:
        return value.replace(tzinfo=tz) if value.tzinfo is None else value

    bedtime, wake = aware(payload.bedtime), aware(payload.wake)
    # Elapsed time in UTC: the same tzinfo on both ends would subtract wall clocks.
    hours = (ensure_utc(wake) - ensure_utc(bedtime)).total_seconds() / 3600
    if bedtime.astimezone(tz).date() < cv.MIN_DATE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Дата раніша за {cv.MIN_DATE.isoformat()}"
        )
    if not 0 < hours <= 24:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Підйом має бути пізніше засинання (до 24 год)"
        )
    if wake > utcnow() + timedelta(minutes=10):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Час підйому ще не настав")
    log = create_log(
        tracker_id=habit.tracker_id,
        log=schemas.HabitLogCreate(
            amount=round(hours, 2),
            note=cv.build_note(payload.reason, payload.state, payload.note),
            timestamp=wake,
        ),
        timestamp=None,
        current_user=current_user,
        context=context,
        db=db,
        response=Response(),
        idempotency_key=None,
    )
    wake_day = wake.astimezone(tz).date()
    # Before the day start the night's morning is still ahead of the user's day: it is judged all the same.
    today = max(_today(current_user), wake_day)
    day = next((d.as_dict() for d in _days_until(db, current_user, habit, wake_day, today) if d.date == wake_day), None)
    return {"log_id": log.id, "hours": round(hours, 2), "day": day}


@router.post("/habits/{habit_id}/archive")
def archive_habit(
    habit_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_write(request)
    habit = _get_habit(db, current_user, habit_id, lock=True)
    if habit.archived_at is None:
        _stop_timer(db, current_user, habit)
    already = habit.archived_at is not None
    habit.archived_at = habit.archived_at or utcnow()
    if not already:
        webhooks.enqueue(
            db, current_user.id, "habit.archived", {"habit_id": habit.id, "tracker_id": habit.tracker_id}
        )
    db.commit()
    return {"id": habit.id, "archived": True}


@router.post("/habits/{habit_id}/unarchive")
def unarchive_habit(
    habit_id: int,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _require_write(request)
    habit = _get_habit(db, current_user, habit_id)
    was_archived = habit.archived_at is not None
    habit.archived_at = None
    tracker = db.get(models.Tracker, habit.tracker_id) if habit.tracker_id else None
    if tracker is not None:
        sync_habit_pause(db, habit, not tracker.is_active, _author(request))
    if was_archived:
        webhooks.enqueue(
            db, current_user.id, "habit.unarchived", {"habit_id": habit.id, "tracker_id": habit.tracker_id}
        )
    db.commit()
    return {"id": habit.id, "archived": False}


@router.get("/rank")
def rank(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _rank(db, current_user)


@router.get("/profile")
def get_profile(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    ranks, custom = _profile(db, current_user)
    return {"ranks": ranks, "custom_ladder": custom, "default_ranks": cv.DEFAULT_RANKS}


@router.put("/profile")
def update_profile(
    payload: ProfileUpdate,
    request: Request,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if _author(request) == "api":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Систему рангів змінює лише користувач у вебінтерфейсі"
        )
    ranks = None
    if payload.ranks is not None:
        try:
            ranks = cv.validate_ranks(payload.ranks)
        except cv.PassportError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    row = db.query(models.CultivationProfile).filter(models.CultivationProfile.user_id == current_user.id).first()
    if row is None:
        row = models.CultivationProfile(user_id=current_user.id)
        db.add(row)
    if "ranks" in payload.model_fields_set:
        row.ranks_json = json.dumps(ranks, ensure_ascii=False) if ranks else ""
    db.commit()
    return get_profile(current_user, db)


def export_cultivation(db: Session, user: models.User) -> dict:
    """Full cultivation history for backups and the JSON export."""
    habits = (
        db.query(models.CultivatedHabit)
        .filter(models.CultivatedHabit.user_id == user.id)
        .order_by(models.CultivatedHabit.id)
    )
    profile = db.query(models.CultivationProfile).filter(models.CultivationProfile.user_id == user.id).first()
    out = {"habits": [], "profile": None}
    for habit in habits:
        tracker = _tracker_info(db, habit)
        marks = (
            db.query(models.CultivationDayMark)
            .filter(models.CultivationDayMark.habit_id == habit.id)
            .order_by(models.CultivationDayMark.id)
            .all()
        )
        out["habits"].append(
            {
                "id": habit.id,
                "kind": habit.kind,
                "tracker_id": habit.tracker_id,
                "tracker_name": tracker["name"] if tracker else None,
                "archived_at": habit.archived_at.isoformat() if habit.archived_at else None,
                "versions": [_version_out(v, keep_internal=True) for v in _versions(db, habit)],
                "marks": [
                    {
                        "date": m.date,
                        "status": m.status,
                        "reason": m.reason,
                        "author": m.author,
                        "created_at": ensure_utc(m.created_at).isoformat() if m.created_at else None,
                    }
                    for m in marks
                ],
                "modes": [
                    {
                        **m,
                        "start_date": m["start_date"].isoformat(),
                        "end_date": m["end_date"].isoformat() if m["end_date"] else None,
                    }
                    for m in _modes(db, habit)
                ],
            }
        )
    if profile is not None:
        out["profile"] = {"ranks": json.loads(profile.ranks_json) if profile.ranks_json else None}
    return out


@router.get("/export")
def export(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    return export_cultivation(db, current_user)


@router.get("/vocabulary")
def vocabulary(_user: models.User = Depends(get_current_user)):
    """Labels for stages, day states and habit kinds, for clients and agents."""
    return {
        "stages": cv.STAGE_LABELS,
        "day_statuses": cv.DAY_STATUS_LABELS,
        "mark_statuses": list(cv.MARK_STATUSES),
        "kinds": list(cv.HABIT_KINDS),
        "spec_defaults": {
            cv.STRICT_WEEKDAYS: False,
            "rules": cv.DEFAULT_RULES,
            "stabilization": cv.DEFAULT_STABILIZATION,
            "integration": cv.DEFAULT_INTEGRATION,
            "maintenance": cv.DEFAULT_MAINTENANCE,
        },
    }
