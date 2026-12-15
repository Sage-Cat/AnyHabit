"""Habit cultivation: passports, day states, deviations, recovery, stages and ranks.

AnyHabit trackers hold the raw facts (logs, relapses).  A *cultivated habit*
links one tracker to a versioned passport (goal, criteria, current sub-goal,
minimum safe level, stage) and derives from both:

* a state for every calendar day — success, minimum, fail, exception, no data;
  a missing record is never treated as a failure;
* deviation episodes and the time it took to recover from each one;
* readiness checks for the next stage (recommendations only — the stage itself
  changes only through an explicit passport version);
* a cultivation rank computed solely from the stages in the passports.

Everything here is pure: the router loads rows and passes plain data in.
"""

from __future__ import annotations

import bisect
import copy
import math
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

STAGES = ("planned", "formation", "stabilization", "integrated")
STAGE_LABELS = {
    "planned": "Запланована",
    "formation": "Формування",
    "stabilization": "Стабілізація",
    "integrated": "Інтегрована",
}
STRICT_WEEKDAYS = "strict_weekdays"
OFF_SCHEDULE = "off_schedule"
DAY_STATUSES = ("success", "minimum", "fail", "exception", "open", "no_data", "unrated", "invalid", OFF_SCHEDULE)
DAY_STATUS_LABELS = {
    "success": "Успіх",
    "minimum": "Мінімум",
    "fail": "Порушення",
    "exception": "Виняток",
    "open": "Триває",
    "no_data": "Немає даних",
    "unrated": "Без критерію",
    "invalid": "Перевірити запис",
    OFF_SCHEDULE: "За розкладом вихідний",
}
MARK_STATUSES = ("success", "minimum", "fail", "exception", "clear")
HABIT_KINDS = ("sleep", "build", "boolean", "quit")

MAX_VALID_SLEEP_HOURS = 16.0
MIN_NIGHT_HOURS = 1.0  # shorter sleep logs are naps or accidental taps

DEFAULT_RULES = {"confirm_days": 2, "recovery_ok_days": 2}
DEFAULT_STABILIZATION = {"window_days": 14, "min_success_rate": 0.7, "min_observed_days": 10, "drop_rate": 0.5}
DEFAULT_INTEGRATION = {
    "window_days": 42,
    "min_success_rate": 0.85,
    "max_recovery_days": 2,
    "min_observed_days": 30,
    "max_deviation_days": 7,
}
# min_observed_days applies to the success-rate rule only: after a return to an
# easier level one failed day must not drop the habit out of integration.
DEFAULT_MAINTENANCE = {"window_days": 28, "min_success_rate": 0.6, "max_deviation_days": 7, "min_observed_days": 7}


class PassportError(ValueError):
    """A passport (or a change to it) is not valid."""


# ---------------------------------------------------------------------------
# Passport helpers
# ---------------------------------------------------------------------------


def parse_hhmm(value: str) -> time:
    try:
        return datetime.strptime(str(value), "%H:%M").time()
    except (TypeError, ValueError) as exc:
        raise PassportError(f"Час має бути у форматі ГГ:ХХ, отримано «{value}»") from exc


def section(spec: dict | None, key: str, defaults: dict) -> dict:
    return {**defaults, **((spec or {}).get(key) or {})}


def level_defined(kind: str, level: dict | None) -> bool:
    if kind == "sleep":
        return bool(level) and any(
            level.get(k) is not None for k in ("bed_by", "wake_by", "min_sleep_h", "max_sleep_h")
        )
    # boolean / quit are judged by the presence of an event; build may add a threshold
    return True


# Dates before this are typos, and would make every request walk decades of days.
MIN_DATE = date(2000, 1, 1)
RANK_REQ_KEYS = {"active", "stabilizing", "integrated", "durable", "by_level"}


def check_number(
    label: str,
    value,
    *,
    integer: bool = False,
    low: float | None = None,
    high: float | None = None,
    low_exclusive: bool = False,
) -> float:
    """A finite number within bounds, or a PassportError naming the field."""
    kind = "ціле число" if integer else "число"
    # Strings are refused even when they look numeric: later code sorts and
    # compares these values, and "2" next to 1 would break every overview.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PassportError(f"{label}: очікується {kind}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PassportError(f"{label}: очікується {kind}") from None
    if not math.isfinite(number) or (integer and not number.is_integer()):
        raise PassportError(f"{label}: очікується {kind}")
    if low is not None and (number <= low if low_exclusive else number < low):
        raise PassportError(f"{label}: має бути {'більше' if low_exclusive else 'не менше'} {low:g}")
    if high is not None and number > high:
        raise PassportError(f"{label}: має бути не більше {high:g}")
    return int(number) if integer else number


def evening_minutes(value: time) -> int:
    """Minutes on an evening-anchored clock: times before 12:00 belong to the next day (23:30 < 00:00 < 00:30)."""
    minutes = value.hour * 60 + value.minute
    return minutes + 24 * 60 if value.hour < 12 else minutes


def check_date(label: str, value) -> date:
    try:
        if not isinstance(value, str):
            raise ValueError
        day = date.fromisoformat(value)
    except ValueError:
        raise PassportError(f"{label}: очікується дата РРРР-ММ-ДД, отримано «{value}»") from None
    if day < MIN_DATE:
        raise PassportError(f"{label}: дата раніша за {MIN_DATE.isoformat()}")
    return day


def _check_level(label: str, level) -> None:
    if level is None:
        return
    if not isinstance(level, dict):
        raise PassportError(f"{label}: очікується об'єкт")
    for key in ("bed_by", "wake_by", "done_by"):
        if level.get(key) is not None:
            parse_hhmm(level[key])
    bounds = {}
    for bound in ("min_sleep_h", "max_sleep_h"):
        if level.get(bound) is not None:
            bounds[bound] = check_number(
                f"{label}.{bound}", level[bound], low=0, low_exclusive=True, high=MAX_VALID_SLEEP_HOURS
            )
    if len(bounds) == 2 and bounds["min_sleep_h"] > bounds["max_sleep_h"]:
        raise PassportError(f"{label}: мінімальна тривалість більша за максимальну")
    if level.get("min_amount") is not None:
        check_number(f"{label}.min_amount", level["min_amount"], low=0)


def _check_levels(kind: str, spec: dict) -> None:
    levels = spec.get("levels")
    if levels is None:
        if spec.get("current_level") is not None:
            raise PassportError("current_level: потрібна драбина levels")
        return
    if not isinstance(levels, list) or not levels:
        raise PassportError("levels: очікується непорожній список")
    previous_streak = None
    for i, rung in enumerate(levels):
        if not isinstance(rung, dict):
            raise PassportError(f"levels[{i}]: очікується об'єкт")
        if rung.get("name") is not None and not isinstance(rung["name"], str):
            raise PassportError(f"levels[{i}].name: очікується рядок")
        for key in ("level", "tolerance", "minimum"):
            _check_level(f"levels[{i}].{key}", rung.get(key))
        streak = rung.get("streak_days")
        if streak is not None:
            if kind != "quit":
                raise PassportError(f"levels[{i}].streak_days: серія без зриву можлива лише для звичок quit")
            if not isinstance(streak, int) or isinstance(streak, bool):
                raise PassportError(f"levels[{i}].streak_days: очікується ціле число")
            check_number(f"levels[{i}].streak_days", streak, integer=True, low=1, high=36500)
            if previous_streak is not None and streak <= previous_streak:
                raise PassportError(f"levels[{i}].streak_days: має зростати по драбині")
            previous_streak = streak
        # A rung without a requirement would leave every day unrated once the habit reached it;
        # a quit habit has none to give (a day without a relapse is the requirement).
        if kind != "quit" and (rung.get("level") is None or not level_defined(kind, rung["level"])):
            raise PassportError(f"levels[{i}].level: рівню потрібна вимога")
    if spec.get("current_level") is not None:
        check_number("current_level", spec["current_level"], integer=True, low=1, high=len(levels))


def validate_spec(kind: str, spec: dict) -> None:
    """Reject anything the calculations below could not read.

    A passport that passed here must never make a later request fail, because
    history is append-only: a broken version could not be taken back.
    """
    if not isinstance(spec, dict):
        raise PassportError("Паспорт має бути об'єктом")
    if not str(spec.get("name") or "").strip():
        raise PassportError("Потрібна назва звички")
    if spec.get("stage") not in STAGES:
        raise PassportError(f"Етап має бути одним із: {', '.join(STAGES)}")
    if spec.get("start_date") is not None:
        check_date("start_date", spec["start_date"])
    if spec.get(PAUSED) is not None and not isinstance(spec[PAUSED], bool):
        raise PassportError("paused: очікується true або false")
    if spec.get("priority") is not None:
        check_number("priority", spec["priority"])
    if STRICT_WEEKDAYS in spec and not isinstance(spec[STRICT_WEEKDAYS], bool):
        raise PassportError(f"{STRICT_WEEKDAYS}: очікується true або false")
    weekdays = spec.get("weekdays")
    if weekdays is not None:
        if not isinstance(weekdays, list) or not weekdays:
            raise PassportError("weekdays: очікується непорожній список днів тижня (1 — понеділок, 7 — неділя)")
        for value in weekdays:
            check_number("weekdays", value, integer=True, low=1, high=7)
        if len(set(weekdays)) != len(weekdays):
            raise PassportError("weekdays: дні тижня не повинні повторюватися")
    _check_level("level", spec.get("level"))
    _check_level("minimum", spec.get("minimum"))
    _check_level("tolerance", spec.get("tolerance"))
    _check_levels(kind, spec)
    subgoals = spec.get("subgoals")
    if subgoals is not None and not isinstance(subgoals, list):
        raise PassportError("subgoals: очікується список")
    for i, subgoal in enumerate(subgoals or []):
        if not isinstance(subgoal, dict):
            raise PassportError(f"subgoals[{i}]: очікується об'єкт")
        _check_level(f"subgoals[{i}].level", subgoal.get("level"))
    for key in ("rules", "stabilization", "integration", "maintenance"):
        if spec.get(key) is not None and not isinstance(spec[key], dict):
            raise PassportError(f"{key}: очікується об'єкт")
    rules = section(spec, "rules", DEFAULT_RULES)
    check_number("rules.confirm_days", rules["confirm_days"], integer=True, low=1, high=365)
    check_number("rules.recovery_ok_days", rules["recovery_ok_days"], integer=True, low=1, high=365)
    for key, defaults in (
        ("stabilization", DEFAULT_STABILIZATION),
        ("integration", DEFAULT_INTEGRATION),
        ("maintenance", DEFAULT_MAINTENANCE),
    ):
        block = section(spec, key, defaults)
        check_number(f"{key}.min_success_rate", block["min_success_rate"], low=0, low_exclusive=True, high=1)
        if key == "stabilization":
            check_number(f"{key}.drop_rate", block["drop_rate"], low=0, low_exclusive=True, high=1)
            # Above the promotion threshold the same days would both promote and demote.
            explicit = (spec.get(key) or {}).get("drop_rate")
            if explicit is not None and float(explicit) > float(block["min_success_rate"]):
                raise PassportError(f"{key}.drop_rate: не може бути вищим за min_success_rate")
        check_number(f"{key}.window_days", block["window_days"], integer=True, low=1, high=3650)
        for name in ("min_observed_days", "max_recovery_days", "max_deviation_days"):
            if name in block:
                check_number(f"{key}.{name}", block[name], integer=True, low=0, high=3650)
        if key == "stabilization" and block.get("formation_days") is not None:
            check_number(f"{key}.formation_days", block["formation_days"], integer=True, low=1, high=365)


def _check_by_level(name: str, value) -> dict[str, int]:
    """``{level: count}`` with the keys as strings (JSON has no other kind)."""
    if not isinstance(value, dict):
        raise PassportError(f"Ранг «{name}»: by_level має бути об'єктом {{рівень: кількість}}")
    out: dict[str, int] = {}
    for key, count in value.items():
        if isinstance(key, str):
            if not key.isascii() or not key.isdigit():
                raise PassportError(f"Ранг «{name}»: by_level: рівень має бути цілим числом")
            level = int(key)
        else:
            level = int(check_number(f"Ранг «{name}»: by_level: рівень", key, integer=True))
        if not 1 <= level <= 100:
            raise PassportError(f"Ранг «{name}»: by_level: рівень має бути від 1 до 100")
        if str(level) in out:
            raise PassportError(f"Ранг «{name}»: by_level: рівень {level} повторено")
        out[str(level)] = check_number(f"Ранг «{name}»: by_level[{level}]", count, integer=True, low=0, high=100000)
    return out


def validate_ranks(ranks) -> list[dict]:
    """Check a custom rank ladder and return it with every ``req`` present."""
    if not isinstance(ranks, list) or not ranks:
        raise PassportError("Порожній список рангів")
    out = []
    for i, rank in enumerate(ranks):
        if not isinstance(rank, dict) or not str(rank.get("name") or "").strip():
            raise PassportError(f"Ранг {i + 1}: потрібна назва")
        req = rank.get("req") or {}
        if not isinstance(req, dict):
            raise PassportError(f"Ранг «{rank['name']}»: req має бути об'єктом")
        unknown = set(req) - RANK_REQ_KEYS
        if unknown:
            raise PassportError(f"Невідомі вимоги рангу: {', '.join(sorted(unknown))}")
        if "active" in req and not isinstance(req["active"], bool):
            raise PassportError(f"Ранг «{rank['name']}»: active має бути true або false")
        if "stabilizing" in req and not isinstance(req["stabilizing"], bool):
            check_number(f"Ранг «{rank['name']}»: stabilizing", req["stabilizing"], integer=True, low=0, high=1000)
        if "integrated" in req:
            check_number(f"Ранг «{rank['name']}»: integrated", req["integrated"], integer=True, low=0, high=1000)
        if "by_level" in req:
            req = {**req, "by_level": _check_by_level(rank["name"], req["by_level"])}
        if "durable" in req:
            durable = req["durable"]
            if not isinstance(durable, list) or len(durable) != 2:
                raise PassportError(f"Ранг «{rank['name']}»: durable має бути [кількість, днів]")
            check_number(f"Ранг «{rank['name']}»: durable[0]", durable[0], integer=True, low=0, high=1000)
            check_number(f"Ранг «{rank['name']}»: durable[1]", durable[1], integer=True, low=1, high=36500)
        out.append({**rank, "req": req})
    return out


def merge_patch(spec: dict, patch: dict) -> dict:
    """RFC 7386-style merge: nested dicts merge, ``None`` deletes, lists replace."""
    out = copy.deepcopy(spec)
    for key, value in (patch or {}).items():
        if value is None:
            out.pop(key, None)
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge_patch(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def spec_for(versions: list[dict], day: date) -> dict | None:
    """Passport in force on ``day``; versions are sorted by (effective_from, id)."""
    current = None
    for version in versions:
        if version["effective_from"] <= day:
            current = version["spec"]
    return current


def latest_spec(versions: list[dict]) -> dict | None:
    return max(versions, key=lambda v: (v["effective_from"], v["id"]))["spec"] if versions else None


def level_text(kind: str, level: dict | None, unit: str = "") -> str:
    level = level or {}
    if kind == "sleep":
        if not level_defined(kind, level):
            return "не задано"
        parts = []
        if level.get("bed_by") is not None:
            parts.append(f"відбій ≤ {level['bed_by']}")
        if level.get("wake_by") is not None:
            parts.append(f"підйом ≤ {level['wake_by']}")
        lo, hi = level.get("min_sleep_h"), level.get("max_sleep_h")
        if lo is not None and hi is not None:
            parts.append(f"{lo:g}–{hi:g} год")
        elif lo is not None:
            parts.append(f"≥ {lo:g} год")
        elif hi is not None:
            parts.append(f"≤ {hi:g} год")
        return ", ".join(parts)
    if kind == "build" and level.get("min_amount") is not None:
        return f"≥ {float(level['min_amount']):g} {unit}".strip()
    if kind == "quit":
        return "без зриву"
    if kind == "boolean" and level.get("done_by") is not None:
        return f"≤ {level['done_by']}"
    return "виконати"


def streak_text(days: int) -> str:
    return f"{days} дн. без зриву поспіль"


def auto_level_text(days: int) -> str:
    return f"Рівень підвищиться сам після серії {days} дн. без зриву"


def _level_entry(kind: str, number: int, name: str | None, rung: dict, unit: str, current: bool) -> dict:
    tolerance, minimum = rung.get("tolerance"), rung.get("minimum")
    streak = rung.get("streak_days")
    requirement = level_text(kind, rung.get("level"), unit)
    if streak is not None:
        requirement = streak_text(streak)
    return {
        "number": number,
        "name": name,
        "streak_days": streak,
        "requirement": requirement,
        "tolerance": level_text(kind, tolerance, unit) if tolerance_defined(kind, tolerance) else None,
        "minimum": level_text(kind, minimum, unit) if minimum else None,
        "current": current,
    }


NO_NEXT_LEVEL = "Наступного рівня в паспорті немає"
UPGRADE_NEEDS_INTEGRATION = "Підвищити рівень можна лише інтегрованій звичці"
LEVEL_MOVE_REFUSED = "Рівень змінюється лише підвищенням чи пониженням"
NEW_LADDER_AT_ONE = "Нова драбина починається з рівня 1"
CURRENT_RUNG_KEPT = "Поточний рівень не можна прибрати з драбини: спершу знизьте рівень"
LEVEL_FIELDS = ("level", "tolerance", "minimum")


def apply_rung(spec: dict, number: int) -> dict:
    """The passport on rung ``number``: its level, tolerance and minimum copied in, absent ones removed."""
    rung = spec["levels"][number - 1]
    out = {**spec, "current_level": number}
    for key in LEVEL_FIELDS:
        if rung.get(key) is None:
            out.pop(key, None)
        else:
            out[key] = copy.deepcopy(rung[key])
    return out


def mirror_rung(spec: dict) -> dict:
    """The passport with its own level fields written back into the current rung."""
    number = current_level_number(spec)
    rung = {k: v for k, v in spec["levels"][number - 1].items() if k not in LEVEL_FIELDS}
    rung.update({key: copy.deepcopy(spec[key]) for key in LEVEL_FIELDS if spec.get(key) is not None})
    levels = list(spec["levels"])
    levels[number - 1] = rung
    return {**spec, "levels": levels}


def current_level_number(spec: dict | None) -> int:
    return int((spec or {}).get("current_level") or 1)


def build_ladder(
    kind: str, spec: dict | None, stage: str | None, unit: str = "", streak: int | None = None, failed: bool = False
) -> dict:
    """The level ladder of a passport, with what the current stage allows.

    A habit without ``levels`` has one rung made of its own level, tolerance and minimum.
    ``auto`` tells whether the next rung comes by itself after a streak (``next_streak`` days); ``streak``
    is the current streak when the ladder has such rungs.
    """
    spec = spec or {}
    levels = spec.get("levels")
    if not levels:
        rung = {key: spec.get(key) for key in ("level", "tolerance", "minimum")}
        return {
            "current": 1,
            "count": 1,
            "levels": [_level_entry(kind, 1, None, rung, unit, True)],
            "can_upgrade": False,
            "upgrade_blocker": NO_NEXT_LEVEL,
            "can_downgrade": False,
            "auto": None,
            "streak": None,
            "next_streak": None,
        }
    current = current_level_number(spec)
    blocker = None
    next_streak = None
    if current >= len(levels):
        blocker = NO_NEXT_LEVEL
    elif levels[current].get("streak_days") is not None:
        next_streak = int(levels[current]["streak_days"])
        blocker = auto_level_text(next_streak)
    elif stage != "integrated":
        blocker = UPGRADE_NEEDS_INTEGRATION
    if failed and blocker != NO_NEXT_LEVEL:
        blocker = FORMATION_FAILED
    return {
        "current": current,
        "count": len(levels),
        "levels": [
            _level_entry(kind, i, rung.get("name"), rung, unit, i == current) for i, rung in enumerate(levels, 1)
        ],
        "can_upgrade": blocker is None,
        "upgrade_blocker": blocker,
        "can_downgrade": current > 1,
        "auto": None if current >= len(levels) else next_streak is not None,
        "streak": streak if any(r.get("streak_days") is not None for r in levels) else None,
        "next_streak": next_streak,
    }


def _level_change(day: date, before: int, after: int, reason: str, author: str) -> dict:
    return {
        "date": day.isoformat(),
        "from": before,
        "to": after,
        "reason": reason,
        "author": author,
        "auto": author == "auto",
    }


def author_of(version: dict) -> str:
    return version.get("author", "user")


def _hours_text(hours: float) -> str:
    return f"{round(hours, 1):g}".replace(".", ",")


def tolerance_defined(kind: str, tolerance: dict | None) -> bool:
    """A tolerance band only makes sense with a threshold to compare against."""
    if not tolerance:
        return False
    if kind == "boolean":
        return tolerance.get("done_by") is not None
    if kind == "build":
        return tolerance.get("min_amount") is not None
    return level_defined(kind, tolerance)


# ---------------------------------------------------------------------------
# Observations: what the tracker recorded for one calendar day
# ---------------------------------------------------------------------------


@dataclass
class Night:
    log_id: int
    bedtime: datetime  # local
    wake: datetime  # local
    note: str = ""

    @property
    def hours(self) -> float:
        # Elapsed time, not wall-clock difference: a night across a DST switch
        # is an hour longer or shorter than the clock suggests.
        return (self.wake.astimezone(timezone.utc) - self.bedtime.astimezone(timezone.utc)).total_seconds() / 3600


@dataclass
class Observation:
    nights: list[Night] = field(default_factory=list)  # sleep: grouped by local wake date
    amount: float = 0.0  # build / boolean: sum of logs that day
    events: int = 0  # number of logs (or relapses for quit)
    notes: list[str] = field(default_factory=list)
    first_at: time | None = None  # local time of the day's earliest log (not sleep)
    first_late: bool = False  # first_at is after midnight: done in the small hours, for the day before
    evening: bool = False  # the day is an evening habit's: a deadline before 06:00 is after midnight
    day_start: int = 0  # the user's day start hour: a deadline before it is after midnight too


# An evening "done by" habit (a time from noon on) ends in the small hours: a log
# before this time belongs to the evening before, not to the new day.
EVENING_DAY_END = time(6, 0)


def done_minutes(moment: time, late: bool = False) -> int:
    """Minutes since the day's midnight; a moment after midnight of an evening habit counts past 24:00."""
    return moment.hour * 60 + moment.minute + (24 * 60 if late else 0)


def evening_habit(kind: str, spec: dict | None) -> bool:
    """A yes/no habit whose goal deadline (without one, the tolerance's or the minimum's) is from noon on."""
    if kind != "boolean" or not isinstance(spec, dict):
        return False
    for key in ("level", "tolerance", "minimum"):
        block = spec.get(key)
        if isinstance(block, dict) and block.get("done_by"):
            try:
                return parse_hhmm(block["done_by"]) >= time(12, 0)
            except (ValueError, TypeError, AttributeError):
                return False
    return False


def deadline_minutes(done_by: str, evening: bool, day_start: int = 0) -> int:
    """A "done by" time in minutes since the day's midnight.

    An evening habit's time up to 06:00 is after midnight, and so is any time before the day start.
    """
    moment = parse_hhmm(done_by)
    return done_minutes(moment, (evening and moment <= EVENING_DAY_END) or moment < time(day_start))


def scheduled_on(spec: dict | None, day: date) -> bool:
    """Whether the habit is expected on ``day``: ``weekdays`` (1 is Monday) or every day."""
    weekdays = (spec or {}).get("weekdays")
    return not weekdays or day.isoweekday() in weekdays


def off_schedule(spec: dict | None, day: date) -> bool:
    return bool(spec and spec.get(STRICT_WEEKDAYS) is True and not scheduled_on(spec, day))


def current_day(kind: str, versions: list[dict], today: date, now: time, day_start: int = 0) -> date:
    """The day a habit is on right now: before 06:00 an evening habit is still on the evening before.

    ``today`` is the user's day, which before the day start (``day_start`` o'clock) is still the day before.
    """
    calendar = today + timedelta(days=1) if now < time(day_start) else today
    before = calendar - timedelta(days=1)
    if (
        now < EVENING_DAY_END
        and evening_habit(kind, spec_for(versions, before))
        and evening_habit(kind, spec_for(versions, calendar))
    ):
        return before
    return today


def pending_on(kind: str, spec: dict | None, day: Day | None, on: date) -> bool:
    """A record is still awaited on ``on``: an active habit, expected that day, with nothing recorded yet.

    A quit habit is never awaited — abstinence needs no record.
    """
    if kind == "quit" or not spec or spec.get(PAUSED) or spec.get("stage") not in ACTIVE_STAGES:
        return False
    if not scheduled_on(spec, on):
        return False
    return day is None or day.status == "no_data"


# Units a timer can count in, as minutes per unit.
TIME_UNITS = {
    "хв": 1,
    "хв.": 1,
    "хвилин": 1,
    "хвилини": 1,
    "min": 1,
    "mins": 1,
    "minutes": 1,
    "год": 60,
    "год.": 60,
    "годин": 60,
    "години": 60,
    "h": 60,
    "hours": 60,
}


def minutes_per_unit(unit: str | None) -> int | None:
    """Minutes in one unit of a time tracker, or ``None`` when the unit is not time."""
    return TIME_UNITS.get((unit or "").strip().lower())


def timer_goal_minutes(kind: str, spec: dict | None, unit: str | None) -> float | None:
    """The day's goal of a timer in minutes: the level's amount of an accumulating habit counted in time."""
    per = minutes_per_unit(unit)
    amount = ((spec or {}).get("level") or {}).get("min_amount")
    if kind != "build" or per is None or amount is None or float(amount) <= 0:
        return None
    return float(amount) * per


# Minutes to answer a presence check before the timer stops.
CHECK_ANSWER_MINUTES = 5


def timer_run_end(
    started: datetime, now: datetime, left_minutes: float, day_end: datetime, check_at: datetime | None = None
) -> tuple[datetime, str | None]:
    """Where a running timer's run ends and why it stopped: ``"goal"``, ``"day"``, ``"check"`` or ``None``.

    It stops when the day's goal is reached or at the end of the day it started
    on; a run never spills into the next day. A presence check asked at
    ``check_at`` before either waits ``CHECK_ANSWER_MINUTES`` for an answer and
    holds the run meanwhile; unanswered by then or by the end of the day, the
    run ends when it was asked.
    """
    reach = started + timedelta(minutes=max(left_minutes, 0.0))
    stop, reason = (reach, "goal") if reach < day_end else (day_end, "day")
    if check_at is not None and check_at < stop and check_at <= now:
        if check_at + timedelta(minutes=CHECK_ANSWER_MINUTES) <= now or day_end <= now:
            return check_at, "check"
        return min(now, stop), None
    return (stop, reason) if stop <= now else (now, None)


def parse_note(note: str) -> dict:
    """Split a structured log note into reason / next-day state / free text."""
    fields = {"reason": "", "state": "", "note": []}
    for line in (note or "").splitlines():
        low = line.strip().lower()
        if low.startswith("причина:"):
            fields["reason"] = line.split(":", 1)[1].strip()
        elif low.startswith("стан:"):
            fields["state"] = line.split(":", 1)[1].strip()
        elif line.strip():
            fields["note"].append(line.strip())
    fields["note"] = "\n".join(fields["note"])
    return fields


def build_note(reason: str = "", state: str = "", note: str = "") -> str:
    lines = []
    if reason.strip():
        lines.append(f"Причина: {reason.strip()}")
    if state.strip():
        lines.append(f"Стан: {state.strip()}")
    if note.strip():
        lines.append(note.strip())
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Day classification
# ---------------------------------------------------------------------------


@dataclass
class Day:
    date: date
    status: str
    degraded: bool = False
    reason: str = ""
    detail: str = ""
    night: Night | None = None
    naps: int = 0
    amount: float = 0.0
    events: int = 0
    marked: bool = False
    warning: str = ""  # met only within the tolerance band: counts, but is flagged
    first_at: time | None = None  # not sleep: local time of the day's earliest log
    first_late: bool = False  # first_at falls after midnight, on the next calendar day

    @property
    def met(self) -> bool | None:
        """True/False = requirement met/broken; None = neutral (no data, excused, unrated)."""
        if self.status == "success":
            return True
        if self.status == "minimum":
            # in degraded mode the minimum *is* the requirement
            return True if self.degraded else None
        if self.status == "fail":
            return False
        return None

    def as_dict(self) -> dict:
        out = {
            "date": self.date.isoformat(),
            "status": self.status,
            "status_label": DAY_STATUS_LABELS[self.status],
            "degraded": self.degraded,
            "reason": self.reason,
            "detail": self.detail,
            "marked": self.marked,
            "amount": self.amount,
            "events": self.events,
            "warning": self.warning,
        }
        if self.first_at is not None:
            out["first_at"] = f"{self.first_at:%H:%M}"
            if self.first_late:
                out["first_next_day"] = True
        if self.night:
            out["sleep"] = {
                "log_id": self.night.log_id,
                "bedtime": self.night.bedtime.isoformat(timespec="minutes"),
                "wake": self.night.wake.isoformat(timespec="minutes"),
                "hours": round(self.night.hours, 2),
                "state": parse_note(self.night.note)["state"],
                "naps": self.naps,
            }
        return out


def _meets(kind: str, obs: Observation, level: dict | None, night: Night | None) -> bool:
    level = level or {}
    if kind == "sleep":
        ok = True
        if level.get("bed_by") is not None:
            ok &= evening_minutes(night.bedtime.time()) <= evening_minutes(parse_hhmm(level["bed_by"]))
        if level.get("wake_by") is not None:
            ok &= night.wake.time() <= parse_hhmm(level["wake_by"])
        if level.get("min_sleep_h") is not None:
            ok &= night.hours + 1e-9 >= float(level["min_sleep_h"])
        if level.get("max_sleep_h") is not None:
            ok &= night.hours - 1e-9 <= float(level["max_sleep_h"])
        return ok
    if kind == "build":
        threshold = level.get("min_amount")
        return obs.amount + 1e-9 >= float(threshold) if threshold is not None else obs.events > 0
    if kind == "boolean":
        if obs.events == 0:
            return False
        if level.get("done_by") is None or obs.first_at is None:
            return True
        # Minute precision: "by 18:00" includes a tap at 18:00:40; after midnight is later than any evening.
        return done_minutes(obs.first_at, obs.first_late) <= deadline_minutes(
            level["done_by"], obs.evening, obs.day_start
        )
    return True


def _actual_text(kind: str, obs: Observation, night: Night | None, unit: str = "") -> str:
    if kind == "sleep" and night is not None:
        return f"підйом {night.wake:%H:%M}, {_hours_text(night.hours)} год"
    if kind == "boolean" and obs.first_at is not None:
        return f"{obs.first_at:%H:%M}" + (" (+1 дн.)" if obs.first_late else "")
    if kind == "build":
        return f"{obs.amount:g} {unit}".strip()
    return ""


def tolerance_warning(kind: str, obs: Observation, night: Night | None, spec: dict) -> str:
    actual = _actual_text(kind, obs, night)
    if kind == "sleep" and night is not None and any((spec.get(k) or {}).get("bed_by") for k in ("level", "tolerance")):
        actual = f"відбій {night.bedtime:%H:%M}, {actual}"
    target = level_text(kind, spec.get("level"))
    allowed = level_text(kind, spec.get("tolerance"))
    head = f"{actual} · " if actual else ""
    return f"{head}ціль {target} · допуск {allowed}"


def classify(
    kind: str,
    day: date,
    obs: Observation | None,
    spec: dict | None,
    mark: dict | None,
    degraded: bool,
    today: date,
    tracked: bool = True,
    unit: str = "",
) -> Day:
    obs = obs or Observation()
    result = Day(day, "no_data", degraded=degraded, amount=obs.amount, events=obs.events)
    if kind != "sleep":
        result.first_at, result.first_late = obs.first_at, obs.first_late

    if kind == "sleep":
        real = [n for n in obs.nights if n.hours >= MIN_NIGHT_HOURS]
        if real:
            # A mistyped 20-hour entry must not hide the real night next to it.
            plausible = [n for n in real if n.hours <= MAX_VALID_SLEEP_HOURS]
            result.night = max(plausible or real, key=lambda n: n.hours)
            result.naps = len(obs.nights) - 1
            result.reason = parse_note(result.night.note)["reason"]
        elif obs.nights:
            result.naps = len(obs.nights)
            result.detail = f"лише записи коротші за {MIN_NIGHT_HOURS:g} год"
    elif obs.notes:
        result.reason = parse_note(obs.notes[-1])["reason"]

    if off_schedule(spec, day):
        result.status = OFF_SCHEDULE
        if mark:
            result.reason, result.marked = mark.get("reason", ""), True
        return result

    if mark:
        result.status, result.reason = mark["status"], mark.get("reason", "")
        result.detail, result.marked = "позначено вручну", True
        return result

    if spec is not None and spec.get(PAUSED):
        # A paused habit is not judged: the day is out of every share, episode and window.
        result.detail = PAUSE_DETAIL
        return result

    has_data = result.night is not None if kind == "sleep" else obs.events > 0
    if spec is None:
        # recorded before the passport existed: a fact without a criterion
        if has_data:
            result.status = "unrated"
        return result

    if kind == "sleep":
        if result.night is None:
            return result
        if result.night.hours > MAX_VALID_SLEEP_HOURS:
            result.status = "invalid"
            result.detail = f"запис на {result.night.hours:.1f} год — можливо, помилка"
            return result
        night = result.night
    else:
        night = None
        if kind == "quit":
            if obs.events:
                result.status = "fail"
            elif day < today and tracked:
                # Abstinence is the default state of a quit habit: a past day
                # without a relapse is a success, today is still open.
                result.status = "success"
            return result
        if obs.events == 0:
            return result  # nothing recorded ≠ not done

    level = spec.get("level")
    if not level_defined(kind, level):
        result.status = "unrated"
        return result
    tolerance = spec.get("tolerance")
    if _meets(kind, obs, level, night):
        result.status = "success"
    elif tolerance_defined(kind, tolerance) and _meets(kind, obs, tolerance, night):
        result.status = "success"
        result.warning = tolerance_warning(kind, obs, night, spec)
    elif spec.get("minimum") and level_defined(kind, spec.get("minimum")) and _meets(kind, obs, spec["minimum"], night):
        result.status = "minimum"
    elif kind == "build" and day >= today and minutes_per_unit(unit) is not None:
        result.status = "open"  # a timer adds up until the day ends: below the goal is not a failure yet
    else:
        result.status = "fail"
    return result


def mode_on(modes: list[dict], day: date) -> dict | None:
    for mode in modes:
        end = mode["end_date"] or date.max
        if mode["start_date"] <= day <= end:
            return mode
    return None


def build_days(
    kind: str,
    versions: list[dict],
    observations: dict[date, Observation],
    marks: dict[date, dict],
    modes: list[dict],
    until: date,
    today: date | None = None,
    tracked: bool = True,
    unit: str = "",
) -> list[Day]:
    """Day states up to ``until``; ``today`` (default ``until``) is the still-open day.

    ``tracked`` is False when no tracker feeds the habit: then nothing can be
    inferred, not even the abstinence of a quit habit. ``unit`` is the
    tracker's: a habit counted in time is judged below its goal only once the day is over.
    """
    today = today or until
    starts = [
        date.fromisoformat(v["spec"]["start_date"]) if v["spec"].get("start_date") else v["effective_from"]
        for v in versions
    ]
    starts += [d for d in observations if d <= until] + [d for d in marks if d <= until]
    if not starts:
        return []
    days, current = [], min(starts)
    # A habit created paused starts on its first active day: the pause before it is no part of its history.
    while (
        current <= until
        and current not in observations
        and current not in marks
        and (spec_for(versions, current) or {}).get(PAUSED)
    ):
        current += timedelta(days=1)
    while current <= until:
        days.append(
            classify(
                kind,
                current,
                observations.get(current),
                spec_for(versions, current),
                marks.get(current),
                mode_on(modes, current) is not None,
                today,
                tracked,
                unit,
            )
        )
        current += timedelta(days=1)
    return days


# ---------------------------------------------------------------------------
# Deviations and recovery
# ---------------------------------------------------------------------------


@dataclass
class Episode:
    start: date
    fail_days: int = 1
    last_fail: date | None = None
    first_ok: date | None = None
    confirmed: date | None = None
    reasons: list[str] = field(default_factory=list)
    _streak: int = 0
    _days_off: int = 0
    _days_off_at_first_ok: int = 0

    @property
    def kind(self) -> str:
        return "single" if self.fail_days == 1 else "period"

    @property
    def days_to_first_ok(self) -> int | None:
        return (self.first_ok - self.start).days - self._days_off_at_first_ok if self.first_ok else None

    @property
    def days_to_confirmed(self) -> int | None:
        return self.elapsed(self.confirmed) if self.confirmed else None

    def elapsed(self, ref: date) -> int:
        """How long the deviation lasted: until recovery was confirmed, or so far."""
        return ((self.confirmed or ref) - self.start).days - self._days_off

    def as_dict(self, ref: date) -> dict:
        return {
            "start": self.start.isoformat(),
            "kind": self.kind,
            "fail_days": self.fail_days,
            "first_ok": self.first_ok.isoformat() if self.first_ok else None,
            "confirmed": self.confirmed.isoformat() if self.confirmed else None,
            "days_to_first_ok": self.days_to_first_ok,
            "days_to_confirmed": self.days_to_confirmed,
            "ongoing_days": None if self.confirmed else self.elapsed(ref),
            "reasons": self.reasons,
        }


def find_episodes(days: list[Day], versions: list[dict]) -> list[Episode]:
    """A deviation starts on a broken day and ends after ``confirm_days`` met days in a row.

    Neutral days (no data, exceptions, unrated) neither break nor confirm recovery.
    """
    episodes: list[Episode] = []
    for _day, episodes in iter_episodes(days, versions):
        pass
    return episodes


def iter_episodes(days: list[Day], versions: list[dict]):
    """Yield each day with the deviations found up to it (the last may still be open).

    The list is updated in place on the next day, so read it before moving on.
    """
    episodes: list[Episode] = []
    current: Episode | None = None
    for day in days:
        met = day.met
        if met is False:
            if current is None:
                current = Episode(day.date, last_fail=day.date)
                episodes.append(current)
            else:
                current.fail_days += 1
                current.last_fail = day.date
                current._streak = 0
            if day.reason:
                current.reasons.append(day.reason)
        elif met is True and current is not None:
            if current.first_ok is None:
                current.first_ok = day.date
                current._days_off_at_first_ok = current._days_off
            current._streak += 1
            rules = section(spec_for(versions, day.date), "rules", DEFAULT_RULES)
            if current._streak >= int(rules["confirm_days"]):
                current.confirmed = day.date
                current = None
        elif current is not None and day.status == OFF_SCHEDULE:
            current._days_off += 1
        yield day, episodes


def _evaluation_window(days: list[Day], window: int, until: date) -> tuple[date, list[Day]]:
    """Look back by days, skipping dates explicitly out of the evaluation schedule."""
    since = until - timedelta(days=window - 1)
    end = bisect.bisect_right(days, until, key=lambda day: day.date)
    start = end
    while start and days[start - 1].date >= since:
        start -= 1
        if days[start].status == OFF_SCHEDULE:
            since -= timedelta(days=1)
    return since, days[start:end]


def rate(days: list[Day], window: int, until: date) -> dict:
    since, selected = _evaluation_window(days, window, until)
    counts = {status: 0 for status in DAY_STATUSES}
    for day in selected:
        counts[day.status] += 1
    judged = counts["success"] + counts["minimum"] + counts["fail"]
    return {
        "window_days": window,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "observed_days": judged,
        "counts": counts,
        "warnings": sum(1 for day in selected if day.status == "success" and day.warning),
        "success_rate": counts["success"] / judged if judged else None,
        "acceptable_rate": (counts["success"] + counts["minimum"]) / judged if judged else None,
    }


def _median(values: list[int]) -> float | None:
    return statistics.median(values) if values else None


def _mean(values: list[int]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


def recovery_summary(episodes: list[Episode], days: list[Day], ref: date, ok_days: int) -> dict:
    first = [e.days_to_first_ok for e in episodes if e.first_ok]
    confirmed = [e.days_to_confirmed for e in episodes if e.confirmed]
    ongoing = next((e for e in episodes if e.confirmed is None), None)
    # An episode can be judged once it either recovered or has run past the allowed term.
    judged = [e for e in episodes if e.first_ok or e.elapsed(ref) > ok_days]
    in_term = [e for e in judged if e.first_ok and e.days_to_first_ok <= ok_days]
    observed = [d for d in days if d.status in ("success", "minimum", "fail")]
    span = (
        (observed[-1].date - observed[0].date).days
        + 1
        - sum(d.status == OFF_SCHEDULE for d in days if observed[0].date <= d.date <= observed[-1].date)
        if observed
        else 0
    )
    last = next((e for e in reversed(episodes) if e.first_ok), None)
    return {
        "episodes": len(episodes),
        "single": sum(e.fail_days == 1 for e in episodes),
        "periods": sum(e.fail_days > 1 for e in episodes),
        "tested": bool(judged),
        "current_deviation": ongoing.as_dict(ref) if ongoing else None,
        "last_recovery": last.as_dict(ref) if last else None,
        "first_ok_mean": _mean(first),
        "first_ok_median": _median(first),
        "confirmed_mean": _mean(confirmed),
        "confirmed_median": _median(confirmed),
        "longest_deviation_days": max((e.elapsed(ref) for e in episodes), default=None),
        "longest_fail_days": max((e.fail_days for e in episodes), default=None),
        "per_30_days": round(len(episodes) * 30 / span, 2) if span else None,
        "in_term_share": len(in_term) / len(judged) if judged else None,
        "in_term": len(in_term),
        "judged": len(judged),
        "ok_days": ok_days,
    }


def monthly(episodes: list[Episode], days: list[Day]) -> list[dict]:
    """Per-month deviation count, recovery medians and success rate."""
    months: dict[str, dict] = {}
    for day in days:
        bucket = months.setdefault(day.date.strftime("%Y-%m"), {"episodes": [], "success": 0, "judged": 0})
        if day.status in ("success", "minimum", "fail"):
            bucket["judged"] += 1
            bucket["success"] += day.status == "success"
    for episode in episodes:
        months.setdefault(episode.start.strftime("%Y-%m"), {"episodes": [], "success": 0, "judged": 0})[
            "episodes"
        ].append(episode)
    out = []
    for month, bucket in sorted(months.items()):
        eps = bucket["episodes"]
        out.append(
            {
                "month": month,
                "episodes": len(eps),
                "fail_days": sum(e.fail_days for e in eps),
                "first_ok_median": _median([e.days_to_first_ok for e in eps if e.first_ok]),
                "confirmed_median": _median([e.days_to_confirmed for e in eps if e.confirmed]),
                "success_rate": bucket["success"] / bucket["judged"] if bucket["judged"] else None,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Stage readiness (recommendations only)
# ---------------------------------------------------------------------------


def _criterion(key: str, label: str, status: str, required=None, actual=None, note: str = "") -> dict:
    return {"key": key, "label": label, "status": status, "required": required, "actual": actual, "note": note}


def integration_check(spec: dict, days: list[Day], episodes: list[Episode], today: date) -> dict:
    """Evaluate the passport's integration criteria over its window.

    A window without a single deviation leaves the recovery criterion
    *untested* — never silently passed.
    """
    cfg = section(spec, "integration", DEFAULT_INTEGRATION)
    window = int(cfg["window_days"])
    stats = rate(days, window, today)
    since = date.fromisoformat(stats["since"])
    criteria = []

    observed_ok = stats["observed_days"] >= int(cfg["min_observed_days"])
    criteria.append(
        _criterion(
            "observed_days",
            "Достатньо спостережень",
            "met" if observed_ok else "not_met",
            int(cfg["min_observed_days"]),
            stats["observed_days"],
        )
    )

    rate_value = stats["success_rate"]
    rate_status = (
        "insufficient" if rate_value is None else ("met" if rate_value >= float(cfg["min_success_rate"]) else "not_met")
    )
    criteria.append(
        _criterion(
            "success_rate", f"Успішних днів за {window} дн.", rate_status, float(cfg["min_success_rate"]), rate_value
        )
    )

    window_episodes = [
        e for e in episodes if e.start >= since or e.confirmed is None or (e.confirmed and e.confirmed >= since)
    ]
    longest = max((e.elapsed(today) for e in window_episodes), default=0)
    criteria.append(
        _criterion(
            "long_deviation",
            "Немає тривалих відхилень",
            "met" if longest <= int(cfg["max_deviation_days"]) else "not_met",
            int(cfg["max_deviation_days"]),
            longest,
        )
    )

    allowed = int(cfg["max_recovery_days"])
    judged = [e for e in window_episodes if e.first_ok or e.elapsed(today) > allowed]
    if not judged:
        criteria.append(
            _criterion(
                "recovery",
                f"Повернення протягом {allowed} дн. після збою",
                "untested",
                allowed,
                None,
                "За період не було збоїв — здатність відновлюватися не перевірена.",
            )
        )
    else:
        worst = max(e.days_to_first_ok if e.first_ok else e.elapsed(today) for e in judged)
        criteria.append(
            _criterion(
                "recovery",
                f"Повернення протягом {allowed} дн. після збою",
                "met" if worst <= allowed else "not_met",
                allowed,
                worst,
            )
        )

    criteria.append(_criterion("health", "Немає шкоди здоров'ю й іншим звичкам", "manual", note="Оцінюєте ви."))
    automatic = [c for c in criteria if c["status"] != "manual"]
    return {
        "window_days": window,
        "since": since.isoformat(),
        "criteria": criteria,
        "ready": all(c["status"] == "met" for c in automatic),
        "confirmed_thresholds": bool(cfg.get("confirmed", False)),
    }


def recommendation(spec: dict, days: list[Day], episodes: list[Episode], today: date) -> dict | None:
    """Suggest a stage transition; the passport is never changed here."""
    stage = spec.get("stage")
    if stage == "formation":
        cfg = section(spec, "stabilization", DEFAULT_STABILIZATION)
        stats = rate(days, int(cfg["window_days"]), today)
        if (
            stats["observed_days"] >= int(cfg["min_observed_days"])
            and stats["success_rate"] is not None
            and stats["success_rate"] >= float(cfg["min_success_rate"])
        ):
            return {
                "to": "stabilization",
                "reason": (
                    f"За {cfg['window_days']} дн. успішних днів {stats['success_rate']:.0%} "
                    f"(поріг {float(cfg['min_success_rate']):.0%})."
                ),
            }
        return None
    if stage == "stabilization":
        check = integration_check(spec, days, episodes, today)
        if check["ready"]:
            return {"to": "integrated", "reason": "Усі автоматичні критерії інтеграції виконано."}
        cfg = section(spec, "stabilization", DEFAULT_STABILIZATION)
        stats = rate(days, int(cfg["window_days"]), today)
        # Never above the promotion threshold, or a passport with a low one would flip every day.
        drop = min(float(cfg["drop_rate"]), float(cfg["min_success_rate"]))
        if (
            stats["observed_days"] >= int(cfg["min_observed_days"])
            and stats["success_rate"] is not None
            and stats["success_rate"] < drop
        ):
            return {
                "to": "formation",
                "reason": (
                    f"За {cfg['window_days']} дн. успішних днів лише {stats['success_rate']:.0%} "
                    f"(поріг падіння {drop:.0%})."
                ),
            }
        return None
    if stage == "integrated":
        cfg = section(spec, "maintenance", DEFAULT_MAINTENANCE)
        stats = rate(days, int(cfg["window_days"]), today)
        ongoing = next((e for e in episodes if e.confirmed is None), None)
        if ongoing and ongoing.elapsed(today) > int(cfg["max_deviation_days"]):
            return {"to": "stabilization", "reason": f"Відхилення триває {ongoing.elapsed(today)} дн."}
        if (
            stats["observed_days"] >= int(cfg["min_observed_days"])
            and stats["success_rate"] is not None
            and stats["success_rate"] < float(cfg["min_success_rate"])
        ):
            return {
                "to": "stabilization",
                "reason": (f"За {cfg['window_days']} дн. успішних днів лише {stats['success_rate']:.0%}."),
            }
    return None


FORMATION_FAILED = "Формування провалено — потрібне рішення"


def stage_progress(
    spec: dict, days: list[Day], episodes: list[Episode], today: date, failed: bool = False
) -> dict | None:
    """How close a habit is to its next stage and what still holds it back (None for other stages).

    Formation is measured against the stabilization criteria, stabilization
    against the integration ones: ``readiness`` is the share of the required
    observed days times the share of the required success rate.  It reaches 1
    only when the move is recommended, so a criterion still unmet keeps it just
    below; ``blockers`` names those criteria.
    """
    stage = spec.get("stage")
    if stage == "formation":
        cfg, target = section(spec, "stabilization", DEFAULT_STABILIZATION), "stabilization"
    elif stage == "stabilization":
        cfg, target = section(spec, "integration", DEFAULT_INTEGRATION), "integrated"
    else:
        return None
    stats = rate(days, int(cfg["window_days"]), today)
    need_days = int(cfg["min_observed_days"])
    need_rate = float(cfg["min_success_rate"])
    observed = min(stats["observed_days"] / need_days, 1.0) if need_days > 0 else 1.0
    success = min((stats["success_rate"] or 0.0) / need_rate, 1.0) if need_rate > 0 else 1.0
    advice = recommendation(spec, days, episodes, today)
    ready = bool(advice and advice["to"] == target) and not failed
    blockers = [FORMATION_FAILED] if failed else []
    if not ready and stage == "formation":
        if observed < 1:
            blockers.append(f"Днів із оцінкою за {cfg['window_days']} дн.: {stats['observed_days']} з {need_days}")
        if success < 1:
            blockers.append(f"Успішних днів {(stats['success_rate'] or 0):.0%} при порозі {need_rate:.0%}")
    elif not ready:
        for criterion in integration_check(spec, days, episodes, today)["criteria"]:
            if criterion["status"] == "untested":
                blockers.append(f"{criterion['label']}: ще не було збою, щоб це перевірити")
            elif criterion["status"] not in ("met", "manual"):
                blockers.append(criterion["label"])
    return {
        "target": target,
        "target_label": STAGE_LABELS[target],
        "readiness": 1.0 if ready else min(observed * success, 0.99),
        "window_days": int(cfg["window_days"]),
        "observed_days": stats["observed_days"],
        "need_days": need_days,
        "success_rate": stats["success_rate"],
        "need_rate": need_rate,
        "blockers": blockers,
    }


def stage_readiness(
    spec: dict, days: list[Day], episodes: list[Episode], today: date, failed: bool = False
) -> float | None:
    """``readiness`` of :func:`stage_progress`, from 0 to 1."""
    progress = stage_progress(spec, days, episodes, today, failed)
    return None if progress is None else progress["readiness"]


# ---------------------------------------------------------------------------
# State maps: the stage and level machines as graphs, with each arrow's condition
# ---------------------------------------------------------------------------

FAILED_STATE = "failed"
STATE_MAP_NOTE = "вручну: будь-який етап (з підтвердженням)"
PAUSED_MAP_NOTE = "пауза: критерії стоять; відновлення після повного дня паузи — нова спроба"
PAUSED_FAILED_NOTE = "пауза: критерії стоять; провал лишається й після відновлення"
# A condition names a successful and a failed day by icon, so a tooltip stays short.
SUCCESS_ICON = "✅"
FAIL_ICON = "❌"
RETURN = f"{FAIL_ICON} → {SUCCESS_ICON}"  # back to success after a failure


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0%}"


def _event(label: str, condition: str, auto: bool, forward: bool, open_: bool, now=None, progress=None) -> dict:
    out = {
        "label": label,
        "condition": condition,
        "auto": auto,
        "tone": "forward" if forward else "back",
        "open": open_,
    }
    if now:
        out["now"] = now
    if progress:
        out["progress"] = progress
    return out


def _arcs(events: list[tuple]) -> list[dict]:
    """``[(from, to, event)]`` as arcs: one per ordered pair, the events of a pair on it in order."""
    arcs: dict[tuple, dict] = {}
    for src, dst, event in events:
        arcs.setdefault((src, dst), {"from": src, "to": dst, "events": []})["events"].append(event)
    return list(arcs.values())


def stage_map(
    spec: dict,
    days: list[Day],
    episodes: list[Episode],
    today: date,
    ladder: dict,
    attempt: dict,
    paused: bool = False,
    earned: int = 0,
) -> dict:
    """The stage machine: its states, where the habit is and every move with its condition.

    The thresholds come from the passport the way the criteria read them, and the
    values of the moves out of the current state are measured on the attempt's
    ``days`` and ``episodes``.  A failed formation is its own state: nothing leaves
    it by itself.  A paused habit keeps its state, and no criterion moves it.
    ``earned`` is the level the habit counts at: a step down to it lands in integration.
    """
    stage = spec.get("stage") or "planned"
    failed = bool(attempt.get("failed_on"))
    current = FAILED_STATE if failed else stage
    level = int(ladder.get("current") or 1)

    def live(src: str) -> bool:  # a move the criteria make by themselves can happen now
        return current == src and not paused and not off_schedule(spec, today)

    stab = section(spec, "stabilization", DEFAULT_STABILIZATION)
    window, need, need_rate = int(stab["window_days"]), int(stab["min_observed_days"]), float(stab["min_success_rate"])
    progress = (
        stage_progress(spec, days, episodes, today, failed) if current in ("formation", "stabilization") else None
    )
    ready = f"{progress['readiness']:.0%}" if progress else None
    events: list[tuple] = []

    start = spec.get("start_date")
    start_day = date.fromisoformat(str(start)) if start else None
    left = (start_day - today).days if start_day else None
    events.append(
        (
            "planned",
            "formation",
            _event(
                "старт",
                f"дата ≥ {start_day:%d.%m.%Y}" if start_day else "без дати початку — вручну",
                start_day is not None,
                True,
                live("planned") and start_day is not None,
                now=(f"ще {left} дн." if left and left > 0 else None) if current == "planned" else None,
            ),
        )
    )

    stats = rate(days, window, today)
    measured = f"оцінено {stats['observed_days']} дн., {SUCCESS_ICON} {_pct(stats['success_rate'])}"
    events.append(
        (
            "formation",
            "stabilization",
            _event(
                "закріплення",
                f"за {window} дн.: оцінено ≥ {need} дн., {SUCCESS_ICON} ≥ {need_rate:.0%}",
                True,
                True,
                live("formation"),
                now=measured if current == "formation" else None,
                progress=ready if current == "formation" else None,
            ),
        )
    )

    limit = int(attempt.get("days") or formation_days(spec))
    day, deadline = attempt.get("day"), attempt.get("deadline")
    running = current == "formation" and day is not None
    events.append(
        (
            "formation",
            FAILED_STATE,
            _event(
                "термін",
                f"{limit} дн. формування без закріплення",
                True,
                False,
                live("formation"),
                now=(
                    f"день {day}/{limit}, до {date.fromisoformat(deadline):%d.%m}"
                    if deadline
                    else f"день {day}/{limit}"
                )
                if running
                else None,
                progress=f"{day}/{limit}" if running else None,
            ),
        )
    )
    if level <= 1:
        events.append(
            (
                FAILED_STATE,
                "formation",
                _event("нова спроба", "ваше рішення · рівень 1", False, True, current == FAILED_STATE),
            )
        )
    else:
        events.append(
            (
                FAILED_STATE,
                "stabilization",
                _event(
                    "рівень ↓", f"ваше рішення → Стабілізація рівня {level - 1}", False, False, current == FAILED_STATE
                ),
            )
        )

    integ = section(spec, "integration", DEFAULT_INTEGRATION)
    now = None
    if current == "stabilization":
        check = {c["key"]: c for c in integration_check(spec, days, episodes, today)["criteria"]}
        recovery = check["recovery"]
        now = (
            f"оцінено {check['observed_days']['actual']} дн., {SUCCESS_ICON} {_pct(check['success_rate']['actual'])}, "
            f"відхилення {check['long_deviation']['actual']} дн., "
            + (f"{FAIL_ICON} ще не було" if recovery["status"] == "untested" else f"{RETURN} {recovery['actual']} дн.")
        )
    events.append(
        (
            "stabilization",
            "integrated",
            _event(
                "інтеграція",
                f"за {int(integ['window_days'])} дн.: оцінено ≥ {int(integ['min_observed_days'])} дн., "
                f"{SUCCESS_ICON} ≥ {float(integ['min_success_rate']):.0%}, "
                f"відхилення ≤ {int(integ['max_deviation_days'])} дн., {RETURN} ≤ {int(integ['max_recovery_days'])} дн.",
                True,
                True,
                live("stabilization"),
                now=now,
                progress=ready if current == "stabilization" else None,
            ),
        )
    )
    # Never above the promotion threshold, as in the recommendation.
    drop = min(float(stab["drop_rate"]), need_rate)
    events.append(
        (
            "stabilization",
            "formation",
            _event(
                "спад",
                f"за {window} дн.: оцінено ≥ {need} дн., {SUCCESS_ICON} < {drop:.0%}",
                True,
                False,
                live("stabilization"),
                now=measured if current == "stabilization" else None,
            ),
        )
    )

    keep = section(spec, "maintenance", DEFAULT_MAINTENANCE)
    now = None
    if current == "integrated":
        kept = rate(days, int(keep["window_days"]), today)
        ongoing = next((e for e in episodes if e.confirmed is None), None)
        now = (
            f"відхилення {ongoing.elapsed(today) if ongoing else 0} дн., "
            f"оцінено {kept['observed_days']} дн., {SUCCESS_ICON} {_pct(kept['success_rate'])}"
        )
    events.append(
        (
            "integrated",
            "stabilization",
            _event(
                "зрив",
                f"відхилення > {int(keep['max_deviation_days'])} дн. або за {int(keep['window_days'])} дн. "
                f"{SUCCESS_ICON} < {float(keep['min_success_rate']):.0%} (оцінено ≥ {int(keep['min_observed_days'])} дн.)",
                True,
                False,
                live("integrated"),
                now=now,
            ),
        )
    )

    # The next rung starts formation again: by the streak from any active stage, by your decision from integration.
    if ladder.get("auto") is True:
        goal, streak = int(ladder["next_streak"]), int(ladder.get("streak") or 0)
        for src in ("stabilization", "integrated", "formation"):
            events.append(
                (
                    src,
                    "formation",
                    _event(
                        "рівень ↑",
                        f"серія {goal} дн. без зриву → рівень {level + 1}",
                        True,
                        True,
                        live(src),
                        now=f"серія {streak} дн." if current == src else None,
                        progress=f"{streak}/{goal}" if current == src else None,
                    ),
                )
            )
    elif ladder.get("auto") is False:
        events.append(
            (
                "integrated",
                "formation",
                _event(
                    "рівень ↑",
                    f"ваше рішення → рівень {level + 1}",
                    False,
                    True,
                    current == "integrated" and bool(ladder.get("can_upgrade")),
                ),
            )
        )

    # A step down by your decision lands in integration once the level below was earned; otherwise the stage stays.
    if level > 1:
        for src in ("formation", "stabilization"):
            events.append(
                (
                    src,
                    "integrated",
                    _event(
                        "рівень ↓",
                        f"ваше рішення · рівень {level - 1} уже здобуто",
                        False,
                        False,
                        current == src and earned >= level - 1,
                    ),
                )
            )

    detail = None
    if paused:
        detail = PAUSE_DETAIL
    elif running:
        detail = f"день {day}/{limit}"
    elif current == FAILED_STATE:
        detail = f"з {date.fromisoformat(attempt['failed_on']):%d.%m}"
    elif current == "planned" and start_day:
        detail = f"з {start_day:%d.%m}"
    return {
        "current": current,
        "detail": detail,
        "paused": paused,
        "states": [{"id": key, "label": STAGE_LABELS[key]} for key in STAGES]
        + [{"id": FAILED_STATE, "label": "Провал"}],
        "transitions": _arcs(events),
        "note": f"{STATE_MAP_NOTE}; {PAUSED_FAILED_NOTE if failed else PAUSED_MAP_NOTE}" if paused else STATE_MAP_NOTE,
    }


def level_map(
    ladder: dict, stage: str | None, failed: bool, paused: bool = False, earned: int = 0, day_off: bool = False
) -> dict:
    """The level machine: the rungs of the ladder and the moves between them.

    A rung with ``streak_days`` is reached by itself after that streak, any
    other by your decision once the habit is integrated; both start formation.
    A step down is your decision: after a failed attempt it lands in
    stabilization, otherwise the stage stays, or becomes integration when the
    lower level was ``earned`` (the level the habit counts at).  Every move
    between levels begins a new attempt.
    """
    current = int(ladder.get("current") or 1)
    levels = ladder.get("levels") or []
    events: list[tuple] = []
    for number in range(1, len(levels)):
        here = current == number
        reach = levels[number].get("streak_days")  # the rung above this one
        if reach is not None:
            streak = int(ladder.get("streak") or 0)
            event = _event(
                f"серія {int(reach)} дн.",
                f"{int(reach)} дн. без зриву поспіль → формування",
                True,
                True,
                here and not (failed or paused or day_off) and stage != "planned",
                now=f"серія {streak} дн." if here else None,
                progress=f"{streak}/{int(reach)}" if here else None,
            )
        else:
            event = _event(
                "підвищення",
                "етап Інтегрована · ваше рішення → формування",
                False,
                True,
                here and bool(ladder.get("can_upgrade")),
                now=f"етап: {'провал спроби' if failed else STAGE_LABELS.get(stage or '', '')}" if here else None,
            )
        events.append((number, number + 1, event))
    for number in range(len(levels), 1, -1):
        here = current == number
        now = None
        if here:
            if failed:
                now = f"→ Стабілізація рівня {number - 1}"
            elif earned >= number - 1:
                now = f"→ Інтегрована (рівень {number - 1} здобуто)"
            else:
                now = "етап той самий"
        events.append(
            (number, number - 1, _event("пониження", "ваше рішення · нова спроба", False, False, here, now=now))
        )
    return {
        "current": current,
        "states": [{"id": entry["number"], "label": f"Рівень {entry['number']}"} for entry in levels],
        "transitions": _arcs(events),
        "note": None if len(levels) > 1 else "інших рівнів у паспорті немає",
    }


# Stages move by themselves; a version with this key set to true puts the habit
# on its stage by hand.  Versions from before that lack the key, and there a
# change of the stored stage was the hand-made move.
STAGE_SET = "stage_set"
# ``paused`` is inherited by later versions; only the tracker's stop/start switch writes it.
PAUSED = "paused"
PAUSE_DETAIL = "пауза"
# Every version carries ``level_set``: ``{"from": F, "to": T}`` when the level button wrote it
# (the move applies only if the habit has level F that day), false for any other version,
# whose stored ``current_level`` is then ignored in favour of the derived one.
LEVEL_SET = "level_set"


def _sets_stage(version: dict, previous: dict | None) -> bool:
    spec = version["spec"]
    if STAGE_SET in spec:
        return bool(spec[STAGE_SET])
    return previous is None or previous["spec"].get("stage") != spec.get("stage")


def _stage_move(spec: dict, days: list[Day], episodes: list[Episode], day: date) -> dict | None:
    """Where the criteria move the habit on ``day``: ``{"to", "reason"}``, or None to stay."""
    if spec.get("stage") == "planned":
        start = spec.get("start_date")
        if start and day >= date.fromisoformat(str(start)):
            return {"to": "formation", "reason": "Настав день початку."}
        return None
    return recommendation(spec, days, episodes, day)


def formation_days(spec: dict) -> int:
    """How many days formation may last: ``stabilization.formation_days``, by default the stabilization window."""
    cfg = section(spec, "stabilization", DEFAULT_STABILIZATION)
    return int(cfg.get("formation_days") or cfg["window_days"])


@dataclass
class AttemptDay:
    """The attempt a habit was on during one day, as the stage walk saw it at the end of that day."""

    start: date | None  # the version that began the attempt; None while it is the habit's first
    formation_since: date | None  # the day the habit entered formation (None outside formation)
    failed_on: date | None  # the day formation ran out of time, once it did
    level: int
    formation_days: int
    formation_day: int
    deadline: date | None
    streak: int = 0  # successful days in a row that count towards the next level


def _formation_deadline(spec: dict, today: date, dates: list[date], limit: int) -> date:
    if len(dates) >= limit:
        return dates[limit - 1]
    left = limit - len(dates)
    if spec.get(STRICT_WEEKDAYS) is not True or not spec.get("weekdays"):
        return today + timedelta(days=left)
    while left:
        today += timedelta(days=1)
        left -= not off_schedule(spec, today)
    return today


def clip_attempt(days: list[Day], versions: list[dict], start: date | None) -> tuple[list[Day], list[Episode]]:
    """Only what the attempt saw: its days and the deviations found on them alone."""
    if start is not None:
        days = [d for d in days if d.date >= start]
    return days, find_episodes(days, versions)


def staged_versions(
    versions: list[dict],
    days: list[Day],
    today: date,
    attempts: dict[date, AttemptDay] | None = None,
    level_log: list[dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The passport versions with the stage the habit really had, and its stage changes.

    Each day the criteria of the stage in force are checked on the days up to
    it; a move takes effect that same day, one step a day.  A version that sets
    the stage by hand puts the habit there, and the criteria go on from it.
    Every criterion only sees the days (and deviations) of the current attempt,
    which a version setting the stage by hand or changing the level begins.  A
    habit still in formation at the end of its formation window has failed the
    attempt: nothing moves it on its own until a new attempt begins.  Pass a
    dict as ``attempts`` to get the attempt of each day, and a list as ``level_log`` to get every
    level change (by hand, or by the streak with ``auto`` set) (``level_changes`` of the habit output).
    A rung with ``streak_days`` is reached by itself once that many successful days in a row
    (counted from the last level moved by hand) have passed without a failed attempt.
    ``days`` must run without gaps up to ``today``, as :func:`build_days` makes
    them, or be empty while the habit waits for a future start date.
    """
    if not versions:
        return [], []
    by_hand: dict[date, dict] = {}  # the last version that sets the stage that day
    by_hand_ids: set[int] = set()
    previous = None
    for version in versions:
        if _sets_stage(version, previous):
            by_hand[version["effective_from"]] = version
            by_hand_ids.add(id(version))
        previous = version
    first = versions[0]

    staged: list[dict] = []
    changes: list[dict] = []
    stage: str | None = None
    source: dict | None = None
    attempt_start: date | None = None
    since: date | None = None
    formation_dates: list[date] = []
    deadline: date | None = None
    failed: date | None = None
    level: int | None = None  # the level the habit has, derived: a streak may have raised it
    previous_stored: int | None = None
    was_paused = False  # paused at the end of the previous day
    streak = 0
    auto_reason = ""
    pending = list(versions)
    seen_days: list[Day] = []  # the days of the current attempt
    walk = iter_episodes(seen_days, versions)
    episodes: list[Episode] = []
    index = -1
    current = min([versions[0]["effective_from"]] + [day.date for day in days[:1]])
    while current <= today:
        started = None
        fresh = False
        moves: list[tuple[dict, dict]] = []  # (the move, the version that wrote it)
        today_status = None
        auto_reason = ""
        while pending and pending[0]["effective_from"] <= current:
            source = started = pending.pop(0)
            stored_level = current_level_number(source["spec"])
            top = len(source["spec"].get("levels") or []) or 1
            mark = source["spec"].get(LEVEL_SET, None)
            if started is first:
                level = stored_level
            elif isinstance(mark, dict):
                # The level button wrote a move: it is applied below, once the day's streak is known.
                moves.append((mark, source))
                fresh = True
            elif mark is True:  # an absolute target (old form)
                target = min(stored_level, top)
                fresh = True
                streak = 0
                if target != level and level_log is not None:
                    level_log.append(_level_change(current, level, target, source.get("reason", ""), author_of(source)))
                level = target
            elif mark is False:
                # Written by every other version: the stored level is not a move, the derived one stays.
                level = min(level, top)
                fresh = fresh or id(started) in by_hand_ids
            else:
                # An old version without the mark: a stored level that differs from the one before moved it.
                moved = stored_level != previous_stored
                fresh = fresh or id(started) in by_hand_ids or moved
                if moved:
                    streak = 0
                    if level_log is not None:
                        level_log.append(
                            _level_change(current, level, stored_level, source.get("reason", ""), author_of(source))
                        )
                    level = stored_level
            previous_stored = stored_level
        now_paused = source is not None and bool(source["spec"].get(PAUSED))
        if was_paused and not now_paused and failed is None:
            fresh = True  # a resume after a whole paused day begins a new attempt; a failed one stays failed
        if fresh:
            attempt_start, failed = current, None
            seen_days = []
            walk = iter_episodes(seen_days, versions)
            episodes = []
        if days and current >= days[0].date:
            seen_days.append(days[index + 1])
            _day, episodes = next(walk)
            index += 1
            status = today_status = days[index].status
            if status == "success":
                streak += 1
            elif status != OFF_SCHEDULE and (status not in ("no_data", "open") or current < today):
                streak = 0  # only today may still be open
        if source is None:
            current += timedelta(days=1)
            continue
        stored = source["spec"]
        before = stage
        if stage is None or current in by_hand:
            if stored.get("stage") != stage:
                changes.append(
                    {
                        "date": current,
                        "from": stage,
                        "to": stored.get("stage"),
                        "reason": by_hand.get(current, source).get("reason", ""),
                        "auto": False,
                    }
                )
            stage = stored.get("stage")
        spec = {key: value for key, value in stored.items() if key not in (STAGE_SET, LEVEL_SET)}
        if stored.get("levels") and current_level_number(stored) != level:
            spec = apply_rung(spec, level)
        spec["stage"] = stage
        paused = bool(stored.get(PAUSED))
        day_off = off_schedule(spec, current)
        if stage == "planned" or paused:
            streak = 0  # a day before the start, or a paused one, counts for nothing
        levels = spec.get("levels") or []
        for move, origin in moves:
            # A move from the level button holds only if the habit has that level (counting a rise it earned today).
            reach = levels[level].get("streak_days") if level < len(levels) else None
            rises = reach is not None and not (failed or day_off) and stage != "planned" and streak >= int(reach)
            if level + (1 if rises else 0) == move.get("from"):
                target = min(int(move["to"]), len(levels) or 1)
                if level_log is not None:
                    level_log.append(
                        _level_change(current, int(move["from"]), target, origin.get("reason", ""), author_of(origin))
                    )
                level = target
                spec = apply_rung(spec, level) if levels and current_level_number(spec) != level else spec
            streak = 1 if today_status == "success" else 0  # counted again from the day of the move
        autoed = False
        goal = levels[level].get("streak_days") if level is not None and level < len(levels) else None
        if (
            goal is not None
            and not failed
            and not paused
            and not day_off
            and stage != "planned"
            and streak >= int(goal)
        ):
            # The streak earns the next level by itself: a new attempt in formation from today.
            auto_reason = f"Серія без зриву {int(goal)} дн. — рівень {level + 1}"
            if stage != "formation":
                changes.append({"date": current, "from": stage, "to": "formation", "reason": auto_reason, "auto": True})
            if level_log is not None:
                level_log.append(_level_change(current, level, level + 1, auto_reason, "auto"))
            autoed = True
            level += 1
            spec = apply_rung(spec, level)
            stage = spec["stage"] = "formation"
            attempt_start, failed, fresh = current, None, True
            seen_days = [days[index]] if index >= 0 else []
            walk = iter_episodes(seen_days, versions)
            episodes = []
            if seen_days:
                _day, episodes = next(walk)
        window = max(
            int(section(spec, key, defaults)["window_days"])
            for key, defaults in (
                ("stabilization", DEFAULT_STABILIZATION),
                ("integration", DEFAULT_INTEGRATION),
                ("maintenance", DEFAULT_MAINTENANCE),
            )
        )
        move = None
        if not (failed or autoed or paused or day_off):
            _, recent = _evaluation_window(seen_days, window, current)
            move = _stage_move(spec, recent, episodes, current)  # one step a day
        if move:
            changes.append({"date": current, "from": stage, "to": move["to"], "reason": move["reason"], "auto": True})
            stage = spec["stage"] = move["to"]
        new_formation = stage == "formation" and (before != "formation" or fresh or since is None)
        if stage != "formation":
            since = None
        elif new_formation:
            since = current
            formation_dates = []
        limit = formation_days(spec)
        if since is not None:
            if not day_off:
                formation_dates.append(current)
            if started or new_formation:
                deadline = _formation_deadline(spec, current, formation_dates, limit)
            if not (paused or day_off or failed) and len(formation_dates) >= limit:
                failed = current
        was_paused = paused
        if attempts is not None:
            attempts[current] = AttemptDay(
                attempt_start,
                since,
                failed,
                current_level_number(spec),
                limit,
                len(formation_dates) if since else 0,
                deadline if since else None,
                streak,
            )
        level_moved = current_level_number(staged[-1]["spec"]) != current_level_number(spec) if staged else False
        if started or level_moved or staged[-1]["spec"]["stage"] != stage:
            staged.append(
                {
                    "id": source["id"],
                    "effective_from": current,
                    "created_at": source.get("created_at") if started else None,
                    "reason": source.get("reason", "") if started else (auto_reason or move["reason"]),
                    "author": source.get("author", "user") if started else "auto",
                    "spec": spec,
                }
            )
        current += timedelta(days=1)
    return staged, changes


# ---------------------------------------------------------------------------
# Cultivation ranks (inspired by "Warlock of the Magus World")
# ---------------------------------------------------------------------------

ACTIVE_STAGES = ("formation", "stabilization", "integrated")

# active — some habit is being worked on; stabilizing — how many habits have
# reached stabilization or beyond (true means one); integrated — number of
# integrated habits (``by_level {1: n}``); by_level — {level: n}: at least n
# habits whose credit is at that level or above; durable — (count, days) habits
# with a credit held without a break that long.  A habit's credit is the level
# it counts at (see :func:`simulate_stages`).  ``confirmed`` marks the thresholds
# set by the user; the rest are proposals and can be overridden.  Ranks are
# climbed in order: a rank also needs every condition below it.
DEFAULT_RANKS: list[dict] = [
    {"name": "Звичайна людина", "req": {}, "confirmed": True},
    {"name": "Адепт першого рівня", "req": {"active": True}, "confirmed": True},
    {"name": "Адепт другого рівня", "req": {"stabilizing": 1}, "confirmed": True},
    {"name": "Адепт третього рівня", "req": {"stabilizing": 3}, "confirmed": True},
    {"name": "Маг першого рангу", "req": {"by_level": {"1": 1}}, "confirmed": True},
    {"name": "Маг другого рангу", "req": {"by_level": {"1": 2}}, "confirmed": True},
    {"name": "Маг третього рангу", "req": {"by_level": {"1": 4}}, "confirmed": True},
    {"name": "Маг Нової Зірки", "req": {"by_level": {"1": 8, "2": 1}}, "confirmed": True},
    {
        "name": "Маг Нейтронної Зорі",
        "req": {"by_level": {"1": 16, "2": 2, "3": 1}},
        "confirmed": True,
    },
    {
        "name": "Маг Прямого Колапсу",
        "req": {"by_level": {"1": 25, "2": 4, "3": 2, "4": 1}},
        "confirmed": True,
    },
    {
        "name": "Маг Законів",
        "req": {"by_level": {"2": 8, "3": 4, "4": 2, "5": 1}},
        "confirmed": True,
    },
    {
        "name": "Великий Маг Законів",
        "req": {"by_level": {"3": 8, "4": 4, "5": 2}},
        "confirmed": True,
    },
    {
        "name": "Верховний Маг рангу Вічності",
        "req": {"by_level": {"4": 8, "5": 4}},
        "confirmed": True,
    },
    {
        "name": "Той, хто знайшов свій Шлях",
        "req": {"by_level": {"5": 8}},
        "confirmed": True,
    },
]


@dataclass
class HabitRankState:
    habit_id: int
    name: str
    stage: str | None
    credit: int = 0  # the level the habit counts at in ranks (0 — nowhere); kept through a pause
    held_days: int = 0  # unbroken run of days with a credit
    level: int = 1  # passport level that day (missing counts as 1)
    paused: bool = False  # a paused habit counts neither as active nor as stabilizing, and has no credit

    @property
    def counted(self) -> bool:
        return self.credit >= 1 and not self.paused


def simulate_stages(habit_id: int, versions: list[dict], until: date) -> dict[date, HabitRankState]:
    """Each day's stage, level and credit of a habit, from its (staged) versions.

    A day of integration at level L gives credit L.  While the habit is not
    integrated at its level, the credit is at most L - 1: an upgrade keeps the
    credit, a fall out of integration lowers it, and a habit created on a rung
    above 1 has none until it integrates there.
    """
    out: dict[date, HabitRankState] = {}
    if not versions:
        return out
    credit = 0
    held = 0
    current = min(v["effective_from"] for v in versions)
    while current <= until:
        spec = spec_for(versions, current) or {}
        stage = spec.get("stage")
        level = current_level_number(spec)
        credit = level if stage == "integrated" else min(credit, level - 1)
        paused = bool(spec.get(PAUSED))
        if paused or not credit:
            held = 0  # a pause breaks the hold; the credit itself comes back with the resume
        elif not off_schedule(spec, current):
            held += 1
        out[current] = HabitRankState(habit_id, spec.get("name", ""), stage, credit, held, level, paused)
        current += timedelta(days=1)
    return out


def by_level(req: dict) -> dict[int, int]:
    """``req.by_level`` with integer levels; ``integrated: n`` counts as level 1."""
    out = {int(k): int(v) for k, v in (req.get("by_level") or {}).items()}
    if "integrated" in req:
        out[1] = max(out.get(1, 0), int(req["integrated"]))
    return dict(sorted(out.items()))


def _stabilizing_need(req: dict) -> int:
    return int(req.get("stabilizing") or 0)  # true counts as one


def _stabilizing_have(states: list[HabitRankState]) -> int:
    return sum(s.stage == "stabilization" or s.counted for s in states)


def _rank_met(req: dict, states: list[HabitRankState]) -> bool:
    states = [s for s in states if not s.paused]
    if req.get("active") and not any(s.stage in ACTIVE_STAGES or s.counted for s in states):
        return False
    if _stabilizing_have(states) < _stabilizing_need(req):
        return False
    for level, need in by_level(req).items():
        if sum(s.credit >= level for s in states) < need:
            return False
    if req.get("durable"):
        count, days = req["durable"]
        if sum(s.counted and s.held_days >= int(days) for s in states) < int(count):
            return False
    return True


def rank_index(ranks: list[dict], states: list[HabitRankState]) -> int:
    index = 0
    for i, rank in enumerate(ranks):
        if not _rank_met(rank["req"], states):
            break
        index = i
    return index


def _hold_text(days: int) -> str:
    """Hold periods are set in 365-day years or 30-day months."""
    days = int(days)
    if days % 365 == 0:
        years = days // 365
        if years % 10 == 1 and years % 100 != 11:
            word = "рік"
        elif 2 <= years % 10 <= 4 and not 12 <= years % 100 <= 14:
            word = "роки"
        else:
            word = "років"
        return f"{years} {word}"
    return f"{days // 30} міс." if days % 30 == 0 else f"{days} дн."


def rank_requirement_text(req: dict) -> str:
    if not req:
        return "початковий стан"
    parts = []
    if req.get("active"):
        parts.append("є звичка в роботі")
    need = _stabilizing_need(req)
    if need == 1:
        parts.append("звичка у стабілізації")
    elif need > 1:
        parts.append(f"звичок у стабілізації чи далі ≥ {need}")
    levels = by_level(req)
    simple = set(levels) <= {1}
    if levels and simple:
        parts.append(f"інтегрованих звичок ≥ {levels[1]}")
    if req.get("durable"):
        count, days = req["durable"]
        hold = f"≥ {count} утримуються ≥ {_hold_text(days)}"
        parts.append(f"з них {hold}" if simple else hold)
    if simple:
        return ", ".join(parts)
    tiers = ", ".join(f"рівня {k}+ ≥ {n}" for k, n in levels.items())
    head = parts[:-1] if req.get("durable") else parts
    text = ", ".join([*head, f"інтегрованих звичок: {tiers}"])
    return f"{text}; {parts[-1]}" if req.get("durable") else text


def _best(values: list[float], count: int) -> float:
    return sum(sorted(values, reverse=True)[: max(count, 0)])


def rank_progress(
    req: dict, states: list[HabitRankState], readiness: dict[int, float | None] | None = None
) -> list[dict]:
    """Conditions of a rank, each with ``fraction`` — how much of it is done.

    Habits one stage short add their readiness for the next stage, and held
    habits add the share of the hold period already behind them.
    """
    readiness = readiness or {}
    states = [s for s in states if not s.paused]

    def ready(stage: str) -> list[float]:
        return [readiness.get(s.habit_id) or 0.0 for s in states if s.stage == stage and not s.counted]

    parts = []
    if req.get("active"):
        done = any(s.stage in ACTIVE_STAGES or s.counted for s in states)
        parts.append({"label": "Звичка в роботі", "done": done, "fraction": 1.0 if done else 0.0})
    need = _stabilizing_need(req)
    if need:
        have = _stabilizing_have(states)
        fraction = min((have + _best(ready("formation"), need - have)) / need, 1.0)
        if need == 1:
            parts.append({"label": "Звичка у стабілізації", "done": have >= 1, "fraction": fraction})
        else:
            parts.append(
                {
                    "label": "Звички у стабілізації чи далі",
                    "have": have,
                    "need": need,
                    "done": have >= need,
                    "fraction": fraction,
                }
            )
    for level, need in by_level(req).items():
        have = sum(s.credit >= level for s in states)
        # Habits in stabilization at the level (or above) without its credit are one stage short.
        short = [
            readiness.get(s.habit_id) or 0.0
            for s in states
            if s.stage == "stabilization" and s.level >= level and s.credit < level
        ]
        parts.append(
            {
                "label": "Інтегровані звички" if level == 1 else f"Інтегровані звички рівня {level}+",
                "have": have,
                "need": need,
                "done": have >= need,
                "fraction": min((have + _best(short, need - have)) / need, 1.0) if need else 1.0,
            }
        )
    if req.get("durable"):
        count, days = (int(v) for v in req["durable"])
        have = sum(s.counted and s.held_days >= days for s in states)
        held = [min(s.held_days / days, 1.0) for s in states if s.counted]
        parts.append(
            {
                "label": f"Утримуються ≥ {_hold_text(days)}",
                "have": have,
                "need": count,
                "done": have >= count,
                "fraction": _best(held, count) / count if count else 1.0,
            }
        )
    return parts


def breakthrough(parts: list[dict]) -> int:
    """«Прорив»: percent of the way to the next rank, the mean of its conditions, rounded down."""
    if not parts:
        return 100
    return int(sum(part["fraction"] for part in parts) / len(parts) * 100)


def _stage_counts(states: list[HabitRankState]) -> dict[str, int]:
    counts = {stage: 0 for stage in STAGES}
    for state in states:
        if state.stage in counts:
            counts[state.stage] += 1
    return counts


def compute_rank(
    habit_versions: dict[int, list[dict]],
    until: date,
    ranks: list[dict] | None = None,
    readiness: dict[int, float | None] | None = None,
) -> dict:
    """Rank on ``until`` with its history; ``readiness`` (habit id → 0..1) feeds the «Прорив» percent."""
    ranks = ranks or DEFAULT_RANKS
    daily = {hid: simulate_stages(hid, versions, until) for hid, versions in habit_versions.items()}
    first = min((min(days) for days in daily.values() if days), default=until)
    history, timeline, previous, peak = [], [], 0, 0
    current = first
    while current <= until:
        on_day = [days[current] for days in daily.values() if current in days]
        index = rank_index(ranks, on_day)
        counts = _stage_counts(on_day)
        if not timeline or any(timeline[-1][stage] != counts[stage] for stage in STAGES):
            timeline.append({"date": current.isoformat(), **counts})
        if index != previous:
            history.append(
                {
                    "date": current.isoformat(),
                    "from": previous,
                    "to": index,
                    "from_name": ranks[previous]["name"],
                    "to_name": ranks[index]["name"],
                }
            )
            previous = index
        peak = max(peak, index)
        current += timedelta(days=1)
    states = [days[until] for days in daily.values() if until in days]
    if timeline and timeline[-1]["date"] != until.isoformat():
        timeline.append({"date": until.isoformat(), **_stage_counts(states)})
    index = rank_index(ranks, states)
    nxt = ranks[index + 1] if index + 1 < len(ranks) else None
    progress = rank_progress(nxt["req"], states, readiness) if nxt else []

    warnings = []
    if index < peak:
        warnings.append(
            f"Найвищий досягнутий ранг — {ranks[peak]['name']}; він повернеться, коли звички знову інтегруються."
        )

    return {
        "index": index,
        "name": ranks[index]["name"],
        "peak_index": peak,
        "peak_name": ranks[peak]["name"],
        "next": None
        if nxt is None
        else {
            "index": index + 1,
            "name": nxt["name"],
            "requirement": rank_requirement_text(nxt["req"]),
            "progress": progress,
            "breakthrough": breakthrough(progress),
            "confirmed": nxt.get("confirmed", False),
        },
        "ladder": [
            {
                "index": i,
                "name": r["name"],
                "requirement": rank_requirement_text(r["req"]),
                "confirmed": r.get("confirmed", False),
            }
            for i, r in enumerate(ranks)
        ],
        "habits": [
            {
                "habit_id": s.habit_id,
                "name": s.name,
                "stage": s.stage,
                "counted": s.counted,
                "credit": 0 if s.paused else s.credit,
                "paused": s.paused,
                "held_days": s.held_days,
                "level": s.level,
            }
            for s in states
        ],
        "stages": _stage_counts(states),
        "timeline": timeline,
        "history": history,
        "warnings": warnings,
    }


def progress_history(habits: list[dict], since: date, today: date, ranks: list[dict] | None = None) -> dict:
    """Cultivation progress day by day, from ``since`` (or the first habit) to ``today``.

    ``habits`` holds ``id``, ``versions`` and ``days`` built through ``today``, and
    optionally ``attempts`` (day → :class:`AttemptDay`) to clip each day's readiness to its attempt.
    Each day is judged as it was then: the passport in force, the days and
    deviations up to that day, the stages of that day.  Returns «Прорив» with
    the rank per day, every habit's readiness for its next stage (with that day's
    stage and level), and its stages as segments.
    """
    ranks = ranks or DEFAULT_RANKS
    daily = {h["id"]: simulate_stages(h["id"], h["versions"], today) for h in habits}
    first = min((min(states) for states in daily.values() if states), default=today)
    start = max(since, first)
    dates = {h["id"]: [d.date for d in h["days"]] for h in habits}
    points: list[dict] = []
    readiness_series: dict[int, list[dict]] = {h["id"]: [] for h in habits}
    segments: dict[int, list[dict]] = {h["id"]: [] for h in habits}
    current = start
    while current <= today:
        readiness: dict[int, float | None] = {}
        for habit in habits:
            hid = habit["id"]
            spec = spec_for(habit["versions"], current)
            if spec is None:
                continue
            cut = habit["days"][: bisect.bisect_right(dates[hid], current)]
            attempt = (habit.get("attempts") or {}).get(current)
            cut, seen = clip_attempt(cut, habit["versions"], attempt.start if attempt else None)
            readiness[hid] = stage_readiness(spec, cut, seen, current, bool(attempt and attempt.failed_on))
            stage = daily[hid][current].stage if current in daily[hid] else None
            readiness_series[hid].append(
                {
                    "date": current.isoformat(),
                    "value": readiness[hid],
                    "stage": stage,
                    "level": current_level_number(spec),
                }
            )
            run = segments[hid]
            if run and run[-1]["stage"] == stage:
                run[-1]["end"] = current.isoformat()
            else:
                run.append({"stage": stage, "start": current.isoformat(), "end": current.isoformat()})
        states = [states_by_day[current] for states_by_day in daily.values() if current in states_by_day]
        index = rank_index(ranks, states)
        nxt = ranks[index + 1] if index + 1 < len(ranks) else None
        points.append(
            {
                "date": current.isoformat(),
                "breakthrough": breakthrough(rank_progress(nxt["req"], states, readiness)) if nxt else 100,
                "rank_index": index,
                "rank_name": ranks[index]["name"],
                "next_name": nxt["name"] if nxt else None,
            }
        )
        current += timedelta(days=1)
    return {"days": points, "readiness": readiness_series, "segments": segments}


def deviations_by_month(episodes: list[Episode], today: date, months: int = 12) -> list[dict]:
    """Deviations of all habits per month (by start), with the median days to the first good day."""
    out = []
    year, month = today.year, today.month
    keys = []
    for _ in range(months):
        keys.append(f"{year:04d}-{month:02d}")
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    for key in reversed(keys):
        started = [e for e in episodes if e.start.isoformat()[:7] == key]
        first_ok = [e.days_to_first_ok for e in started if e.first_ok]
        out.append(
            {
                "month": key,
                "deviations": len(started),
                "fail_days": sum(e.fail_days for e in started),
                "first_ok_median": _median(first_ok),
                "unrecovered": sum(1 for e in started if e.first_ok is None),
            }
        )
    return out


# ---------------------------------------------------------------------------
# All habits together (home statistics)
# ---------------------------------------------------------------------------

ROLLING_DAYS = 7
JUDGED_STATUSES = ("success", "minimum", "fail")


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _counts(days: list[Day]) -> dict:
    counts = {status: 0 for status in DAY_STATUSES}
    for day in days:
        counts[day.status] += 1
    judged = sum(counts[s] for s in JUDGED_STATUSES)
    return {
        "counts": counts,
        "judged": judged,
        "warnings": sum(1 for day in days if day.status == "success" and day.warning),
        "success_rate": _share(counts["success"], judged),
        "acceptable_rate": _share(counts["success"] + counts["minimum"], judged),
    }


def _window(days: list[Day], end: date, length: int) -> list[Day]:
    return _evaluation_window(days, length, end)[1]


def _clean_streaks(by_habit: list[dict[date, Day]], today: date) -> tuple[int, int]:
    """Days in a row with at least one judged habit and no habit broken.

    A past day without any judged habit ends the run; today is still open, so
    it only extends the run once something is recorded.
    """
    starts = [min(days) for days in by_habit if days]
    if not starts:
        return 0, 0
    run = best = 0
    current = min(starts)
    while current <= today:
        statuses = [days[current].status for days in by_habit if current in days]
        if statuses and all(status == OFF_SCHEDULE for status in statuses):
            current += timedelta(days=1)
            continue
        judged = sum(1 for s in statuses if s in JUDGED_STATUSES)
        if "fail" in statuses or (judged == 0 and current < today):
            run = 0
        elif judged:
            run += 1
        best = max(best, run)
        current += timedelta(days=1)
    return run, best


def combined_stats(habits: list[dict], since: date, today: date) -> dict:
    """Every habit's day states side by side, plus totals across them.

    ``habits`` are dicts with ``id`` and their full ``days`` (Day objects);
    other keys are passed through. Shares follow the per-habit rates: success
    over judged days (success, minimum, fail) — a day without data is never a
    failure, and the rolling share looks back across ``since`` as well.
    """
    dates = [since + timedelta(days=offset) for offset in range((today - since).days + 1)]
    by_habit = [{day.date: day for day in habit["days"]} for habit in habits]

    habit_rows = []
    for habit, days in zip(habits, by_habit):
        all_days = list(days.values())
        habit_rows.append(
            {
                **{key: value for key, value in habit.items() if key != "days"},
                "rates": {
                    "7": _counts(_window(all_days, today, 7)),
                    "30": _counts(_window(all_days, today, 30)),
                    "all": _counts(all_days),
                },
                "series": [
                    {
                        "date": current.isoformat(),
                        "status": days[current].status if current in days else None,
                        "warning": days[current].warning if current in days else "",
                        "rolling": _counts(_window(all_days, current, ROLLING_DAYS))["success_rate"],
                    }
                    for current in dates
                ],
            }
        )

    daily = []
    for current in dates:
        present = [days[current] for days in by_habit if current in days]
        rolling = [day for habit in habits for day in _window(habit["days"], current, ROLLING_DAYS)]
        daily.append(
            {
                "date": current.isoformat(),
                "habits": len(present),
                **_counts(present),
                "rolling": _counts(rolling)["success_rate"],
            }
        )

    streak, best = _clean_streaks(by_habit, today)
    today_days = [days[today] for days in by_habit if today in days]
    return {
        "since": since.isoformat(),
        "until": today.isoformat(),
        "habits": habit_rows,
        "daily": daily,
        "summary": {
            "habits": len(habits),
            "today": {
                **_counts(today_days),
                "pending": sum(1 for d in today_days if d.status == "no_data" and d.detail != PAUSE_DETAIL),
            },
            "rates": {
                key: _counts([day for habit in habits for day in _window(habit["days"], today, length)])
                for key, length in (("7", 7), ("30", 30))
            }
            | {"all": _counts([day for days in by_habit for day in days.values()])},
            "clean_streak": streak,
            "best_clean_streak": best,
        },
    }
