"""Habit cultivation: day states, recovery maths, stage readiness, ranks and the API.

Run with:  python -m backend.tests.test_cultivation
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Kyiv")
D0 = date(2026, 11, 2)  # a Monday

SPEC = {
    "name": "Sleep",
    "stage": "formation",
    "start_date": D0.isoformat(),
    "level": {"wake_by": "08:00", "min_sleep_h": 7},
    "minimum": {"wake_by": "09:00", "min_sleep_h": 5.5},
    "rules": {"confirm_days": 2, "recovery_ok_days": 2},
}


def main() -> int:
    from backend import cultivation as cv

    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"  PASS  {label}")
        else:
            failures.append(f"{label} {detail}".strip())
            print(f"  FAIL  {label} {detail}")

    def night(wake_day: date, bed: str, wake: str, note: str = "", log_id: int = 1) -> cv.Night:
        bed_t, wake_t = cv.parse_hhmm(bed), cv.parse_hhmm(wake)
        bed_day = wake_day - timedelta(days=1) if bed_t > wake_t else wake_day
        return cv.Night(log_id, datetime.combine(bed_day, bed_t, TZ), datetime.combine(wake_day, wake_t, TZ), note)

    def versions(*items):
        return [{"id": i + 1, "effective_from": eff, "spec": spec} for i, (eff, spec) in enumerate(items)]

    def sleep_days(nights, until, vers=None, marks=None, modes=None):
        vers = vers or versions((D0, SPEC))
        obs: dict = {}
        for n in nights:
            obs.setdefault(n.wake.date(), cv.Observation()).nights.append(n)
        return cv.build_days("sleep", vers, obs, marks or {}, modes or [], until), vers

    print("\n[1] Day states")
    d = D0 + timedelta(days=1)
    days, _ = sleep_days([night(d, "23:00", "07:00")], d)
    check("on time and long enough is success", days[-1].status == "success", days[-1].status)
    check("a day without a record is no data, not a failure", days[0].status == "no_data", days[0].status)
    check("late but within minimum", sleep_days([night(d, "01:00", "08:30")], d)[0][-1].status == "minimum")
    check("below minimum is a failure", sleep_days([night(d, "04:00", "11:30")], d)[0][-1].status == "fail")
    check("on time but too short fails", sleep_days([night(d, "02:30", "07:30")], d)[0][-1].status == "fail")

    bounded = {**SPEC, "level": {"wake_by": "08:00", "min_sleep_h": 7, "max_sleep_h": 9}, "minimum": {}}
    statuses = [
        sleep_days([night(d, bed, "07:30")], d, vers=versions((D0, bounded)))[0][-1].status
        for bed in ("22:30", "23:30", "22:00")
    ]
    check("upper sleep bound respected", statuses == ["success", "success", "fail"], str(statuses))
    check(
        "level text",
        cv.level_text("sleep", bounded["level"]) == "підйом ≤ 08:00, 7–9 год",
        cv.level_text("sleep", bounded["level"]),
    )
    try:
        cv.validate_spec("sleep", cv.merge_patch(bounded, {"level": {"max_sleep_h": 6}}))
        check("min > max rejected", False)
    except cv.PassportError:
        check("min > max rejected", True)

    nap = night(d, "14:00", "15:00", log_id=2)
    day = sleep_days([nap, night(d, "23:30", "07:00")], d)[0][-1]
    check(
        "longest sleep is the night, naps counted",
        (day.status, day.naps) == ("success", 1),
        str((day.status, day.naps)),
    )
    tap = cv.Night(3, datetime.combine(d, cv.parse_hhmm("05:43"), TZ), datetime.combine(d, cv.parse_hhmm("05:43"), TZ))
    day = sleep_days([tap], d)[0][-1]
    check("accidental zero-length record is neutral", (day.status, day.met) == ("no_data", None), str(day.status))
    huge = cv.Night(
        4,
        datetime.combine(d - timedelta(days=1), cv.parse_hhmm("06:00"), TZ),
        datetime.combine(d, cv.parse_hhmm("07:00"), TZ),
    )
    check("implausible 25 h record is flagged", sleep_days([huge], d)[0][-1].status == "invalid")

    marks = {d: {"status": "exception", "reason": "illness"}}
    day = sleep_days([night(d, "04:00", "12:00")], d, marks=marks)[0][-1]
    check("manual exception overrides", (day.status, day.met) == ("exception", None), day.status)
    marks = {d: {"status": "fail", "reason": "late, time unknown"}}
    check("manual failure without a record", sleep_days([], d, marks=marks)[0][-1].status == "fail")

    unrated = {**SPEC, "level": {"wake_by": None, "min_sleep_h": None}}
    day = sleep_days([night(d, "01:00", "10:00")], d, vers=versions((D0, unrated)))[0][-1]
    check("no criterion means unrated", (day.status, day.met) == ("unrated", None), day.status)

    stricter = {**SPEC, "level": {"wake_by": "07:30", "min_sleep_h": 7}}
    vers = versions((D0, SPEC), (D0 + timedelta(days=2), stricter))
    days, _ = sleep_days(
        [night(D0 + timedelta(days=1), "00:00", "07:45"), night(D0 + timedelta(days=2), "00:00", "07:45")],
        D0 + timedelta(days=2),
        vers=vers,
    )
    check(
        "criteria apply from their effective date",
        [x.status for x in days[1:]] == ["success", "minimum"],
        str([x.status for x in days]),
    )

    entry = night(d, "01:00", "08:30")
    normal = sleep_days([entry], d)[0][-1]
    degraded = sleep_days([entry], d, modes=[{"start_date": d, "end_date": None}])[0][-1]
    check("minimum is neutral in normal mode", (normal.status, normal.met) == ("minimum", None))
    check("minimum is met in degraded mode", (degraded.status, degraded.met) == ("minimum", True))

    obs = {d: cv.Observation(amount=12, events=1)}
    build_spec = {"name": "Read", "stage": "formation", "start_date": D0.isoformat(), "level": {"min_amount": 10}}
    days = cv.build_days("build", versions((D0, build_spec)), obs, {}, [], d)
    check("build habit: threshold met", days[-1].status == "success" and days[0].status == "no_data")
    short = {d: cv.Observation(amount=5, events=1)}
    build = versions((D0, build_spec))
    timed_today = cv.build_days("build", build, short, {}, [], d, unit="хв")[-1]
    check(
        "timed habit: today below the goal is open, not a failure",
        (timed_today.status, timed_today.met, timed_today.as_dict()["status_label"]) == ("open", None, "Триває"),
        timed_today.status,
    )
    check(
        "timed habit: the day below the goal fails once it is over",
        cv.build_days("build", build, short, {}, [], d, today=d + timedelta(days=1), unit="хв")[-1].status == "fail",
    )
    check(
        "a habit counted in other units fails today at once",
        cv.build_days("build", build, short, {}, [], d, unit="кроків")[-1].status == "fail",
    )
    check(
        "a failure marked by hand today stays a failure",
        cv.build_days("build", build, short, {d: {"status": "fail", "reason": "x"}}, [], d, unit="хв")[-1].status
        == "fail",
    )
    day_off = {d: {"status": "exception", "reason": "x"}}
    off = cv.build_days("build", build, short, day_off, [], d, today=d + timedelta(days=1), unit="хв")
    check(
        "a day off keeps a short timer entry from failing and is no deviation",
        (off[-1].status, off[-1].met) == ("exception", None) and cv.find_episodes(off, build) == [],
        off[-1].status,
    )
    banded = {**build_spec, "tolerance": {"min_amount": 4}}
    within = cv.build_days("build", versions((D0, banded)), short, {}, [], d, unit="хв")[-1]
    check("timed habit: today within the tolerance is a success", within.status == "success" and bool(within.warning))
    check(
        "an open day is neither observed nor a deviation",
        cv.rate([timed_today], 30, d)["observed_days"] == 0 and cv.find_episodes([timed_today], build) == [],
    )
    late = {d: cv.Observation(nights=[night(d, "04:00", "12:00")])}
    check(
        "a sleep habit counted in hours is not a timer",
        cv.build_days("sleep", versions((D0, SPEC)), late, {}, [], d, unit="год")[-1].status == "fail",
    )
    quit_spec = {"name": "No phone", "stage": "formation", "start_date": D0.isoformat()}
    days = cv.build_days(
        "quit", versions((D0, quit_spec)), {d: cv.Observation(events=1)}, {}, [], d + timedelta(days=1)
    )
    check(
        "quit habit: relapse fails, past days succeed, today open",
        [x.status for x in days] == ["success", "fail", "no_data"],
        str([x.status for x in days]),
    )

    print("\n[2] Deviations and recovery")
    mon = D0
    nights = [
        night(mon, "04:00", "12:00", "Причина: робота"),
        night(mon + timedelta(1), "04:30", "12:30"),
        night(mon + timedelta(2), "23:00", "07:00"),
        night(mon + timedelta(3), "23:00", "07:00"),
    ]
    days, vers = sleep_days(nights, mon + timedelta(3))
    episodes = cv.find_episodes(days, vers)
    first = episodes[0] if episodes else None
    check(
        "Monday break, Wednesday back, confirmed Thursday",
        len(episodes) == 1 and (first.fail_days, first.days_to_first_ok, first.days_to_confirmed) == (2, 2, 3),
        str([e.as_dict(mon) for e in episodes]),
    )
    check("deviation reason captured", first is not None and first.reasons == ["робота"])
    summary = cv.recovery_summary(episodes, days, mon + timedelta(3), 2)
    check(
        "recovered within term",
        (summary["in_term"], summary["judged"]) == (1, 1) and summary["current_deviation"] is None,
    )

    nights = [
        night(D0, "04:00", "12:00"),
        night(D0 + timedelta(1), "23:00", "07:00"),
        night(D0 + timedelta(2), "04:00", "12:00"),
        night(D0 + timedelta(4), "23:00", "07:00"),
        night(D0 + timedelta(5), "23:00", "07:00"),
    ]
    days, vers = sleep_days(nights, D0 + timedelta(5))
    e = cv.find_episodes(days, vers)[0]
    check(
        "no data is neutral and a relapse resets confirmation",
        (e.fail_days, e.days_to_first_ok, e.days_to_confirmed) == (2, 1, 5),
        str((e.fail_days, e.days_to_first_ok, e.days_to_confirmed)),
    )

    days, vers = sleep_days([night(D0 + timedelta(i), "23:00", "07:00") for i in range(5)], D0 + timedelta(4))
    summary = cv.recovery_summary(cv.find_episodes(days, vers), days, D0 + timedelta(4), 2)
    check("recovery is untested without failures", not summary["tested"] and summary["in_term_share"] is None)

    days, vers = sleep_days([night(D0 + timedelta(i), "04:00", "12:00") for i in range(4)], D0 + timedelta(3))
    summary = cv.recovery_summary(cv.find_episodes(days, vers), days, D0 + timedelta(3), 2)
    check(
        "ongoing deviation past the term counts as missed",
        summary["current_deviation"]["fail_days"] == 4 and (summary["in_term"], summary["judged"]) == (0, 1),
    )

    print("\n[3] Stage readiness")
    spec = {
        **SPEC,
        "stage": "stabilization",
        "integration": {
            "window_days": 14,
            "min_observed_days": 10,
            "min_success_rate": 0.8,
            "max_recovery_days": 2,
            "max_deviation_days": 7,
        },
    }
    today = D0 + timedelta(days=13)
    perfect = [night(D0 + timedelta(i), "23:00", "07:00") for i in range(14)]
    days, vers = sleep_days(perfect, today, vers=versions((D0, spec)))
    check_result = cv.integration_check(spec, days, cv.find_episodes(days, vers), today)
    recovery = next(c for c in check_result["criteria"] if c["key"] == "recovery")
    check(
        "perfect run leaves recovery untested and not ready",
        recovery["status"] == "untested" and not check_result["ready"],
        str(recovery),
    )
    one_slip = perfect[:5] + [night(D0 + timedelta(5), "04:00", "12:00")] + perfect[6:]
    days, vers = sleep_days(one_slip, today, vers=versions((D0, spec)))
    episodes = cv.find_episodes(days, vers)
    check_result = cv.integration_check(spec, days, episodes, today)
    check("a quick recovery makes the habit ready", check_result["ready"], str(check_result["criteria"]))
    rec = cv.recommendation(spec, days, episodes, today)
    check("recommendation suggests integration", rec is not None and rec["to"] == "integrated", str(rec))
    formation = {**SPEC, "stabilization": {"window_days": 14, "min_success_rate": 0.7, "min_observed_days": 10}}
    days, vers = sleep_days(perfect, today, vers=versions((D0, formation)))
    rec = cv.recommendation(formation, days, cv.find_episodes(days, vers), today)
    check("formation → stabilization recommended", rec is not None and rec["to"] == "stabilization", str(rec))
    ready = cv.stage_readiness(formation, days, cv.find_episodes(days, vers), today)
    check("readiness is full once the move is recommended", ready == 1.0, str(ready))
    days, vers = sleep_days(perfect[:5], D0 + timedelta(days=4), vers=versions((D0, formation)))
    ready = cv.stage_readiness(formation, days, cv.find_episodes(days, vers), D0 + timedelta(days=4))
    check("readiness: 5 of 10 observed days, rate above the bar", ready == 0.5, str(ready))
    check("no readiness for an integrated habit", cv.stage_readiness({"stage": "integrated"}, days, [], today) is None)
    early = cv.stage_progress(formation, days, cv.find_episodes(days, vers), D0 + timedelta(days=4))
    check(
        "stage progress names what is missing",
        early["target"] == "stabilization" and early["blockers"] and "5 з 10" in early["blockers"][0],
        str(early),
    )
    days, vers = sleep_days(perfect, today, vers=versions((D0, spec)))
    stuck = cv.stage_progress(spec, days, cv.find_episodes(days, vers), today)
    check(
        "a perfect run waits just below 100% for a tested recovery",
        stuck["readiness"] == 0.99 and any("ще не було збою" in b for b in stuck["blockers"]),
        str(stuck),
    )

    print("\n[3b] Progress history")
    fvers = versions((D0, formation))
    fdays, _ = sleep_days(perfect, today, vers=fvers)
    hist = cv.progress_history([{"id": 1, "versions": fvers, "days": fdays}], D0 - timedelta(days=30), today)
    check("history starts with the first habit", hist["days"][0]["date"] == D0.isoformat(), hist["days"][0]["date"])
    check("one point per day", len(hist["days"]) == 14, str(len(hist["days"])))
    now = cv.compute_rank({1: fvers}, today, readiness={1: cv.stage_readiness(formation, fdays, [], today)})
    check(
        "the last day matches the current Прорив",
        hist["days"][-1]["breakthrough"] == now["next"]["breakthrough"],
        f"{hist['days'][-1]} vs {now['next']['breakthrough']}",
    )
    check(
        "readiness grows day by day as it was then",
        hist["readiness"][1][0]["value"] < hist["readiness"][1][-1]["value"] == 1.0,
        str([r["value"] for r in hist["readiness"][1]]),
    )
    check(
        "each readiness point carries that day's stage and level",
        all(r["stage"] == "formation" and r["level"] == 1 for r in hist["readiness"][1]),
        str(hist["readiness"][1][:2]),
    )
    check(
        "the stage path is one formation segment",
        hist["segments"][1] == [{"stage": "formation", "start": D0.isoformat(), "end": today.isoformat()}],
        str(hist["segments"][1]),
    )
    slips = cv.find_episodes(*sleep_days(one_slip, today, vers=versions((D0, spec))))
    monthly = cv.deviations_by_month(slips, today, months=3)
    check(
        "deviations per month with the days to the first good day",
        len(monthly) == 3
        and monthly[-1]["month"] == today.isoformat()[:7]
        and sum(m["deviations"] for m in monthly) == 1
        and [m["first_ok_median"] for m in monthly if m["deviations"]] == [1],
        str(monthly),
    )
    slipping = {**SPEC, "stage": "integrated", "maintenance": {"window_days": 14, "min_success_rate": 0.6}}
    late = [night(D0 + timedelta(i), "04:00", "12:00") for i in range(14)]
    days, vers = sleep_days(late, today, vers=versions((D0, slipping)))
    rec = cv.recommendation(slipping, days, cv.find_episodes(days, vers), today)
    check(
        "a slipping integrated habit goes back to stabilization",
        rec is not None and rec["to"] == "stabilization",
        str(rec),
    )
    check("the recovery stage is gone", "recovery" not in cv.STAGES)

    print("\n[3c] Stages move by themselves")
    fvers = versions((D0, SPEC))
    fdays, _ = sleep_days(perfect, today, vers=fvers)
    staged, changes = cv.staged_versions(fvers, fdays, today)
    moved = D0 + timedelta(days=9)  # the 10th observed day, all of them successes
    check(
        "formation moves to stabilization on the day the criteria are met",
        [(v["effective_from"], v["spec"]["stage"], v["author"]) for v in staged]
        == [(D0, "formation", "user"), (moved, "stabilization", "auto")]
        and changes[-1]["auto"]
        and changes[-1]["date"] == moved,
        str([(v["effective_from"], v["spec"]["stage"]) for v in staged]),
    )
    check("the stored versions are left as they are", len(fvers) == 1 and fvers[0]["spec"]["stage"] == "formation")
    tvers = [
        {**v, "reason": f"v{v['id']}"} for v in versions((D0, SPEC), (D0, {**SPEC, "level": {"wake_by": "08:30"}}))
    ]
    check(
        "the first stage comes with the reason of the version that set it",
        cv.staged_versions(tvers, fdays, today)[1][0]["reason"] == "v1",
        str(cv.staged_versions(tvers, fdays, today)[1][0]),
    )
    check(
        "rank counts the stage the habit reached",
        cv.compute_rank({1: staged}, today)["name"] == "Адепт другого рівня"
        and cv.compute_rank({1: fvers}, today)["name"] == "Адепт першого рівня",
    )
    stricter = {**SPEC, "level": {"wake_by": "08:00", "min_sleep_h": 7.5}}
    for label, later in (
        ("an older passport edit", stricter),
        ("a passport edit", {**stricter, cv.STAGE_SET: False}),
    ):
        evers = versions((D0, SPEC), (D0 + timedelta(days=11), later))
        edays, _ = sleep_days(perfect, today, vers=evers)
        estaged, _ = cv.staged_versions(evers, edays, today)
        check(
            f"{label} after the move keeps the stage",
            cv.latest_spec(estaged)["stage"] == "stabilization"
            and cv.latest_spec(estaged)["level"]["min_sleep_h"] == 7.5
            and cv.STAGE_SET not in cv.latest_spec(estaged),
            str([(v["effective_from"], v["spec"]["stage"]) for v in estaged]),
        )
    hand = {**SPEC, "stage": "integrated", cv.STAGE_SET: True}
    hvers = versions((D0, SPEC), (D0 + timedelta(days=11), hand))
    hdays, _ = sleep_days(perfect, today, vers=hvers)
    hstaged, hchanges = cv.staged_versions(hvers, hdays, today)
    check(
        "a stage set by hand holds while its criteria allow",
        cv.latest_spec(hstaged)["stage"] == "integrated" and not hchanges[-1]["auto"],
        str(hchanges),
    )
    holding = {**SPEC, "stage": "integrated", "maintenance": {"window_days": 14, "min_success_rate": 0.6}}
    # Ten good nights, then late ones: on day 15 only 8 of the last 14 are successes (57% < 60%).
    slide = [night(D0 + timedelta(i), "23:00", "07:00") for i in range(10)]
    slide += [night(D0 + timedelta(i), "04:00", "12:00") for i in range(10, 20)]
    dvers = versions((D0, holding))
    ddays, _ = sleep_days(slide, D0 + timedelta(days=19), vers=dvers)
    _dstaged, dchanges = cv.staged_versions(dvers, ddays, D0 + timedelta(days=19))
    slipped = dchanges[1]
    check(
        "an integrated habit that slips goes back to stabilization by itself",
        slipped["auto"]
        and (slipped["from"], slipped["to"]) == ("integrated", "stabilization")
        and slipped["date"] == D0 + timedelta(days=15),
        str(dchanges),
    )
    check(
        "a stabilization that keeps failing drops to formation",
        dchanges[2]["auto"] and (dchanges[2]["from"], dchanges[2]["to"]) == ("stabilization", "formation"),
        str(dchanges),
    )
    pvers = versions((D0, {**SPEC, "stage": "planned", "start_date": (D0 + timedelta(days=3)).isoformat()}))
    pdays, _ = sleep_days([], D0 + timedelta(days=5), vers=pvers)
    pstaged, _ = cv.staged_versions(pvers, pdays, D0 + timedelta(days=5))
    check(
        "a planned habit starts forming on its start date",
        [(v["effective_from"], v["spec"]["stage"]) for v in pstaged]
        == [(D0, "planned"), (D0 + timedelta(days=3), "formation")],
        str([(v["effective_from"], v["spec"]["stage"]) for v in pstaged]),
    )
    waiting = sleep_days([], D0 + timedelta(days=1), vers=pvers)[0]
    check(
        "before its start date a planned habit keeps its passport without any day",
        waiting == []
        and [v["spec"]["stage"] for v in cv.staged_versions(pvers, waiting, D0 + timedelta(days=1))[0]] == ["planned"],
    )

    print("\n[4] Ranks")

    def stage_versions(*stages):
        return [
            {"id": i + 1, "effective_from": D0 + timedelta(days=on), "spec": {"name": "h", "stage": st}}
            for i, (st, on) in enumerate(stages)
        ]

    def rank_name(habits: dict, on: int) -> str:
        return cv.compute_rank(habits, D0 + timedelta(days=on))["name"]

    check("no habits: mortal", rank_name({}, 0) == "Звичайна людина")
    habits = {1: stage_versions(("formation", 0))}
    check("formation: adept 1", rank_name(habits, 0) == "Адепт першого рівня")
    habits = {1: stage_versions(("formation", 0), ("stabilization", 30))}
    check("stabilization: adept 2", rank_name(habits, 30) == "Адепт другого рівня")
    habits = {
        1: stage_versions(("formation", 0), ("integrated", 90)),
        2: stage_versions(("integrated", 200)),
        3: stage_versions(("integrated", 300)),
    }
    check("3 integrated habits: Magus rank 2", rank_name(habits, 300) == "Маг другого рангу", rank_name(habits, 300))
    two_stab = {1: stage_versions(("stabilization", 0)), 2: stage_versions(("stabilization", 0))}
    check("two habits in stabilization: still adept 2", rank_name(two_stab, 0) == "Адепт другого рівня")
    three_stab = {**two_stab, 3: stage_versions(("stabilization", 0))}
    check("three habits in stabilization: adept 3", rank_name(three_stab, 0) == "Адепт третього рівня")
    almost_integrated = cv.compute_rank(three_stab, D0, readiness={1: 0.99, 2: 0.8, 3: 0.6})
    check(
        "99% readiness does not earn Magus rank 1 before integration",
        almost_integrated["name"] == "Адепт третього рівня"
        and almost_integrated["next"]["name"] == "Маг першого рангу"
        and almost_integrated["next"]["breakthrough"] == 99
        and almost_integrated["next"]["progress"][0]["have"] == 0
        and not almost_integrated["next"]["progress"][0]["done"],
        str(almost_integrated["next"]),
    )
    one_each = {1: stage_versions(("integrated", 0)), 2: stage_versions(("stabilization", 0))}
    check("one integrated and one stabilizing: adept 2", rank_name(one_each, 0) == "Адепт другого рівня")
    one_of_three = {**one_each, 3: stage_versions(("stabilization", 0))}
    check("one integrated and two stabilizing: Magus rank 1", rank_name(one_of_three, 0) == "Маг першого рангу")
    lone = {1: stage_versions(("integrated", 0))}
    check("ranks are climbed in order: a lone integrated habit", rank_name(lone, 0) == "Адепт другого рівня")
    check("planned habit is not active", rank_name({1: stage_versions(("planned", 0))}, 0) == "Звичайна людина")
    pair = {1: stage_versions(("integrated", 0)), 2: stage_versions(("integrated", 0))}
    pair_and_one = {**pair, 3: stage_versions(("stabilization", 0))}
    check(
        "the default ranks ask for no hold: two integrated habits and a third stabilizing are Magus rank 2 at once",
        rank_name(pair_and_one, 0) == "Маг другого рангу",
    )
    check("no default rank has a hold", not any("durable" in r["req"] for r in cv.DEFAULT_RANKS))
    # A custom ladder may still ask habits to be held (and asks two stabilizing habits for adept 3).
    held_ranks = [dict(r) for r in cv.DEFAULT_RANKS]
    held_ranks[3] = {**held_ranks[3], "req": {"stabilizing": 2}}
    held_ranks[5] = {**held_ranks[5], "req": {**held_ranks[5]["req"], "durable": [1, 30]}}
    held_ranks[6] = {**held_ranks[6], "req": {**held_ranks[6]["req"], "durable": [2, 60]}}
    held_ranks[10] = {**held_ranks[10], "req": {**held_ranks[10]["req"], "durable": [20, 365]}}
    held_ranks[13] = {**held_ranks[13], "req": {**held_ranks[13]["req"], "durable": [128, 1825]}}

    def rank_name(habits: dict, on: int, ranks=held_ranks) -> str:
        return cv.compute_rank(habits, D0 + timedelta(days=on), ranks)["name"]

    check("Magus rank 2 needs a habit held 1 month: 29 days", rank_name(pair, 28) == "Маг першого рангу")
    check("Magus rank 2 needs a habit held 1 month: 30 days", rank_name(pair, 29) == "Маг другого рангу")
    dropped = {
        1: stage_versions(("integrated", 0), ("stabilization", 40), ("integrated", 50)),
        2: stage_versions(("integrated", 0), ("stabilization", 40), ("integrated", 50)),
    }
    fallen = cv.compute_rank(dropped, D0 + timedelta(days=40), held_ranks)
    check(
        "a habit back in stabilization stops counting at once, peak remembered",
        fallen["name"] == "Адепт третього рівня" and fallen["peak_name"] == "Маг другого рангу" and fallen["warnings"],
        f"{fallen['name']} / {fallen['peak_name']}",
    )
    again = cv.compute_rank(dropped, D0 + timedelta(days=60), held_ranks)
    check(
        "re-integration starts the hold again",
        again["name"] == "Маг першого рангу" and {h["held_days"] for h in again["habits"]} == {11},
        f"{again['name']} {[h['held_days'] for h in again['habits']]}",
    )
    check("the hold is earned again after a month", rank_name(dropped, 79) == "Маг другого рангу")
    four = {i: stage_versions(("integrated", 0)) for i in range(1, 5)}
    check("Magus rank 3 needs two habits held 2 months", rank_name(four, 58) == "Маг другого рангу")
    check("Magus rank 3 after 60 days", rank_name(four, 59) == "Маг третього рангу")
    ladder = cv.compute_rank(four, D0, held_ranks)["ladder"]
    starting = {1: stage_versions(("formation", 0))}
    check("Прорив without readiness is 0", cv.compute_rank(starting, D0)["next"]["breakthrough"] == 0)
    half = cv.compute_rank(starting, D0, readiness={1: 0.5})["next"]
    check("Прорив counts readiness for the next stage", half["breakthrough"] == 50, str(half))
    holding = cv.compute_rank(pair, D0 + timedelta(days=14), held_ranks)["next"]
    check(
        "Прорив counts the hold already behind: 2 of 2 integrated, 15 of 30 days",
        holding["name"] == "Маг другого рангу" and holding["breakthrough"] == 75,
        str(holding),
    )
    report = cv.compute_rank(dropped, D0 + timedelta(days=60), held_ranks)
    check(
        "habits per stage today",
        report["stages"] == {"planned": 0, "formation": 0, "stabilization": 0, "integrated": 2},
        str(report["stages"]),
    )
    check(
        "stage timeline keeps only the changes and today",
        [t["date"] for t in report["timeline"]] == [(D0 + timedelta(days=n)).isoformat() for n in (0, 40, 50, 60)]
        and report["timeline"][1]["stabilization"] == 2,
        str(report["timeline"]),
    )
    check("hold shown in months", "утримуються ≥ 2 міс." in ladder[6]["requirement"], ladder[6]["requirement"])
    check("hold shown in years", "≥ 20 утримуються ≥ 1 рік" in ladder[10]["requirement"], ladder[10]["requirement"])
    check("5 years", "≥ 128 утримуються ≥ 5 років" in ladder[13]["requirement"], ladder[13]["requirement"])
    same_day = {1: stage_versions(("formation", 0), ("integrated", 5), ("stabilization", 5))}
    check("same-day correction: last version wins", rank_name(same_day, 5) == "Адепт другого рівня")

    print("\n[4a] Attempts, credit and ranks by level")

    def refused(ranks) -> bool:
        try:
            cv.validate_ranks(ranks)
        except cv.PassportError:
            return True
        return False

    def steps(*items):
        """items: (day offset, stage, level[, stage_set]) — versions of a sleep habit on its ladder."""
        out = []
        for i, item in enumerate(items):
            on, st, lv = item[:3]
            flag = item[3] if len(item) > 3 else True
            spec = {**SPEC, "stage": st, "current_level": lv, "stage_set": flag}
            out.append({"id": i + 1, "effective_from": D0 + timedelta(days=on), "spec": spec})
        return out

    def good(first: int, last: int) -> list:
        return [night(D0 + timedelta(i), "23:00", "07:00") for i in range(first, last + 1)]

    def bad(first: int, last: int) -> list:
        return [night(D0 + timedelta(i), "04:00", "12:00") for i in range(first, last + 1)]

    def walk(vers, nights, last: int):
        """The staged versions, stage changes and attempt per day up to day ``last``."""
        until = D0 + timedelta(days=last)
        days_, _ = sleep_days(nights, until, vers=vers)
        attempts: dict = {}
        staged_, changes_ = cv.staged_versions(vers, days_, until, attempts)
        return staged_, changes_, attempts

    def stage_on(staged_, on: int) -> str | None:
        return (cv.spec_for(staged_, D0 + timedelta(days=on)) or {}).get("stage")

    def credit_on(staged_, on: int) -> int:
        return cv.simulate_stages(1, staged_, D0 + timedelta(days=on))[D0 + timedelta(days=on)].credit

    ones = [{"name": "-", "req": {}}, {"name": "M1", "req": {"by_level": {"1": 1}}}]

    def rank_on(staged_, on: int, ranks=ones) -> int:
        return cv.rank_index(ranks, [cv.simulate_stages(1, staged_, D0 + timedelta(days=on))[D0 + timedelta(days=on)]])

    up_vers = steps((0, "integrated", 1), (10, "formation", 2))
    st, ch, att = walk(up_vers, good(0, 40), 40)
    check("an upgrade puts the habit in formation", stage_on(st, 9) == "integrated" and stage_on(st, 10) == "formation")
    check(
        "the upgrade keeps the lower rank and the hold run",
        credit_on(st, 12) == 1
        and rank_on(st, 12) == 1
        and cv.simulate_stages(1, st, D0 + timedelta(days=12))[D0 + timedelta(days=12)].held_days == 13,
    )
    check(
        "an upgrade does not re-promote from the old successes",
        stage_on(st, 12) == "formation" and stage_on(st, 18) == "formation" and stage_on(st, 19) == "stabilization",
        str([(c["date"], c["to"]) for c in ch]),
    )
    check(
        "the new level integrates only after its own window and the credit follows",
        credit_on(st, 19) == 1 and stage_on(st, 40) in ("stabilization", "integrated"),
        str([(c["date"].isoformat(), c["to"]) for c in ch]),
    )
    check(
        "the attempt starts on the upgrade day",
        att[D0 + timedelta(days=12)].start == D0 + timedelta(days=10)
        and att[D0 + timedelta(days=12)].formation_since == D0 + timedelta(days=10)
        and att[D0 + timedelta(days=5)].start is None,
    )

    fail_vers = steps((0, "formation", 1))
    st, ch, att = walk(fail_vers, bad(0, 12) + good(13, 35), 35)
    gone = att[D0 + timedelta(days=13)]
    check(
        "formation that runs out of time flags the failure and changes nothing",
        gone.failed_on == D0 + timedelta(days=13)
        and att[D0 + timedelta(days=12)].failed_on is None
        and gone.deadline == D0 + timedelta(days=13)
        and stage_on(st, 13) == "formation"
        and not ch[1:],
        str(ch),
    )
    check(
        "a failed attempt stops the automatic moves", stage_on(st, 35) == "formation" and not any(c["auto"] for c in ch)
    )
    patient = steps((0, "formation", 1))
    patient[0]["spec"] = {**SPEC, "stage_set": True, "stabilization": {"formation_days": 40}}
    _, ch_patient, _ = walk(patient, bad(0, 12) + good(13, 35), 35)
    check(
        "with a longer formation window the same days move on",
        any(c["auto"] and c["to"] == "stabilization" for c in ch_patient),
        str(ch_patient),
    )
    retry = steps((0, "formation", 1), (20, "formation", 1))
    st, ch, att = walk(retry, bad(0, 19) + good(20, 40), 40)
    check(
        "a new by-hand version restarts the window and the moves",
        att[D0 + timedelta(days=19)].failed_on == D0 + timedelta(days=13)
        and att[D0 + timedelta(days=20)].failed_on is None
        and att[D0 + timedelta(days=20)].formation_since == D0 + timedelta(days=20)
        and att[D0 + timedelta(days=21)].deadline == D0 + timedelta(days=33)
        and stage_on(st, 28) == "formation"
        and stage_on(st, 29) == "stabilization",
        str([(c["date"].isoformat(), c["to"]) for c in ch]),
    )

    fall_back = steps((0, "integrated", 1), (10, "formation", 2), (25, "integrated", 1))
    st, ch, att = walk(fall_back, good(0, 9) + bad(10, 27), 27)
    check(
        "a failed harder level leaves the rank and the stage untouched",
        att[D0 + timedelta(days=23)].failed_on == D0 + timedelta(days=23)
        and stage_on(st, 24) == "formation"
        and all(credit_on(st, n) == 1 for n in range(10, 28))
        and rank_on(st, 24) == 1,
    )
    check(
        "after the fallback the habit is integrated and the harder level's fails do not drop it",
        stage_on(st, 25) == "integrated"
        and stage_on(st, 27) == "integrated"
        and not any(c["auto"] and c["date"] >= D0 + timedelta(days=25) for c in ch)
        and att[D0 + timedelta(days=27)].start == D0 + timedelta(days=25),
        str([(c["date"].isoformat(), c["to"], c["auto"]) for c in ch]),
    )

    dropped = steps((0, "integrated", 1), (10, "stabilization", 1, False))
    check(
        "a level-1 habit that falls out of integration loses its credit and the rank",
        credit_on(dropped, 9) == 1
        and credit_on(dropped, 10) == 0
        and rank_on(dropped, 9) == 1
        and rank_on(dropped, 10) == 0,
    )
    hard = steps((0, "integrated", 3), (10, "stabilization", 3, False))
    check(
        "a level-3 habit that falls out of integration keeps the credit of the level below",
        credit_on(hard, 9) == 3 and credit_on(hard, 10) == 2,
    )
    check(
        "a habit created on rung 2 has no credit until it integrates",
        credit_on(steps((0, "formation", 2)), 5) == 0
        and credit_on(steps((0, "stabilization", 2)), 5) == 0
        and credit_on(steps((0, "formation", 2), (5, "integrated", 2)), 5) == 2,
    )

    def state(credit_: int, stage_: str, level: int = 1, held: int = 5) -> cv.HabitRankState:
        return cv.HabitRankState(1, "h", stage_, credit_, held if credit_ else 0, level)

    star = {"by_level": {"1": 1, "2": 1, "3": 1}}
    check(
        "a level-3 credit counts for 1+, 2+ and 3+ but not 4+",
        cv._rank_met(star, [state(3, "integrated", 3)])
        and not cv._rank_met({"by_level": {"4": 1}}, [state(3, "integrated", 3)]),
    )
    check(
        "a credited habit in a harder attempt counts for stabilizing and for the rank",
        cv._rank_met({"stabilizing": 2}, [state(2, "formation", 3), state(0, "stabilization", 1)])
        and not cv._rank_met({"stabilizing": 2}, [state(0, "formation", 3), state(0, "stabilization", 1)])
        and cv._rank_met({"active": True}, [state(1, "planned", 1)]),
    )
    check(
        "a hold counts on days with a credit, whatever the attempt",
        cv._rank_met({"by_level": {"1": 1}, "durable": [1, 10]}, [state(1, "formation", 2, held=12)])
        and not cv._rank_met({"by_level": {"1": 1}, "durable": [1, 10]}, [state(1, "formation", 2, held=8)]),
    )
    check("integrated still means level 1", cv.by_level({"integrated": 3}) == {1: 3})

    check(
        "validate_ranks keeps by_level with string keys",
        cv.validate_ranks([{"name": "A", "req": {"by_level": {"1": 2, 3: 1}}}])[0]["req"]["by_level"]
        == {"1": 2, "3": 1},
    )
    check(
        "validate_ranks refuses a bad by_level",
        all(
            refused([{"name": "A", "req": {"by_level": bad_}}])
            for bad_ in (
                [],
                {"0": 1},
                {"101": 1},
                {"x": 1},
                {"1": -1},
                {"1": 1.5},
                {"1": "2"},
                {"1": 100001},
                {1: 1, "1": 2},
                {2.5: 1},
            )
        ),
    )
    check("min_level is gone from the rank requirements", refused([{"name": "A", "req": {"min_level": 2}}]))
    check(
        "the default ranks follow the table",
        [r["req"] for r in cv.DEFAULT_RANKS[4:]]
        == [
            {"by_level": {"1": 1}},
            {"by_level": {"1": 2}},
            {"by_level": {"1": 4}},
            {"by_level": {"1": 8, "2": 1}},
            {"by_level": {"1": 16, "2": 2, "3": 1}},
            {"by_level": {"1": 25, "2": 4, "3": 2, "4": 1}},
            {"by_level": {"2": 8, "3": 4, "4": 2, "5": 1}},
            {"by_level": {"3": 8, "4": 4, "5": 2}},
            {"by_level": {"4": 8, "5": 4}},
            {"by_level": {"5": 8}},
        ]
        and all(r.get("confirmed") for r in cv.DEFAULT_RANKS)
        and cv.validate_ranks(cv.DEFAULT_RANKS) == cv.DEFAULT_RANKS,
    )
    check(
        "the default requirement texts name only the integrated counts",
        cv.rank_requirement_text(cv.DEFAULT_RANKS[5]["req"]) == "інтегрованих звичок ≥ 2"
        and cv.rank_requirement_text(cv.DEFAULT_RANKS[7]["req"]) == "інтегрованих звичок: рівня 1+ ≥ 8, рівня 2+ ≥ 1",
    )
    check(
        "a requirement with one level reads as before",
        cv.rank_requirement_text({"by_level": {"1": 2}, "durable": [1, 30]})
        == "інтегрованих звичок ≥ 2, з них ≥ 1 утримуються ≥ 1 міс."
        and cv.rank_requirement_text({"integrated": 8, "durable": [4, 120]})
        == "інтегрованих звичок ≥ 8, з них ≥ 4 утримуються ≥ 4 міс.",
    )
    check(
        "a requirement with several levels names each one",
        cv.rank_requirement_text({"by_level": {"1": 8, "2": 1}, "durable": [4, 120]})
        == "інтегрованих звичок: рівня 1+ ≥ 8, рівня 2+ ≥ 1; ≥ 4 утримуються ≥ 4 міс."
        and cv.rank_requirement_text({"by_level": {"3": 8, "4": 4}})
        == "інтегрованих звичок: рівня 3+ ≥ 8, рівня 4+ ≥ 4",
        cv.rank_requirement_text({"by_level": {"1": 8, "2": 1}, "durable": [4, 120]}),
    )
    partial = cv.rank_progress(
        {"by_level": {"1": 2, "2": 2}},
        [
            cv.HabitRankState(1, "a", "stabilization", level=1),
            cv.HabitRankState(2, "b", "stabilization", level=2),
            cv.HabitRankState(3, "c", "integrated", credit=1, held_days=3, level=1),
        ],
        {1: 1.0, 2: 0.5},
    )
    check(
        "progress has one part per level; only habits at the level are one stage short",
        [p["label"] for p in partial] == ["Інтегровані звички", "Інтегровані звички рівня 2+"]
        and partial[0]["have"] == 1
        and abs(partial[0]["fraction"] - 1.0) < 1e-9
        and partial[1]["have"] == 0
        and abs(partial[1]["fraction"] - 0.25) < 1e-9,
        str(partial),
    )
    report = cv.compute_rank({1: steps((0, "integrated", 2))}, D0 + timedelta(days=1))
    check(
        "rank habits carry the level, the credit and the counted flag",
        report["habits"][0]["level"] == 2 and report["habits"][0]["credit"] == 2 and report["habits"][0]["counted"],
    )

    rewalk, _ = sleep_days(good(0, 18) + bad(19, 19) + bad(24, 26), D0 + timedelta(days=26))
    clipped_days, clipped_eps = cv.clip_attempt(
        rewalk, steps((0, "integrated", 1), (20, "integrated", 1)), D0 + timedelta(days=20)
    )
    check(
        "deviations inside an attempt are found again from its first day",
        [e.start for e in clipped_eps] == [D0 + timedelta(days=24)]
        and clipped_days[0].date == D0 + timedelta(days=20)
        and cv.recommendation({**SPEC, "stage": "integrated"}, clipped_days, clipped_eps, D0 + timedelta(days=33))["to"]
        == "stabilization",
        str([e.start for e in clipped_eps]),
    )
    ready_days, _ = sleep_days(good(0, 12), D0 + timedelta(days=12))
    open_ = cv.stage_progress(SPEC, ready_days, [], D0 + timedelta(days=12))
    shut = cv.stage_progress(SPEC, ready_days, [], D0 + timedelta(days=12), failed=True)
    check(
        "a failed attempt is never fully ready and says why",
        open_["readiness"] == 1.0
        and shut["readiness"] == 0.99
        and shut["blockers"][0] == "Формування провалено — потрібне рішення",
        str(shut),
    )
    twice = cv.rank_progress(
        {"stabilizing": 3},
        [
            cv.HabitRankState(1, "a", "formation", credit=2, level=3),
            cv.HabitRankState(2, "b", "formation"),
        ],
        {1: 1.0, 2: 0.5},
    )
    check(
        "a credited habit in formation is not counted twice for stabilizing",
        abs(twice[0]["fraction"] - 0.5) < 1e-9 and twice[0]["have"] == 1,
        str(twice),
    )

    def refuses_formation(value) -> bool:
        try:
            cv.validate_spec("sleep", {**SPEC, "stabilization": {"formation_days": value}})
        except cv.PassportError:
            return True
        return False

    check(
        "formation_days is an integer from 1 to 365",
        all(refuses_formation(v) for v in (0, 366, 1.5, "7", True))
        and not any(refuses_formation(v) for v in (1, 7, 365, None)),
    )
    check(
        "formation_days defaults to the stabilization window",
        cv.formation_days(SPEC) == 14
        and cv.formation_days({"stabilization": {"window_days": 20}}) == 20
        and cv.formation_days({"stabilization": {"formation_days": 5}}) == 5,
    )
    short = [cv.Day(D0 + timedelta(i), "success" if i < 2 else "fail") for i in range(6)]
    kept = {**SPEC, "stage": "integrated"}
    check(
        "maintenance judges the success rate only from 7 observed days",
        cv.DEFAULT_MAINTENANCE["min_observed_days"] == 7
        and cv.recommendation(kept, short, [], D0 + timedelta(days=5)) is None
        and (
            cv.recommendation({**kept, "maintenance": {"min_observed_days": 0}}, short, [], D0 + timedelta(days=5))
            or {}
        ).get("to")
        == "stabilization",
    )

    print("\n[4a2] Levels by streak")

    rungs_q = [{"name": "Start"}, {"name": "Week", "streak_days": 7}, {"streak_days": 15}]
    quit_ladder = {"name": "Quit", "stage": "formation", "start_date": D0.isoformat(), "level": {}, "levels": rungs_q}

    def qwalk(marks, last, spec=None):
        """A quit habit with the streak ladder: staged versions, the attempt per day and the level log."""
        vers = [{"id": 1, "effective_from": D0, "spec": {**(spec or quit_ladder), "stage_set": True, "current_level": 1}}]
        until = D0 + timedelta(days=last)
        marked = {D0 + timedelta(days=n): {"status": "fail", "reason": ""} for n in marks}
        days_ = cv.build_days("quit", vers, {}, marked, [], until)
        attempts: dict = {}
        log: list = []
        staged_, changes_ = cv.staged_versions(vers, days_, until, attempts, log)
        return staged_, changes_, attempts, log

    def level_on(staged_, on: int) -> int:
        return cv.current_level_number(cv.spec_for(staged_, D0 + timedelta(days=on)))

    st, ch, att, log = qwalk([], 8)
    check(
        "a streak raises the level by itself on the day it is reached",
        level_on(st, 5) == 1 and level_on(st, 6) == 2 and stage_on(st, 6) == "formation",
        str(log),
    )
    check(
        "the automatic level starts a new attempt in formation",
        att[D0 + timedelta(days=6)].start == D0 + timedelta(days=6)
        and att[D0 + timedelta(days=6)].formation_since == D0 + timedelta(days=6)
        and att[D0 + timedelta(days=6)].level == 2
        and att[D0 + timedelta(days=5)].start is None,
    )
    check(
        "the level log marks the automatic step",
        log
        == [
            {
                "date": (D0 + timedelta(days=6)).isoformat(),
                "from": 1,
                "to": 2,
                "reason": "Серія без зриву 7 дн. — рівень 2",
                "author": "auto",
                "auto": True,
            }
        ],
        str(log),
    )
    st_i, ch_i, _, _ = qwalk([], 8, {**quit_ladder, "stage": "integrated"})
    check(
        "from integration the automatic level puts the habit in formation",
        stage_on(st_i, 5) == "integrated" and stage_on(st_i, 6) == "formation"
        and any(c["auto"] and c["from"] == "integrated" and c["to"] == "formation" for c in ch_i),
        str(ch_i),
    )

    st, ch, att, log = qwalk([10], 30)
    check(
        "a relapse keeps the level and starts the streak over",
        level_on(st, 10) == 2 and level_on(st, 12) == 2 and att[D0 + timedelta(days=12)].streak == 2,
    )
    check(
        "the next level needs a new streak of its own length",
        level_on(st, 24) == 2 and level_on(st, 25) == 3 and [c["to"] for c in log] == [2, 3],
        str(log),
    )

    st, ch, att, log = qwalk([], 20, {**quit_ladder, "stabilization": {"formation_days": 3}})
    check(
        "a failed attempt stops the streak from raising the level",
        att[D0 + timedelta(days=2)].failed_on == D0 + timedelta(days=2) and level_on(st, 20) == 1 and not log,
        str(log),
    )

    manual = [
        {"id": 1, "effective_from": D0, "spec": {**quit_ladder, "stage_set": True, "current_level": 2}},
        {"id": 2, "effective_from": D0 + timedelta(days=10), "spec": {**quit_ladder, "stage_set": False, "current_level": 1, "level_set": {"from": 2, "to": 1}}},
    ]
    mdays = cv.build_days("quit", manual, {}, {}, [], D0 + timedelta(days=20))
    mlog: list = []
    mst, _ = cv.staged_versions(manual, mdays, D0 + timedelta(days=20), None, mlog)
    check(
        "a level moved down by hand is earned again from that day",
        level_on(mst, 10) == 1 and level_on(mst, 15) == 1 and level_on(mst, 16) == 2
        and [(c["auto"], c["to"]) for c in mlog] == [(False, 1), (True, 2)],
        str(mlog),
    )
    derived_edit = manual + [
        {"id": 3, "effective_from": D0 + timedelta(days=19), "spec": {**quit_ladder, "stage_set": False, "current_level": 2, "level_set": False}}
    ]
    elog: list = []
    eatt: dict = {}
    cv.staged_versions(derived_edit, mdays, D0 + timedelta(days=20), eatt, elog)
    check(
        "an edit that stores the derived level is not a level change",
        eatt[D0 + timedelta(days=20)].start == D0 + timedelta(days=16) and [c["to"] for c in elog] == [1, 2],
        str(elog),
    )

    pending_streak = {**quit_ladder, "stage": "planned", "start_date": (D0 + timedelta(days=10)).isoformat()}
    pst, _, patt, _ = qwalk([], 22, pending_streak)
    check(
        "days before the start of a planned habit do not count towards the streak",
        patt[D0 + timedelta(days=10)].streak == 0 and level_on(pst, 16) == 1 and level_on(pst, 17) == 2,
        str([(n, patt[D0 + timedelta(days=n)].streak) for n in (9, 10, 11, 16, 17)]),
    )

    def walk_levels(*stored_specs):
        vers_ = [
            {"id": i + 1, "effective_from": D0 + timedelta(days=on), "spec": {**quit_ladder, "stage_set": False, **extra}}
            for i, (on, extra) in enumerate(stored_specs)
        ]
        until = D0 + timedelta(days=5)
        days_ = cv.build_days("quit", vers_, {}, {}, [], until)
        att_, log_ = {}, []
        st_, _ = cv.staged_versions(vers_, days_, until, att_, log_)
        return st_, att_, log_

    st_old, att_old, log_old = walk_levels((0, {"current_level": 1}), (3, {"current_level": 2}))
    check(
        "an old version without the mark moves the level when its stored level differs",
        level_on(st_old, 3) == 2 and att_old[D0 + timedelta(days=4)].start == D0 + timedelta(days=3)
        and [(c["from"], c["to"], c["auto"]) for c in log_old] == [(1, 2, False)],
        str(log_old),
    )
    st_off, att_off, log_off = walk_levels((0, {"current_level": 1}), (3, {"current_level": 2, "level_set": False}))
    check(
        "a version marked level_set false never moves the level",
        level_on(st_off, 3) == 1 and att_off[D0 + timedelta(days=4)].start is None and not log_off,
        str(log_off),
    )
    st_mv, _att_mv, log_mv = walk_levels((0, {"current_level": 1}), (3, {"current_level": 2, "level_set": {"from": 1, "to": 2}}))
    st_miss, att_miss, log_miss = walk_levels(
        (0, {"current_level": 1}), (3, {"current_level": 2, "level_set": {"from": 2, "to": 3}})
    )
    check(
        "a level move holds only from the level it was made from; otherwise the derived level stays and a new attempt begins",
        level_on(st_mv, 3) == 2
        and level_on(st_miss, 3) == 1
        and not log_miss
        and att_miss[D0 + timedelta(days=4)].start == D0 + timedelta(days=3),
        str((log_mv, log_miss)),
    )

    ladder_q = cv.build_ladder("quit", {**quit_ladder, "current_level": 1}, "formation", "", 5)
    check(
        "the ladder shows the streak rungs, the streak and the next goal",
        [x["requirement"] for x in ladder_q["levels"]] == ["без зриву", "7 дн. без зриву поспіль", "15 дн. без зриву поспіль"]
        and [x["name"] for x in ladder_q["levels"]] == ["Start", "Week", None]
        and [x["streak_days"] for x in ladder_q["levels"]] == [None, 7, 15]
        and ladder_q["auto"] is True
        and ladder_q["streak"] == 5
        and ladder_q["next_streak"] == 7
        and not ladder_q["can_upgrade"]
        and ladder_q["upgrade_blocker"] == "Рівень підвищиться сам після серії 7 дн. без зриву",
        str(ladder_q),
    )
    top = cv.build_ladder("quit", {**quit_ladder, "current_level": 3}, "formation", "", 20)
    check("the last rung has no automatic goal", top["auto"] is None and top["next_streak"] is None and top["streak"] == 20)

    def bad_rungs(kind, rungs) -> bool:
        base = {**SPEC, "levels": rungs}
        try:
            cv.validate_spec(kind, base)
        except cv.PassportError:
            return True
        return False

    lvl = {"wake_by": "08:00"}
    check(
        "streak_days is an integer from 1 to 36500 that grows along the ladder",
        all(bad_rungs("quit", [{"name": "a"}, {"streak_days": v}]) for v in (0, 36501, 1.5, 7.0, "7", True))
        and bad_rungs("quit", [{"streak_days": 7}, {"streak_days": 7}])
        and bad_rungs("quit", [{"streak_days": 30}, {"streak_days": 7}])
        and not bad_rungs("quit", [{"name": "a"}, {"streak_days": 7}, {"streak_days": 36500}]),
    )
    check(
        "streak_days belongs to quit habits only; any other rung needs its requirement",
        all(bad_rungs(kind, [{"level": lvl}, {"level": lvl, "streak_days": 7}]) for kind in ("sleep", "build", "boolean"))
        and not bad_rungs("quit", [{"name": "a"}, {"streak_days": 7}])
        and bad_rungs("sleep", [{"level": lvl}, {}])
        and bad_rungs("build", [{}]),
    )

    print("\n[4a3] Pause")

    def pvers(spec=None, pause=(3, 9), later=()):
        """A quit habit paused from day pause[0] up to (not including) day pause[1]; ``later`` adds versions."""
        base = {**(spec or quit_ladder), "current_level": 1, "level_set": False, "stage_set": False}
        out = [{"id": 1, "effective_from": D0, "spec": {**base, "stage_set": True, "paused": False}}]
        out.append({"id": 2, "effective_from": D0 + timedelta(days=pause[0]), "spec": {**base, "paused": True}})
        out.append(
            {"id": 3, "effective_from": D0 + timedelta(days=pause[1]), "spec": {**base, "paused": False}}
        )
        return out + list(later)

    def pwalk(vers, last, marks=()):
        until = D0 + timedelta(days=last)
        marked = {D0 + timedelta(days=n): {"status": "fail", "reason": ""} for n in marks}
        days_ = cv.build_days("quit", vers, {}, marked, [], until)
        att_, log_ = {}, []
        st_, ch_ = cv.staged_versions(vers, days_, until, att_, log_)
        return days_, st_, ch_, att_, log_

    pdays, *_rest = pwalk(pvers(), 12, marks=[7])
    by_day = {d_.date: d_ for d_ in pdays}
    check(
        "paused days are not judged, but a day mark still wins",
        all(by_day[D0 + timedelta(days=n)].status == "no_data" for n in (3, 4, 5, 6, 8))
        and by_day[D0 + timedelta(days=4)].detail == "пауза"
        and by_day[D0 + timedelta(days=7)].status == "fail"
        and by_day[D0 + timedelta(days=2)].status == "success"
        and by_day[D0 + timedelta(days=10)].status == "success",
        str([(d_.date.day, d_.status) for d_ in pdays]),
    )
    short = {**quit_ladder, "stabilization": {"formation_days": 3}}
    _, fst, _, fatt, _ = pwalk(pvers(short, pause=(1, 10)), 14)
    check(
        "formation does not run out while paused and its window restarts from the resume",
        all(fatt[D0 + timedelta(days=n)].failed_on is None for n in range(12))
        and fatt[D0 + timedelta(days=10)].formation_since == D0 + timedelta(days=10)
        and fatt[D0 + timedelta(days=10)].start == D0 + timedelta(days=10)
        and fatt[D0 + timedelta(days=12)].failed_on == D0 + timedelta(days=12)
        and stage_on(fst, 5) == "formation",
    )
    flat_quit = {k: v for k, v in quit_ladder.items() if k != "levels"}
    _, mst, mch, matt2, _ = pwalk(pvers(flat_quit, pause=(3, 20)), 30)
    check(
        "nothing moves on its own while paused; a resume begins a new attempt on the same stage",
        stage_on(mst, 15) == "formation"
        and stage_on(mst, 28) == "formation"
        and stage_on(mst, 29) == "stabilization"
        and matt2[D0 + timedelta(days=20)].start == D0 + timedelta(days=20)
        and not any(D0 + timedelta(days=3) <= c["date"] < D0 + timedelta(days=20) for c in mch),
        str([(c["date"].isoformat(), c["to"]) for c in mch]),
    )
    _, sst, _, satt, slog = pwalk(pvers(pause=(3, 9)), 20)
    check(
        "a pause resets the quit streak and no level comes while paused",
        satt[D0 + timedelta(days=8)].streak == 0
        and level_on(sst, 6) == 1
        and level_on(sst, 14) == 1
        and level_on(sst, 15) == 2
        and [c["to"] for c in slog] == [2],
        str(slog),
    )

    def with_pause(vers_, until_day):
        return [
            {**v, "spec": {**v["spec"], "name": "h", "stage": "integrated"}} for v in vers_ if v["effective_from"] <= D0 + timedelta(days=until_day)
        ]

    plain_ranks = [
        {"name": "-", "req": {}},
        {"name": "active", "req": {"active": True}},
        {"name": "stabilizing", "req": {"stabilizing": 1}},
        {"name": "level 1", "req": {"by_level": {"1": 1}}},
    ]
    pr = with_pause(pvers(), 12)
    pr[0]["spec"]["current_level"] = 1
    states = cv.simulate_stages(1, pr, D0 + timedelta(days=12))
    check(
        "a paused habit counts for no rank condition on its paused days; after the resume it counts again",
        cv.rank_index(plain_ranks, [states[D0 + timedelta(days=2)]]) == 3
        and cv.rank_index(plain_ranks, [states[D0 + timedelta(days=5)]]) == 0
        and states[D0 + timedelta(days=5)].paused
        and not states[D0 + timedelta(days=5)].counted
        and states[D0 + timedelta(days=5)].credit == 1  # kept, hidden by the rank functions
        and cv.rank_index(plain_ranks, [states[D0 + timedelta(days=10)]]) == 3
        and states[D0 + timedelta(days=10)].credit == 1,
    )
    report_p = cv.compute_rank({1: pr}, D0 + timedelta(days=5), plain_ranks)
    check(
        "the rank history and the habit entry show the pause",
        report_p["index"] == 0 and report_p["habits"][0]["paused"] is True and report_p["habits"][0]["credit"] == 0,
        str(report_p["habits"]),
    )

    # A pause that covers no whole day changes nothing; a failed attempt stays failed through a pause.
    quick = pvers(short, pause=(5, 5))
    *_, qatt, _ = pwalk(quick, 8)
    check(
        "a pause that did not cover a whole day begins no attempt",
        qatt[D0 + timedelta(days=5)].start is None and qatt[D0 + timedelta(days=6)].start is None,
    )
    *_, katt, _ = pwalk(pvers(short, pause=(6, 9)), 12)
    check(
        "a failed attempt stays failed through a pause and its resume",
        katt[D0 + timedelta(days=5)].failed_on == D0 + timedelta(days=2)
        and katt[D0 + timedelta(days=11)].failed_on == D0 + timedelta(days=2)
        and katt[D0 + timedelta(days=11)].start is None,
    )
    check(
        "a paused habit reports no deadline and no recommendation to move",
        cv.validate_spec("quit", {**quit_ladder, "paused": True}) is None,
    )
    try:
        cv.validate_spec("quit", {**quit_ladder, "paused": "false"})
        check("paused must be a bool", False)
    except cv.PassportError:
        check("paused must be a bool", True)
    held = with_pause(pvers(), 12)
    held[0]["spec"]["current_level"] = 2
    held[1]["spec"]["current_level"] = 2
    held[2]["spec"]["current_level"] = 2
    hs = cv.simulate_stages(1, held, D0 + timedelta(days=12))
    check(
        "the credit earned before a pause is kept through it",
        hs[D0 + timedelta(days=5)].credit == 2 and not hs[D0 + timedelta(days=5)].counted and hs[D0 + timedelta(days=10)].counted,
    )
    pending_days = [cv.Day(D0, "no_data", detail=cv.PAUSE_DETAIL), cv.Day(D0, "no_data")]
    stats_p = cv.combined_stats(
        [{"id": 1, "name": "a", "days": pending_days[:1]}, {"id": 2, "name": "b", "days": pending_days[1:]}], D0, D0
    )
    check("a paused habit is not pending today", stats_p["summary"]["today"]["pending"] == 1, str(stats_p["summary"]["today"]))

    print("\n[4b] Review regressions")
    dst = night(date(2026, 10, 25), "23:00", "07:00")  # clocks go back at 04:00 that night
    check("night across a DST switch counts elapsed hours", abs(dst.hours - 9) < 0.01, str(dst.hours))
    wake = datetime.combine(D0 + timedelta(1), cv.parse_hhmm("07:00"), TZ)
    typo = cv.Night(2, wake - timedelta(hours=20.5), wake)
    day = sleep_days([night(D0 + timedelta(1), "23:00", "07:00"), typo], D0 + timedelta(1))[0][-1]
    check(
        "a mistyped long entry does not hide the real night",
        day.status == "success" and abs(day.night.hours - 8) < 0.01,
        f"{day.status} {day.night.hours}",
    )

    quit_spec = {"name": "Quit", "stage": "formation", "start_date": D0.isoformat(), "level": {}}
    untracked = cv.build_days("quit", versions((D0, quit_spec)), {}, {}, [], D0 + timedelta(5), tracked=False)
    check(
        "quit habit without a tracker invents no successes",
        {d.status for d in untracked} == {"no_data"},
        str({d.status for d in untracked}),
    )
    window = cv.build_days("quit", versions((D0, quit_spec)), {}, {}, [], D0 + timedelta(3), today=D0 + timedelta(10))
    check("a past range ends on a closed day", window[-1].status == "success", window[-1].status)

    short, full = ("02:30", "07:30"), ("23:00", "07:00")
    pattern = [short, full, short, full, short, full, full]
    zigzag, zvers = sleep_days([night(D0 + timedelta(i), *pattern[i]) for i in range(7)], D0 + timedelta(6))
    episodes = cv.find_episodes(zigzag, zvers)
    check(
        "a zigzag deviation lasts until confirmed recovery",
        len(episodes) == 1 and episodes[0].elapsed(D0 + timedelta(6)) == 6,
        str([e.as_dict(D0) for e in episodes]),
    )
    strict = {**SPEC, "integration": {"window_days": 7, "min_observed_days": 1, "max_deviation_days": 3}}
    crit = {c["key"]: c for c in cv.integration_check(strict, zigzag, episodes, D0 + timedelta(6))["criteria"]}
    check(
        "long zigzag deviation fails the integration criterion",
        crit["long_deviation"]["status"] == "not_met" and crit["long_deviation"]["actual"] == 6,
        str(crit["long_deviation"]),
    )

    bad_specs = {
        "start_date": {**SPEC, "start_date": "yesterday"},
        "min_observed_days": {**SPEC, "integration": {"min_observed_days": "many"}},
        "priority": {**SPEC, "priority": "high"},
        "level type": {**SPEC, "level": "8h"},
        "min_amount": {**SPEC, "level": {"min_amount": "lots"}},
        "rules type": {**SPEC, "rules": [1]},
        "zero recovery term": {**SPEC, "rules": {"recovery_ok_days": 0}},
        "ancient start": {**SPEC, "start_date": "1900-01-01"},
    }
    for label, bad_spec in bad_specs.items():
        try:
            cv.validate_spec("sleep", bad_spec)
            check(f"invalid passport rejected: {label}", False)
        except cv.PassportError:
            check(f"invalid passport rejected: {label}", True)
    for label, ladder in {
        "integrated": [{"name": "A", "req": {"integrated": "abc"}}],
        "durable": [{"name": "A", "req": {"durable": [3]}}],
        "flag": [{"name": "A", "req": {"active": "yes"}}],
        "stabilizing count": [{"name": "A", "req": {"stabilizing": "two"}}],
    }.items():
        try:
            cv.validate_ranks(ladder)
            check(f"invalid rank ladder rejected: {label}", False)
        except cv.PassportError:
            check(f"invalid rank ladder rejected: {label}", True)
    check(
        "stabilizing accepts a count",
        cv.validate_ranks([{"name": "A", "req": {"stabilizing": 2}}])[0]["req"] == {"stabilizing": 2},
    )
    check("rank ladder gets req filled in", cv.validate_ranks([{"name": "A"}]) == [{"name": "A", "req": {}}])

    print("\n[4c] Tolerance band and all habits together")
    tolerant = {
        **SPEC,
        "level": {"wake_by": "08:00", "min_sleep_h": 7.5, "max_sleep_h": 9.5},
        "tolerance": {"wake_by": "08:00", "min_sleep_h": 6.5, "max_sleep_h": 10.5},
        "minimum": {"wake_by": "09:00", "min_sleep_h": 6.5, "max_sleep_h": 10.5},
    }
    cv.validate_spec("sleep", tolerant)
    tv = versions((D0, tolerant))
    short = sleep_days([night(d, "01:00", "08:00")], d, vers=tv)[0][-1]
    check(
        "7 h inside the tolerance counts as success with a warning",
        (short.status, short.met, bool(short.warning)) == ("success", True, True),
        f"{short.status} {short.warning!r}",
    )
    check("warning names what happened", short.warning.startswith("підйом 08:00, 7 год · ціль") and "· допуск " in short.warning, short.warning)
    check(
        "warning travels with the day",
        short.as_dict()["warning"] == short.warning and short.as_dict()["status"] == "success",
    )
    long = sleep_days([night(d, "21:30", "07:30")], d, vers=tv)[0][-1]
    check("10 h is still allowed with a warning", long.status == "success" and long.warning, long.status)
    on_target = sleep_days([night(d, "23:00", "07:30")], d, vers=tv)[0][-1]
    check("target night has no warning", on_target.status == "success" and not on_target.warning)
    too_short = sleep_days([night(d, "02:00", "08:00")], d, vers=tv)[0][-1]
    check("6 h is below the tolerance and the minimum", too_short.status == "fail", too_short.status)
    late = sleep_days([night(d, "00:00", "08:40")], d, vers=tv)[0][-1]
    check("late wake inside the minimum stays minimum", (late.status, late.warning) == ("minimum", ""), late.status)
    check(
        "rates count warnings without leaving success",
        cv.rate([short, on_target], 7, d)["warnings"] == 1 and cv.rate([short], 7, d)["success_rate"] == 1,
    )

    work = {
        "name": "Work",
        "stage": "formation",
        "start_date": D0.isoformat(),
        "level": {"done_by": "18:00"},
        "tolerance": {"done_by": "19:00"},
    }
    cv.validate_spec("boolean", work)
    check("boolean deadline text", cv.level_text("boolean", work["level"]) == "≤ 18:00")
    check("tolerance defined only with a deadline", not cv.tolerance_defined("boolean", {}))

    def done_at(clock: str) -> cv.Day:
        hour, minute, *rest = (int(part) for part in clock.split(":"))
        obs = cv.Observation(
            amount=1,
            events=1,
            first_at=datetime.min.time().replace(hour=hour, minute=minute, second=rest[0] if rest else 0),
        )
        return cv.build_days("boolean", versions((D0, work)), {d: obs}, {}, [], d)[-1]

    results = {clock: done_at(clock) for clock in ("17:55", "18:00:40", "18:30", "19:00:59", "19:01")}
    check(
        "boolean deadline and tolerance by the minute",
        [(r.status, bool(r.warning)) for r in results.values()]
        == [("success", False), ("success", False), ("success", True), ("success", True), ("fail", False)],
        str([(c, r.status, r.warning) for c, r in results.items()]),
    )
    check("boolean warning names the time", results["18:30"].warning == "18:30 · ціль ≤ 18:00 · допуск ≤ 19:00", results["18:30"].warning)
    check(
        "a boolean day gives the time it was done",
        results["18:00:40"].as_dict()["first_at"] == "18:00",
        str(results["18:00:40"].as_dict()),
    )
    try:
        cv.validate_spec("boolean", {**work, "tolerance": {"done_by": "19h"}})
        check("bad deadline rejected", False)
    except cv.PassportError:
        check("bad deadline rejected", True)

    sleep_hist = sleep_days(
        [night(D0 + timedelta(days=i), "23:00", "07:00") for i in (0, 1, 3)]
        + [night(D0 + timedelta(days=2), "04:00", "11:30")],
        D0 + timedelta(days=4),
    )[0]
    work_hist = cv.build_days(
        "boolean",
        versions((D0, work)),
        {D0 + timedelta(days=i): cv.Observation(amount=1, events=1) for i in (0, 1, 2)},
        {},
        [],
        D0 + timedelta(days=4),
    )
    combined = cv.combined_stats(
        [{"id": 1, "name": "Sleep", "days": sleep_hist}, {"id": 2, "name": "Work", "days": work_hist}],
        D0 + timedelta(days=1),
        D0 + timedelta(days=4),
    )
    check("series cover the window", [len(h["series"]) for h in combined["habits"]] == [4, 4])
    check(
        "habit metadata passes through", combined["habits"][1]["name"] == "Work" and "days" not in combined["habits"][1]
    )
    day3 = combined["daily"][1]  # D0+2: sleep failed, work done
    check(
        "daily totals across habits",
        (day3["judged"], day3["counts"]["fail"], day3["success_rate"]) == (2, 1, 0.5),
        str(day3),
    )
    last = combined["daily"][-1]  # D0+4: nothing recorded yet
    check("an open day without data is not a failure", last["judged"] == 0 and last["success_rate"] is None)
    first_roll = combined["habits"][0]["series"][0]["rolling"]
    check("rolling share looks back before the window", first_roll == 1.0, str(first_roll))
    summary = combined["summary"]
    check(
        "clean streak counts days without a failure",
        (summary["clean_streak"], summary["best_clean_streak"]) == (1, 2),
        f"{summary['clean_streak']} {summary['best_clean_streak']}",
    )
    check("7-day totals add every habit", summary["rates"]["7"]["judged"] == 7, str(summary["rates"]["7"]))
    check("today's pending habits", summary["today"]["pending"] == 2, str(summary["today"]))
    empty = cv.combined_stats([], D0, D0)
    check("no habits: empty statistics", empty["summary"]["clean_streak"] == 0 and empty["daily"][0]["habits"] == 0)

    print("\n[4d] Levels, bed_by and demotion")
    rung_a = {"name": "Base", "level": {"bed_by": "23:30", "wake_by": "08:00", "min_sleep_h": 7}}
    rung_b = {"level": {"bed_by": "23:00", "wake_by": "07:30", "min_sleep_h": 7}, "minimum": {"wake_by": "09:00"}}
    laddered = {**SPEC, "levels": [rung_a, rung_b], "current_level": 2}
    cv.validate_spec("sleep", laddered)
    cv.validate_spec("sleep", {**SPEC, "levels": [rung_a]})

    def refused(label, patch):
        try:
            cv.validate_spec("sleep", {**SPEC, **patch})
            check(label, False)
        except cv.PassportError as exc:
            check(label, True, str(exc))

    refused("an empty ladder is refused", {"levels": []})
    refused("a ladder must be a list", {"levels": {"level": {}}})
    refused("a rung must be an object", {"levels": [rung_a, "x"]})
    refused("a rung level is checked", {"levels": [{"level": {"bed_by": "late"}}]})
    refused("a rung minimum is checked", {"levels": [{"minimum": {"min_sleep_h": -1}}]})
    refused("a rung name must be text", {"levels": [{"name": 3}]})
    refused("current_level above the ladder is refused", {"levels": [rung_a], "current_level": 2})
    refused("current_level 0 is refused", {"levels": [rung_a], "current_level": 0})
    refused("current_level must be an integer", {"levels": [rung_a], "current_level": 1.5})
    refused("current_level needs a ladder", {"current_level": 1})
    refused("drop_rate above 1 is refused", {"stabilization": {"drop_rate": 1.5}})
    refused("drop_rate of 0 is refused", {"stabilization": {"drop_rate": 0}})
    refused("drop_rate above the promotion threshold is refused", {"stabilization": {"drop_rate": 0.8}})
    refused("a rung needs a requirement", {"levels": [{"name": "x"}]})
    refused("a sleep rung needs a defined requirement", {"levels": [{"level": {}}]})
    cv.validate_spec("sleep", {**SPEC, "stabilization": {"min_success_rate": 0.4}})
    check("a low promotion threshold still validates without drop_rate", True)

    bed = {**SPEC, "level": {"bed_by": "00:00"}, "minimum": {}}
    bvers = versions((D0, bed))

    def bed_status(bed_time: str, spec_vers=bvers, seconds: int = 0) -> str:
        bt = cv.parse_hhmm(bed_time)
        bed_day = d - timedelta(days=1) if bt.hour >= 12 else d
        start = datetime.combine(bed_day, bt, TZ).replace(second=seconds)
        wake = datetime.combine(d, cv.parse_hhmm("10:15"), TZ)
        return sleep_days([cv.Night(1, start, wake)], d, vers=spec_vers)[0][-1].status

    check(
        "bed_by 00:00 includes 23:30 and 00:00, not 00:01",
        [bed_status(t) for t in ("23:30", "00:00", "00:01")] == ["success", "success", "fail"],
        str([bed_status(t) for t in ("23:30", "00:00", "00:01")]),
    )
    check("bed_by counts minutes: 00:00:40 still meets 00:00", bed_status("00:00", seconds=40) == "success")
    check("a morning bedtime is later than any evening one", bed_status("04:00") == "fail")
    check(
        "a sleep level with only bed_by is defined",
        cv.level_defined("sleep", {"bed_by": "23:30"}) and cv.tolerance_defined("sleep", {"bed_by": "23:30"}),
    )
    check(
        "level text puts the bedtime first",
        cv.level_text("sleep", {"bed_by": "00:00", "wake_by": "10:15", "min_sleep_h": 7, "max_sleep_h": 10})
        == "відбій ≤ 00:00, підйом ≤ 10:15, 7–10 год",
        cv.level_text("sleep", {"bed_by": "00:00", "wake_by": "10:15", "min_sleep_h": 7, "max_sleep_h": 10}),
    )
    soft = {**SPEC, "level": {"bed_by": "23:30"}, "tolerance": {"bed_by": "00:30"}, "minimum": {}}
    soft_day = bed_status("00:10", spec_vers=versions((D0, soft)))
    soft_full = sleep_days(
        [cv.Night(1, datetime.combine(d, cv.parse_hhmm("00:10"), TZ), datetime.combine(d, cv.parse_hhmm("08:00"), TZ))],
        d,
        vers=versions((D0, soft)),
    )[0][-1]
    check(
        "bedtime inside the tolerance is a success whose warning says when sleep began",
        soft_day == "success" and soft_full.warning.startswith("відбій 00:10, підйом 08:00"),
        soft_full.warning,
    )

    check(
        "a ladder-less habit has one rung and cannot be upgraded",
        cv.build_ladder("sleep", SPEC, "integrated")
        == {
            "current": 1,
            "count": 1,
            "levels": [
                {
                    "number": 1,
                    "name": None,
                    "streak_days": None,
                    "requirement": "підйом ≤ 08:00, ≥ 7 год",
                    "tolerance": None,
                    "minimum": "підйом ≤ 09:00, ≥ 5.5 год",
                    "current": True,
                }
            ],
            "can_upgrade": False,
            "upgrade_blocker": "Наступного рівня в паспорті немає",
            "can_downgrade": False,
            "auto": None,
            "streak": None,
            "next_streak": None,
        },
        str(cv.build_ladder("sleep", SPEC, "integrated")),
    )
    ladder = cv.build_ladder("sleep", {**laddered, "current_level": 1}, "stabilization")
    check(
        "the ladder explains why a habit cannot go up yet",
        ladder["upgrade_blocker"] == "Підвищити рівень можна лише інтегрованій звичці"
        and not ladder["can_upgrade"]
        and [x["current"] for x in ladder["levels"]] == [True, False]
        and ladder["levels"][0]["name"] == "Base"
        and cv.build_ladder("sleep", {**laddered, "current_level": 1}, "integrated")["can_upgrade"],
        str(ladder),
    )
    fall_nights = [night(D0 + timedelta(i), "23:00", "07:00") for i in range(10)]
    fall_nights += [night(D0 + timedelta(i), "04:00", "12:00") for i in range(10, 30)]
    fall_vers = versions((D0, SPEC))
    fall_days, _ = sleep_days(fall_nights, D0 + timedelta(days=29), vers=fall_vers)
    fall = [c for c in cv.staged_versions(fall_vers, fall_days, D0 + timedelta(days=29))[1] if c["auto"]]
    drop = next((c for c in fall if c["to"] == "formation"), None)
    check(
        "stabilization drops to formation when successes fall under the drop rate",
        bool(drop) and drop["from"] == "stabilization" and "поріг падіння 50%" in drop["reason"],
        str(fall),
    )
    steady = [
        night(D0 + timedelta(i), "23:00" if i % 10 < 7 else "04:00", "07:00" if i % 10 < 7 else "12:00")
        for i in range(60)
    ]
    steady_days, _ = sleep_days(steady, D0 + timedelta(days=59), vers=fall_vers)
    steady_moves = [
        (c["from"], c["to"]) for c in cv.staged_versions(fall_vers, steady_days, D0 + timedelta(days=59))[1]
    ]
    check(
        "a habit at the promotion threshold does not flip-flop",
        ("formation", "stabilization") in steady_moves and ("stabilization", "formation") not in steady_moves,
        str(steady_moves),
    )
    low = {**SPEC, "stage": "stabilization", "stabilization": {"min_success_rate": 0.4}}
    low_nights = [
        night(D0 + timedelta(i), "23:00" if i < 6 else "04:00", "07:00" if i < 6 else "12:00") for i in range(14)
    ]
    low_days, _ = sleep_days(low_nights, D0 + timedelta(days=13), vers=versions((D0, low)))
    check(
        "the drop never sits above the promotion threshold",
        cv.recommendation(low, low_days, [], D0 + timedelta(days=13)) is None,
        str(cv.recommendation(low, low_days, [], D0 + timedelta(days=13))),
    )
    keep = cv.stage_progress({**SPEC, "stage": "stabilization"}, fall_days[:12], [], D0 + timedelta(days=11))
    check(
        "stage progress still reads a stabilization that may drop", keep is not None and keep["target"] == "integrated"
    )

    print("\n[4e] Timers")
    check(
        "time units are known, others are not",
        (cv.minutes_per_unit("хв"), cv.minutes_per_unit(" Год "), cv.minutes_per_unit("pages")) == (1, 60, None),
    )
    check(
        "a timer's goal is the level of an accumulating habit in minutes",
        cv.timer_goal_minutes("build", {"level": {"min_amount": 2}}, "год") == 120
        and cv.timer_goal_minutes("build", {"level": {}}, "хв") is None
        and cv.timer_goal_minutes("boolean", {"level": {"min_amount": 5}}, "хв") is None
        and cv.timer_goal_minutes("build", {"level": {"min_amount": 5}}, "pages") is None,
    )
    run_start = datetime(2026, 11, 3, 10, 0, tzinfo=TZ)
    run_midnight = datetime(2026, 11, 4, 0, 0, tzinfo=TZ)
    check(
        "a run below the goal keeps going",
        cv.timer_run_end(run_start, run_start + timedelta(minutes=10), 30, run_midnight)
        == (run_start + timedelta(minutes=10), None),
    )
    check(
        "a run stops by itself at the goal",
        cv.timer_run_end(run_start, run_start + timedelta(hours=2), 30, run_midnight)
        == (run_start + timedelta(minutes=30), "goal"),
    )
    late_start = datetime(2026, 11, 3, 23, 40, tzinfo=TZ)
    check(
        "a run never spills into the next day",
        cv.timer_run_end(late_start, late_start + timedelta(hours=1), 30, run_midnight) == (run_midnight, "day"),
    )
    asked = run_start + timedelta(minutes=20)

    def at(minutes: float) -> datetime:
        return run_start + timedelta(minutes=minutes)

    check(
        "an unanswered presence check ends the run when it was asked",
        cv.timer_run_end(run_start, at(20 + cv.CHECK_ANSWER_MINUTES), 60, run_midnight, asked) == (asked, "check")
        and cv.timer_run_end(run_start, at(22), 60, run_midnight, asked) == (at(22), None),
    )
    check(
        "a goal reached while the check waits for its answer does not end the run yet",
        cv.timer_run_end(run_start, at(23), 21, run_midnight, asked) == (at(21), None)
        and cv.timer_run_end(run_start, at(40), 21, run_midnight, asked) == (asked, "check"),
    )
    late_check = run_midnight - timedelta(minutes=2)
    check(
        "a check still waiting at midnight ends the run when it was asked",
        cv.timer_run_end(late_start, run_midnight + timedelta(minutes=1), 60, run_midnight, late_check)
        == (late_check, "check"),
    )
    check(
        "the goal and midnight come before a later check",
        cv.timer_run_end(run_start, at(40), 15, run_midnight, asked) == (at(15), "goal")
        and cv.timer_run_end(late_start, late_start + timedelta(hours=1), 60, run_midnight, run_midnight)
        == (run_midnight, "day"),
    )

    print("\n[4e2] Day start and a habit created paused")
    from backend import time_utils as tu

    small_hours = datetime(2026, 12, 8, 2, 0, tzinfo=TZ)  # a Tuesday
    check(
        "before the day start a moment is still the day before",
        tu.day_of(small_hours, 5) == date(2026, 12, 7)
        and tu.day_of(small_hours.replace(hour=5), 5) == date(2026, 12, 8)
        and tu.day_of(small_hours, 0) == date(2026, 12, 8),
    )
    late_ctx = tu.PeriodContext(timezone_name="Europe/Kyiv", day_start_hour=5)
    day_begins = tu.period_start(small_hours, "day", late_ctx)
    check(
        "the period maths runs from the day start",
        tu.local_date_key(small_hours, late_ctx) == "2026-12-07"
        and day_begins == datetime(2026, 12, 7, 5, 0, tzinfo=TZ)
        and tu.shift_period(day_begins, "day", 1, late_ctx) == datetime(2026, 12, 8, 5, 0, tzinfo=TZ)
        and tu.periods_between(datetime(2026, 12, 7, 6, 0, tzinfo=TZ), small_hours, "day", late_ctx) == 0
        and tu.period_start(datetime(2026, 12, 7, 3, 0, tzinfo=TZ), "week", late_ctx)
        == datetime(2026, 11, 30, 5, 0, tzinfo=TZ),
        f"{day_begins}",
    )
    check(
        "a day start out of range or missing is midnight",
        tu.user_day_start_hour(type("U", (), {"day_start_hour": 9})()) == 0
        and tu.user_day_start_hour(type("U", (), {"day_start_hour": None})()) == 0
        and tu.user_day_start_hour(type("U", (), {"day_start_hour": 5})()) == 5,
    )
    gap_ctx = tu.PeriodContext(timezone_name="Europe/Kyiv", day_start_hour=3)  # 03:00 → 04:00 on 29.03.2026
    cursor = tu.period_start(datetime(2026, 3, 28, 12, 0, tzinfo=TZ), "day", gap_ctx)
    bounds = []
    for _ in range(4):
        bounds.append(cursor.astimezone(TZ))
        cursor = tu.add_period(cursor, "day", gap_ctx)
    check(
        "a day starting in the spring DST gap leaves the later days on the hour",
        [b.strftime("%d %H:%M") for b in bounds] == ["28 03:00", "29 04:00", "30 03:00", "31 03:00"]
        and [tu.local_date_key(b, gap_ctx) for b in bounds] == ["2026-03-28", "2026-03-29", "2026-03-30", "2026-03-31"],
        str([b.isoformat() for b in bounds]),
    )
    night_owl = {"done_by": "01:00"}
    check(
        "a deadline before the day start is in the small hours of the same day",
        cv._meets("boolean", cv.Observation(events=1, first_at=time(0, 30), first_late=True, day_start=5), night_owl, None)
        and not cv._meets(
            "boolean", cv.Observation(events=1, first_at=time(1, 30), first_late=True, day_start=5), night_owl, None
        )
        and cv._meets("boolean", cv.Observation(events=1, first_at=time(0, 30)), night_owl, None),
    )
    eve = versions((D0, {"name": "Eve", "stage": "formation", "level": {"done_by": "21:00"}}))
    morn = versions((D0, {"name": "Morn", "stage": "formation", "level": {"done_by": "09:00"}}))
    check(
        "with a later day start an evening habit still waits for the evening before, not two days back",
        cv.current_day("boolean", eve, date(2026, 12, 7), time(2, 0), 5) == date(2026, 12, 7)
        and cv.current_day("boolean", eve, date(2026, 12, 8), time(5, 30), 5) == date(2026, 12, 7)
        and cv.current_day("boolean", morn, date(2026, 12, 7), time(2, 0), 5) == date(2026, 12, 7),
    )

    held_spec = {"name": "Held", "stage": "formation", "start_date": D0.isoformat()}
    held_vers = versions((D0, {**held_spec, cv.PAUSED: True}), (D0 + timedelta(days=5), held_spec))
    held_days = cv.build_days("boolean", held_vers, {}, {}, [], D0 + timedelta(days=7))
    check(
        "a habit created paused starts on its first active day",
        [d.date for d in held_days][:1] == [D0 + timedelta(days=5)] and len(held_days) == 3,
        str([d.date for d in held_days]),
    )
    early_obs = {D0 + timedelta(days=2): cv.Observation(events=1, amount=1)}
    check(
        "a record made during that pause still shows",
        cv.build_days("boolean", held_vers, early_obs, {}, [], D0 + timedelta(days=7))[0].date == D0 + timedelta(days=2),
    )
    later_pause = versions((D0, held_spec), (D0 + timedelta(days=2), {**held_spec, cv.PAUSED: True}))
    check(
        "a pause after the start stays in the history",
        cv.build_days("boolean", later_pause, {}, {}, [], D0 + timedelta(days=4))[0].date == D0,
    )

    print("\n[4f] State maps")

    def arc(graph, src, dst):
        return next((t for t in graph["transitions"] if t["from"] == src and t["to"] == dst), None)

    def opened(graph):
        return [(t["from"], t["to"], e["label"]) for t in graph["transitions"] for e in t["events"] if e["open"]]

    five = [night(D0 + timedelta(i), "23:00", "07:00") for i in range(5)]
    map_today = D0 + timedelta(days=4)
    days, vers = sleep_days(five, map_today)
    found = cv.find_episodes(days, vers)
    single = cv.build_ladder("sleep", SPEC, "formation", "год")
    attempt = {"day": 5, "days": 14, "deadline": (D0 + timedelta(days=13)).isoformat(), "failed_on": None}
    forming = cv.stage_map(SPEC, days, found, map_today, single, attempt)
    settle, deadline = arc(forming, "formation", "stabilization"), arc(forming, "formation", "failed")
    check(
        "the stage map has five states and stands on formation with its day",
        [state["id"] for state in forming["states"]]
        == ["planned", "formation", "stabilization", "integrated", "failed"]
        and forming["current"] == "formation"
        and forming["detail"] == "день 5/14",
        str(forming["states"]),
    )
    check(
        "the move to stabilization reads the passport's thresholds and the attempt's values",
        settle["events"][0]
        == {
            "label": "закріплення",
            "condition": "за 14 дн.: оцінено ≥ 10 дн., ✅ ≥ 70%",
            "auto": True,
            "tone": "forward",
            "open": True,
            "now": "оцінено 5 дн., ✅ 100%",
            "progress": "50%",
        },
        str(settle),
    )
    check(
        "formation runs out of time into the failed state",
        deadline["events"][0]["condition"] == "14 дн. формування без закріплення"
        and deadline["events"][0]["now"] == "день 5/14, до 15.11"
        and deadline["events"][0]["tone"] == "back",
        str(deadline),
    )
    check(
        "only the moves out of the current state are open",
        sorted(opened(forming)) == [("formation", "failed", "термін"), ("formation", "stabilization", "закріплення")],
        str(opened(forming)),
    )
    check(
        "a single rung has no level move and a failure on level 1 asks for a new attempt",
        arc(forming, "integrated", "formation") is None
        and arc(forming, "failed", "formation")["events"][0]["label"] == "нова спроба"
        and arc(forming, "failed", "stabilization") is None,
    )
    custom = {
        **SPEC,
        "stabilization": {"window_days": 28, "min_observed_days": 3, "min_success_rate": 0.75, "drop_rate": 0.9},
        "integration": {
            "window_days": 56,
            "min_observed_days": 6,
            "min_success_rate": 0.75,
            "max_deviation_days": 21,
            "max_recovery_days": 14,
        },
        "maintenance": {"window_days": 56, "min_success_rate": 0.5, "max_deviation_days": 21, "min_observed_days": 4},
    }
    own = cv.stage_map(custom, days, found, map_today, single, {"failed_on": None})
    check(
        "every condition follows the passport's own thresholds",
        arc(own, "formation", "stabilization")["events"][0]["condition"] == "за 28 дн.: оцінено ≥ 3 дн., ✅ ≥ 75%"
        and arc(own, "formation", "failed")["events"][0]["condition"] == "28 дн. формування без закріплення"
        and arc(own, "stabilization", "integrated")["events"][0]["condition"]
        == "за 56 дн.: оцінено ≥ 6 дн., ✅ ≥ 75%, відхилення ≤ 21 дн., ❌ → ✅ ≤ 14 дн."
        and arc(own, "integrated", "stabilization")["events"][0]["condition"]
        == "відхилення > 21 дн. або за 56 дн. ✅ < 50% (оцінено ≥ 4 дн.)",
        json.dumps(own["transitions"], ensure_ascii=False)[:600],
    )
    check(
        "the drop never reads above the promotion threshold",
        arc(own, "stabilization", "formation")["events"][0]["condition"] == "за 28 дн.: оцінено ≥ 3 дн., ✅ < 75%",
    )
    failed_on = (D0 + timedelta(days=13)).isoformat()
    lost = cv.stage_map(SPEC, days, found, map_today, single, {"failed_on": failed_on})
    check(
        "a failed formation is its own state and waits for your decision",
        lost["current"] == "failed" and lost["detail"] == "з 15.11" and opened(lost) == [("failed", "formation", "нова спроба")],
        str(opened(lost)),
    )
    two_rungs = [{"level": {"done_by": "20:30"}}, {"level": {"done_by": "19:30"}}]
    upper = cv.build_ladder("boolean", {"levels": two_rungs, "current_level": 2}, "formation", "", None, True)
    lost_up = cv.stage_map(SPEC, days, found, map_today, upper, {"failed_on": failed_on})
    check(
        "above level 1 a failure falls back to the stabilization of the level below",
        arc(lost_up, "failed", "formation") is None
        and arc(lost_up, "failed", "stabilization")["events"][0]
        == {
            "label": "рівень ↓",
            "condition": "ваше рішення → Стабілізація рівня 1",
            "auto": False,
            "tone": "back",
            "open": True,
        },
        str(arc(lost_up, "failed", "stabilization")),
    )
    quit_spec = {"stage": "stabilization", "levels": [{"streak_days": 7}, {"streak_days": 14}, {"streak_days": 30}]}
    streaky = cv.build_ladder("quit", quit_spec, "stabilization", "", 3, False)
    by_streak = cv.stage_map(quit_spec, [], [], map_today, streaky, {"failed_on": None})
    back = arc(by_streak, "stabilization", "formation")
    check(
        "a streak rung returns any active stage to formation, on one arc with the drop",
        [e["label"] for e in back["events"]] == ["спад", "рівень ↑"]
        and back["events"][1]["condition"] == "серія 14 дн. без зриву → рівень 2"
        and back["events"][1]["progress"] == "3/14"
        and back["events"][1]["open"]
        and arc(by_streak, "formation", "formation") is not None
        and arc(by_streak, "integrated", "formation") is not None,
        str(back),
    )
    streak_levels = cv.level_map(streaky, "stabilization", False)
    check(
        "a level reached by a streak needs the streak of the rung above",
        arc(streak_levels, 1, 2)["events"][0]["label"] == "серія 14 дн."
        and arc(streak_levels, 1, 2)["events"][0]["progress"] == "3/14"
        and arc(streak_levels, 1, 2)["events"][0]["open"]
        and arc(streak_levels, 2, 3)["events"][0]["label"] == "серія 30 дн."
        and [s["label"] for s in streak_levels["states"]] == ["Рівень 1", "Рівень 2", "Рівень 3"],
        str(streak_levels["transitions"]),
    )
    manual_spec = {"stage": "integrated", "levels": two_rungs}
    manual = cv.build_ladder("boolean", manual_spec, "integrated", "", None, False)
    kept = cv.stage_map(manual_spec, [], [], map_today, manual, {"failed_on": None})
    check(
        "an integrated habit goes up a level by your decision, or slips back to stabilization",
        sorted(opened(kept)) == [("integrated", "formation", "рівень ↑"), ("integrated", "stabilization", "зрив")]
        and arc(kept, "integrated", "formation")["events"][0]["condition"] == "ваше рішення → рівень 2"
        and arc(kept, "integrated", "stabilization")["events"][0]["now"] == "відхилення 0 дн., оцінено 0 дн., ✅ —"
        and arc(kept, "formation", "formation") is None,
        str(opened(kept)),
    )
    up_levels = cv.level_map(manual, "integrated", False)
    early_levels = cv.level_map(
        cv.build_ladder("boolean", {**manual_spec, "stage": "formation"}, "formation", "", None, False), "formation", False
    )
    check(
        "a decided level waits for integration",
        arc(up_levels, 1, 2)["events"][0]["open"]
        and arc(up_levels, 1, 2)["events"][0]["now"] == "етап: Інтегрована"
        and not arc(early_levels, 1, 2)["events"][0]["open"]
        and arc(early_levels, 1, 2)["events"][0]["now"] == "етап: Формування",
    )
    held = cv.stage_map(SPEC, days, found, map_today, single, attempt, paused=True)
    check(
        "a paused habit keeps its state and nothing moves it",
        held["current"] == "formation" and held["detail"] == "пауза" and not opened(held) and "пауза" in held["note"],
        str(held["note"]),
    )
    planned_spec = {**SPEC, "stage": "planned", "start_date": (D0 + timedelta(days=10)).isoformat()}
    waiting = cv.stage_map(planned_spec, [], [], D0, cv.build_ladder("sleep", planned_spec, "planned"), {"failed_on": None})
    check(
        "a planned habit starts on its date",
        arc(waiting, "planned", "formation")["events"][0]["condition"] == "дата ≥ 12.11.2026"
        and arc(waiting, "planned", "formation")["events"][0]["now"] == "ще 10 дн."
        and opened(waiting) == [("planned", "formation", "старт")]
        and waiting["detail"] == "з 12.11",
        str(waiting["transitions"][0]),
    )
    second = cv.build_ladder("boolean", {"levels": two_rungs, "current_level": 2}, "formation", "", None, False)
    check(
        "a step down says where it lands",
        arc(cv.level_map(second, "formation", False, earned=1), 2, 1)["events"][0]["now"] == "→ Інтегрована (рівень 1 здобуто)"
        and arc(cv.level_map(second, "formation", False), 2, 1)["events"][0]["now"] == "етап той самий"
        and arc(cv.level_map(upper, "formation", True), 2, 1)["events"][0]["now"] == "→ Стабілізація рівня 1",
    )
    climbed = cv.stage_map(SPEC, days, found, map_today, second, {"failed_on": None}, earned=1)
    unearned = cv.stage_map(SPEC, days, found, map_today, second, {"failed_on": None})
    step_down = arc(climbed, "formation", "integrated")
    check(
        "above level 1 a step down from formation or stabilization lands in integration once the level was earned",
        [e["label"] for e in step_down["events"]] == ["рівень ↓"]
        and step_down["events"][0]["condition"] == "ваше рішення · рівень 1 уже здобуто"
        and step_down["events"][0]["open"]
        and [e["label"] for e in arc(climbed, "stabilization", "integrated")["events"]] == ["інтеграція", "рівень ↓"]
        and not arc(unearned, "formation", "integrated")["events"][0]["open"]
        and arc(forming, "formation", "integrated") is None,
        str(step_down),
    )
    untested = arc(by_streak, "stabilization", "integrated")["events"][0]
    check(
        "integration says it still needs a lapse and a return",
        untested["now"].endswith("❌ ще не було"),
        untested["now"],
    )
    lapse = [night(D0 + timedelta(i), "23:10", "06:50") for i in range(6)]
    lapse[2] = night(D0 + timedelta(2), "02:10", "11:40")
    lapse_days, lapse_vers = sleep_days(lapse, D0 + timedelta(5))
    returned = arc(
        cv.stage_map(
            {**SPEC, "stage": "stabilization"},
            lapse_days,
            cv.find_episodes(lapse_days, lapse_vers),
            D0 + timedelta(5),
            single,
            {"failed_on": None},
        ),
        "stabilization",
        "integrated",
    )["events"][0]
    check(
        "integration names a failure and the return to success by icons",
        returned["now"] == "оцінено 6 дн., ✅ 83%, відхилення 2 дн., ❌ → ✅ 1 дн." and "❌ → ✅ ≤ 2 дн." in returned["condition"],
        returned["now"] + " | " + returned["condition"],
    )
    lost_held = cv.stage_map(SPEC, days, found, map_today, single, {"failed_on": failed_on}, paused=True)
    check(
        "a paused failed attempt stays failed after the resume",
        "провал лишається" in lost_held["note"] and "нова спроба" in held["note"],
        lost_held["note"],
    )
    undated = {**SPEC, "stage": "planned", "start_date": None}
    no_date = cv.stage_map(undated, [], [], D0, cv.build_ladder("sleep", undated, "planned"), {"failed_on": None})
    check(
        "a planned habit without a start date starts only by hand",
        arc(no_date, "planned", "formation")["events"][0]
        == {"label": "старт", "condition": "без дати початку — вручну", "auto": False, "tone": "forward", "open": False},
        str(arc(no_date, "planned", "formation")),
    )
    lonely = cv.level_map(single, "formation", False)
    check(
        "a single rung is one state with nowhere to go",
        lonely["transitions"] == [] and lonely["states"] == [{"id": 1, "label": "Рівень 1"}] and lonely["note"],
    )

    print("\n[5] API")
    workdir = Path(tempfile.mkdtemp(prefix="anyhabit-cultivation-"))
    os.environ["ANYHABIT_DATA_DIR"] = str(workdir / "data")
    os.environ["ANYHABIT_SECRET_KEY"] = "test-secret"
    os.environ["ANYHABIT_COOKIE_SECURE"] = "false"
    os.environ["ANYHABIT_BOOTSTRAP_PASSWORD"] = "test-password"
    try:
        from fastapi.testclient import TestClient

        from backend.main import app

        client = TestClient(app)
        client.post("/auth/login", json={"identifier": "owner@anyhabit.local", "password": "test-password"})
        client.patch("/auth/me", json={"timezone": "Europe/Kyiv"})

        created = client.post(
            "/cultivation/habits",
            json={
                "kind": "sleep",
                "spec": {
                    "name": "Sleep",
                    "description": "Wake rested",
                    "stage": "formation",
                    "level": {"wake_by": "08:00", "min_sleep_h": 7},
                    "minimum": {"wake_by": "09:00", "min_sleep_h": 5.5},
                    "start_date": (datetime.now(TZ).date() - timedelta(days=3)).isoformat(),
                },
                "reason": "first habit",
                "effective_from": (datetime.now(TZ).date() - timedelta(days=3)).isoformat(),
            },
        )
        check(
            "habit created with its own tracker",
            created.status_code == 201 and created.json()["tracker"] is not None,
            created.text[:300],
        )
        habit = created.json()
        hid = habit["id"]
        mapped = client.get(f"/cultivation/habits/{hid}?history_days=0").json()
        check(
            "a habit's own data carries both state maps, the list of habits leaves them out",
            mapped["machine"]["stages"]["current"] == "formation"
            and mapped["machine"]["levels"]["current"] == 1
            and all("machine" not in item for item in client.get("/cultivation/habits").json()),
            str(mapped.get("machine"))[:300],
        )

        local_today = datetime.now(TZ).date()
        yesterday = local_today - timedelta(days=1)
        slept = client.post(
            f"/cultivation/habits/{hid}/sleep",
            json={
                "bedtime": f"{(yesterday - timedelta(days=1)).isoformat()}T23:00:00",
                "wake": f"{yesterday.isoformat()}T07:00:00",
                "state": "бадьоро",
            },
        )
        check(
            "sleep entry recorded",
            slept.status_code == 201 and slept.json()["day"]["status"] == "success",
            slept.text[:300],
        )
        logs = client.get(f"/trackers/{habit['tracker']['id']}/logs/").json()
        check("night stored as a tracker log", len(logs) == 1 and abs(logs[0]["amount"] - 8) < 0.01, str(logs)[:200])

        bad = client.post(
            f"/cultivation/habits/{hid}/sleep",
            json={"bedtime": f"{yesterday.isoformat()}T08:00:00", "wake": f"{yesterday.isoformat()}T07:00:00"},
        )
        check("wake before bedtime rejected", bad.status_code == 422, bad.text[:200])

        future = client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": (local_today + timedelta(days=2)).isoformat(), "status": "fail", "reason": "x"},
        )
        check("future marks rejected", future.status_code == 422)
        ahead = (local_today + timedelta(days=3)).isoformat()
        planned_ok = all(
            client.post(
                f"/cultivation/habits/{hid}/marks", json={"date": ahead, "status": state, "reason": "x"}
            ).status_code
            == 422
            for state in ("success", "minimum")
        )
        check("a future day takes no verdict but an exception", planned_ok)
        day_off = client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": ahead, "status": "exception", "reason": "свята"},
        )
        check(
            "a day off is marked ahead",
            day_off.status_code == 201
            and day_off.json()["status"] == "exception"
            and day_off.json()["planned"] is True
            and day_off.json()["reason"] == "свята",
            day_off.text[:200],
        )
        too_far = client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": (local_today + timedelta(days=400)).isoformat(), "status": "exception", "reason": "x"},
        )
        check("a day off more than a year ahead is refused", too_far.status_code == 422, too_far.text[:200])
        marked = client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": local_today.isoformat(), "status": "exception", "reason": "поїздка"},
        )
        check("day marked", marked.status_code == 201 and marked.json()["status"] == "exception", marked.text[:200])

        failed_day = local_today - timedelta(days=2)
        client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": failed_day.isoformat(), "status": "fail", "reason": "пізно ліг"},
        )
        listed = next(h for h in client.get("/cultivation/habits").json() if h["id"] == hid)
        check(
            "the habit lists its marked days, newest first",
            listed["recent_marks"]
            == [
                {"date": local_today.isoformat(), "status": "exception", "reason": "поїздка"},
                {"date": failed_day.isoformat(), "status": "fail", "reason": "пізно ліг"},
            ],
            str(listed.get("recent_marks")),
        )
        check(
            "a day off marked ahead waits apart from the recent marks",
            listed["planned_marks"] == [{"date": ahead, "status": "exception", "reason": "свята"}]
            and all(d["date"] <= local_today.isoformat() for d in client.get(f"/cultivation/habits/{hid}/days").json()),
            str(listed.get("planned_marks")),
        )
        unplanned = client.post(f"/cultivation/habits/{hid}/marks", json={"date": ahead, "status": "clear"})
        check(
            "a day off marked ahead can be removed",
            unplanned.status_code == 201
            and unplanned.json()["status"] == "no_data"
            and next(h for h in client.get("/cultivation/habits").json() if h["id"] == hid)["planned_marks"] == [],
            unplanned.text[:200],
        )
        heatmap = client.get(f"/trackers/{habit['tracker']['id']}/analytics").json()["build_heatmap"]
        cells = {cell["date"]: cell for week in heatmap["columns"] for cell in week if not cell["is_filler"]}
        check(
            "tracker heatmap shows the failed day",
            cells[failed_day.isoformat()]["status"] == "fail",
            str(cells.get(failed_day.isoformat())),
        )
        check(
            "tracker heatmap carries the other day states",
            cells[yesterday.isoformat()]["status"] == "success"
            and cells[local_today.isoformat()]["status"] == "exception",
            str([cells.get(yesterday.isoformat()), cells.get(local_today.isoformat())]),
        )
        before_start = (local_today - timedelta(days=10)).isoformat()
        check("days before the habit have no state", cells[before_start]["status"] is None, str(cells[before_start]))
        bundle = client.get(f"/trackers/{habit['tracker']['id']}/bundle").json()
        bundle_cells = [cell for week in bundle["analytics"]["build_heatmap"]["columns"] for cell in week]
        check(
            "tracker bundle carries the same failure",
            [c["date"] for c in bundle_cells if c["status"] == "fail"] == [failed_day.isoformat()],
        )

        changed = client.post(
            f"/cultivation/habits/{hid}/versions", json={"patch": {"level": {"min_sleep_h": 7.5}}, "reason": "stricter"}
        )
        body = changed.json()
        check(
            "passport change keeps history",
            changed.status_code == 201 and len(body["versions"]) == 2,
            changed.text[:200],
        )
        check("patched level applied", body["passport"]["level"] == {"wake_by": "08:00", "min_sleep_h": 7.5})
        back = client.post(
            f"/cultivation/habits/{hid}/versions",
            json={"patch": {"stage": "stabilization"}, "reason": "x", "effective_from": "2000-01-01"},
        )
        check("backdating before the last version refused", back.status_code == 422, back.text[:200])

        token = client.post("/developer/tokens", json={"name": "agent"}).json()["token"]
        agent = TestClient(app)
        headers = {"Authorization": f"Bearer {token}"}
        refused = agent.post(
            f"/cultivation/habits/{hid}/stage",
            headers=headers,
            json={"stage": "stabilization", "reason": "agent thinks so"},
        )
        check("agent cannot change the passport without user consent", refused.status_code == 409, refused.text[:200])
        allowed = agent.post(
            f"/cultivation/habits/{hid}/stage",
            headers=headers,
            json={"stage": "stabilization", "reason": "user agreed", "confirmed_by_user": True},
        )
        check(
            "agent change with consent is recorded as api",
            allowed.status_code == 201 and allowed.json()["versions"][-1]["author"] == "api",
            allowed.text[:200],
        )
        by_hand = allowed.json()
        check(
            "a stage set by hand is listed as such, and the passport hides the flag",
            cv.STAGE_SET not in by_hand["versions"][-1]["spec"]
            and cv.STAGE_SET not in by_hand["passport"]
            and by_hand["stage_changes"][-1]["to"] == "stabilization"
            and by_hand["stage_changes"][-1]["auto"] is False,
            str(by_hand["stage_changes"]),
        )
        edited = client.post(
            f"/cultivation/habits/{hid}/versions", json={"patch": {"why": "rest"}, "reason": "why"}
        ).json()
        check(
            "a passport edit keeps the stage and does not set it by hand",
            edited["stage"] == "stabilization"
            and cv.STAGE_SET not in edited["versions"][-1]["spec"]
            and edited["stage_changes"] == by_hand["stage_changes"],
            str(edited["versions"][-1]["spec"]),
        )
        same = client.post(f"/cultivation/habits/{hid}/stage", json={"stage": "stabilization", "reason": "again"})
        check("setting the stage the habit already has is refused", same.status_code == 409, same.text[:200])

        agent_mark = agent.post(
            f"/cultivation/habits/{hid}/marks",
            headers=headers,
            json={"date": yesterday.isoformat(), "status": "fail", "reason": "late work"},
        )
        check("agent can record facts", agent_mark.status_code == 201)
        profile = agent.put("/cultivation/profile", headers=headers, json={"ranks": None})
        check("agent cannot change the rank system", profile.status_code == 403)

        from backend.security import ACCESS_COOKIE_NAME

        via_cookie = TestClient(app)
        via_cookie.cookies.set(ACCESS_COOKIE_NAME, token)
        sneaky = via_cookie.post(f"/cultivation/habits/{hid}/stage", json={"stage": "formation", "reason": "cookie"})
        check("a token in the cookie still needs consent", sneaky.status_code == 409, sneaky.text[:200])
        check(
            "a token in the cookie cannot change ranks",
            via_cookie.put("/cultivation/profile", json={"ranks": None}).status_code == 403,
        )
        read_token = client.post("/developer/tokens", json={"name": "reader", "scope": "read"}).json()["token"]
        read_mark = agent.post(
            f"/cultivation/habits/{hid}/marks",
            headers={"Authorization": f"Bearer {read_token}"},
            json={"date": yesterday.isoformat(), "status": "success", "reason": "x"},
        )
        check("read-only token cannot write", read_mark.status_code == 403, read_mark.text[:200])
        agent_mode = agent.post(
            f"/cultivation/habits/{hid}/modes/start",
            headers=headers,
            json={"reason": "agent", "start_date": (local_today - timedelta(days=3)).isoformat()},
        )
        check("agent cannot start minimum mode without consent", agent_mode.status_code == 409, agent_mode.text[:200])
        agent_mode = agent.post(
            f"/cultivation/habits/{hid}/modes/start",
            headers=headers,
            json={"reason": "user agreed", "confirmed_by_user": True},
        )
        check(
            "agreed minimum mode records its author",
            agent_mode.status_code == 201 and agent_mode.json()["mode"]["author"] == "api",
            agent_mode.text[:200],
        )
        agent.post(f"/cultivation/habits/{hid}/modes/end", headers=headers, json={"confirmed_by_user": True})

        ahead = client.post(
            f"/cultivation/habits/{hid}/stage",
            json={
                "stage": "integrated",
                "reason": "later",
                "effective_from": (local_today + timedelta(days=30)).isoformat(),
            },
        )
        check("future effective date refused", ahead.status_code == 422, ahead.text[:200])
        ancient = client.post(
            f"/cultivation/habits/{hid}/marks", json={"date": "1900-01-01", "status": "fail", "reason": "x"}
        )
        check("ancient mark refused", ancient.status_code == 422, ancient.text[:200])
        broken = client.post(
            f"/cultivation/habits/{hid}/versions",
            json={"patch": {"integration": {"min_observed_days": "many"}}, "reason": "typo"},
        )
        check("unreadable passport refused", broken.status_code == 422, broken.text[:200])
        check("overview still works after a refused passport", client.get("/cultivation/overview").status_code == 200)

        dst_sleep = client.post(
            f"/cultivation/habits/{hid}/sleep", json={"bedtime": "2026-10-24T23:00", "wake": "2026-10-25T07:00"}
        )
        check(
            "sleep entry across DST stores elapsed hours",
            dst_sleep.status_code == 201 and abs(dst_sleep.json()["hours"] - 9) < 0.01,
            dst_sleep.text[:200],
        )
        odd_sleep = client.post(
            f"/cultivation/habits/{hid}/sleep", json={"bedtime": "2026-10-26T06:00", "wake": "2026-10-26T12:40"}
        )
        odd_night = ((odd_sleep.json().get("day") or {}).get("sleep") or {}) if odd_sleep.status_code == 201 else {}
        check(
            "bedtime is shown to the minute it was entered",
            str(odd_night.get("bedtime", "")).startswith("2026-10-26T06:00"),
            odd_sleep.text[:300],
        )

        client.post(f"/cultivation/habits/{hid}/archive")
        archived_mark = client.post(
            f"/cultivation/habits/{hid}/marks",
            json={"date": local_today.isoformat(), "status": "success", "reason": "x"},
        )
        check("archived habit refuses new marks", archived_mark.status_code == 409, archived_mark.text[:200])
        client.post(f"/cultivation/habits/{hid}/unarchive")

        started = client.post(f"/cultivation/habits/{hid}/modes/start", json={"reason": "сесія"})
        check(
            "degraded mode started",
            started.status_code == 201 and started.json()["mode"] is not None,
            started.text[:200],
        )
        again = client.post(f"/cultivation/habits/{hid}/modes/start", json={"reason": "again"})
        check("only one active degraded mode", again.status_code == 409)
        ended = client.post(f"/cultivation/habits/{hid}/modes/end", json={"reason": "done"})
        check("degraded mode ended", ended.status_code == 200 and ended.json()["mode"] is None, ended.text[:200])

        overview = client.get("/cultivation/overview").json()
        check("overview lists the active habit", [h["id"] for h in overview["active"]] == [hid], str(overview)[:300])
        check("overview says what the habit is about", overview["active"][0]["description"] == "Wake rested")
        check(
            "overview carries the current thresholds for the charts",
            overview["active"][0]["level"] == {"wake_by": "08:00", "min_sleep_h": 7.5}
            and overview["active"][0]["tolerance"] == {},
            str(overview["active"][0].get("level")),
        )
        check("overview carries the rank", overview["rank"]["name"] == "Адепт другого рівня", overview["rank"]["name"])
        check(
            "overview rank carries Прорив and habits per stage",
            isinstance(overview["rank"]["next"]["breakthrough"], int)
            and overview["rank"]["stages"]["stabilization"] == 1
            and overview["rank"]["timeline"],
            str(overview["rank"].get("stages")),
        )
        progress = client.get("/cultivation/progress", params={"days": 30}).json()
        check(
            "progress history ends with today's Прорив",
            progress["days"][-1]["breakthrough"] == overview["rank"]["next"]["breakthrough"]
            and progress["habits"][0]["progress"]["target"] == "integrated"
            and progress["habits"][0]["segments"]
            and len(progress["deviations"]) == 12,
            str({k: progress[k] for k in ("since", "until")}),
        )
        check(
            "progress window is bounded",
            client.get("/cultivation/progress", params={"days": 400}).status_code == 422,
        )
        alone = client.get("/cultivation/rank").json()
        check(
            "rank endpoint gives the same Прорив",
            alone["next"]["breakthrough"] == overview["rank"]["next"]["breakthrough"],
            str(alone["next"]),
        )

        exported = client.get("/export/?data_type=all&format=json").json()
        cult = exported.get("cultivation", {})
        check(
            "JSON export includes cultivation history",
            len(cult.get("habits", [])) == 1 and len(cult["habits"][0]["versions"]) == 4,
            str(cult)[:300],
        )

        other = TestClient(app)
        other.post(
            "/auth/register", json={"username": "other", "email": "other@example.com", "password": "other-password"}
        )
        check("another user cannot see the habit", other.get(f"/cultivation/habits/{hid}").status_code == 404)

        def restore(who, data, mode="merge"):
            files = {"file": ("backup.json", json.dumps(data), "application/json")}
            params = {"mode": mode, "dry_run": "false"}
            if mode == "replace":
                params["confirm"] = "ЗАМІНИТИ МОЇ ДАНІ"
            return who.post("/import/", params=params, files=files)

        merged = restore(other, exported)
        check(
            "import restores cultivation into another account",
            merged.status_code == 200 and merged.json()["cultivation_habits_created"] == 1,
            merged.text[:300],
        )
        restored = other.get("/cultivation/habits").json()
        check(
            "restored habit is linked to its restored tracker",
            len(restored) == 1 and restored[0]["tracker"] is not None,
            str(restored)[:300],
        )
        again = restore(other, exported)
        check(
            "re-importing does not duplicate habits", again.json()["cultivation_habits_existing"] == 1, again.text[:300]
        )

        replaced = restore(client, exported, mode="replace")
        check(
            "replace import restores cultivation",
            replaced.status_code == 200 and replaced.json()["cultivation_habits_created"] == 1,
            replaced.text[:300],
        )
        mine = client.get("/cultivation/habits").json()
        check("replace keeps the habit usable", len(mine) == 1 and mine[0]["tracker"] is not None, str(mine)[:300])

        legacy = {
            k: v for k, v in client.get("/export/?data_type=all&format=json").json().items() if k != "cultivation"
        }
        restore(client, legacy, mode="replace")
        relinked = client.get("/cultivation/habits").json()
        check(
            "replace with an older file relinks habits to restored trackers",
            len(relinked) == 1 and relinked[0]["tracker"] is not None,
            str(relinked)[:300],
        )
        night_after = client.post(
            f"/cultivation/habits/{relinked[0]['id']}/sleep",
            json={
                "bedtime": f"{(local_today - timedelta(days=2)).isoformat()}T23:30",
                "wake": f"{(local_today - timedelta(days=1)).isoformat()}T07:00",
            },
        )
        check("sleep can be logged after a replace import", night_after.status_code == 201, night_after.text[:200])

        def with_habit(**changes):
            data = json.loads(json.dumps(exported))
            data["cultivation"]["habits"][0].update(changes)
            return data

        via_token = TestClient(app)
        crafted = with_habit()
        crafted["cultivation"]["habits"][0]["versions"][-1]["spec"]["name"] = "Crafted"
        crafted["cultivation"]["profile"] = {"ranks": [{"name": "God"}]}
        token_import = via_token.post(
            "/import/",
            headers=headers,
            params={"mode": "merge", "dry_run": "false"},
            files={"file": ("b.json", json.dumps(crafted), "application/json")},
        )
        check(
            "token import skips cultivation and ranks",
            token_import.status_code == 200
            and token_import.json()["cultivation_habits_created"] == 0
            and client.get("/cultivation/rank").json()["ladder"][0]["name"] != "God",
            token_import.text[:300],
        )

        stringy = with_habit()
        stringy["cultivation"]["habits"][0]["versions"][0]["spec"]["start_date"] = 20261101
        stringy["cultivation"]["habits"][0]["versions"][-1]["spec"]["name"] = "Stringy"
        third = TestClient(app)
        third.post(
            "/auth/register", json={"username": "third", "email": "third@example.com", "password": "third-password"}
        )
        typed = restore(third, stringy)
        check(
            "import rejects mistyped passport fields",
            typed.status_code == 200 and typed.json()["cultivation_habits_skipped"] == 1,
            typed.text[:300],
        )
        check("overview survives a mistyped import", third.get("/cultivation/overview").status_code == 200)
        mixed = client.post(
            "/cultivation/habits",
            json={"kind": "boolean", "reason": "x", "spec": {"name": "Stretch", "stage": "planned", "priority": "2"}},
        )
        check("string priority refused", mixed.status_code == 422, mixed.text[:200])

        before = len(client.get("/cultivation/habits").json())
        broken_file = with_habit(kind="unknown")
        kept = restore(client, broken_file, mode="replace")
        check(
            "replace keeps habits when the file has a damaged one",
            kept.status_code == 200 and len(client.get("/cultivation/habits").json()) == before,
            kept.text[:300],
        )
        odd = json.loads(json.dumps(exported))
        odd["cultivation"] = {"habits": 5}
        check("malformed cultivation section is a warning, not an error", restore(third, odd).status_code == 200)
        odd["cultivation"] = {"habits": [{"kind": "sleep", "versions": 3}]}
        check("malformed versions are skipped", restore(third, odd).json()["cultivation_habits_skipped"] == 1)

        workday = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Finish work",
                    "stage": "formation",
                    "level": {"done_by": "18:00"},
                    "tolerance": {"done_by": "19:00"},
                    "start_date": (local_today - timedelta(days=3)).isoformat(),
                },
                "reason": "deadline habit",
                "effective_from": (local_today - timedelta(days=3)).isoformat(),
            },
        )
        check("boolean habit with a deadline created", workday.status_code == 201, workday.text[:300])
        work_id, work_tracker = workday.json()["id"], workday.json()["tracker"]["id"]
        late_log = client.post(
            f"/trackers/{work_tracker}/logs/",
            json={
                "amount": 1,
                "timestamp": datetime.combine(
                    yesterday, datetime.min.time().replace(hour=18, minute=40), TZ
                ).isoformat(),
            },
        )
        check("late completion logged", late_log.status_code in (200, 201), late_log.text[:200])
        work_days = client.get(f"/cultivation/habits/{work_id}/days").json()
        late_day = next((x for x in work_days if x["date"] == yesterday.isoformat()), {})
        check(
            "completion inside the tolerance is a success with a warning",
            late_day.get("status") == "success" and "18:40" in late_day.get("warning", ""),
            str(late_day)[:300],
        )
        work_map = client.get(f"/trackers/{work_tracker}/analytics").json()["build_heatmap"]
        work_cells = {cell["date"]: cell for week in work_map["columns"] for cell in week}
        check(
            "the tracker map carries the time a deadline habit was done",
            work_cells[yesterday.isoformat()]["first_at"] == "18:40"
            and work_cells[local_today.isoformat()]["first_at"] is None,
            str(work_cells.get(yesterday.isoformat())),
        )
        # An evening "done by" habit done after midnight counts for the evening before.
        two_back, three_back = local_today - timedelta(days=2), local_today - timedelta(days=3)
        for moment in (time(5, 59), time(6, 0)):
            client.post(
                f"/trackers/{work_tracker}/logs/",
                json={"amount": 1, "timestamp": datetime.combine(two_back, moment, TZ).isoformat()},
            )
        work_by_date = {x["date"]: x for x in client.get(f"/cultivation/habits/{work_id}/days").json()}
        small_hours, morning = work_by_date.get(three_back.isoformat(), {}), work_by_date.get(two_back.isoformat(), {})
        check(
            "after midnight an evening habit is done late, for the evening before",
            small_hours.get("status") == "fail"
            and small_hours.get("first_at") == "05:59"
            and small_hours.get("first_next_day") is True,
            str(small_hours),
        )
        check(
            "from 06:00 on a log belongs to its own day",
            morning.get("status") == "success"
            and morning.get("first_at") == "06:00"
            and "first_next_day" not in morning,
            str(morning),
        )
        work_analytics = client.get(f"/trackers/{work_tracker}/analytics").json()
        night_cell = {c["date"]: c for week in work_analytics["build_heatmap"]["columns"] for c in week}[
            three_back.isoformat()
        ]
        check(
            "the tracker map marks a time after midnight",
            night_cell["first_at"] == "05:59" and night_cell["first_next_day"] is True,
            str(night_cell),
        )
        window_start = datetime.fromisoformat(work_analytics["daily_progress"]["window_start"].replace("Z", "+00:00"))
        check(
            "an evening habit's tracker day starts at 06:00, not at midnight",
            window_start.tzinfo is not None and window_start.astimezone(TZ).time() == time(6, 0),
            str(work_analytics["daily_progress"]),
        )
        check(
            "the goal's deadline decides whether a habit is an evening one",
            cv.evening_habit("boolean", {"level": {"done_by": "18:00"}})
            and cv.evening_habit("boolean", {"tolerance": {"done_by": "18:00"}})
            and not cv.evening_habit("boolean", {"level": {"done_by": "09:00"}, "tolerance": {"done_by": "12:00"}})
            and not cv.evening_habit("build", {"level": {"done_by": "18:00"}})
            and not cv.evening_habit("boolean", {"level": {"done_by": "bad"}})
            and not cv.evening_habit("boolean", {}),
        )
        late_spec = {"level": {"done_by": "18:00"}, "tolerance": {"done_by": "01:00"}}
        after_midnight = cv.Observation(events=1, first_at=time(0, 30), first_late=True, evening=True)
        check(
            "an evening deadline before 06:00 is after midnight",
            not cv._meets("boolean", after_midnight, late_spec["level"], None)
            and cv._meets("boolean", after_midnight, late_spec["tolerance"], None)
            and cv._meets(
                "boolean", cv.Observation(events=1, first_at=time(17, 0), evening=True), late_spec["tolerance"], None
            )
            and cv._meets(
                "boolean",
                cv.Observation(events=1, first_at=time(5, 59), first_late=True, evening=True),
                {"done_by": "06:00"},
                None,
            )
            and cv._meets(
                "boolean", cv.Observation(events=1, first_at=time(19, 0), evening=True), {"done_by": "06:00"}, None
            )
            and not cv._meets(
                "boolean",
                cv.Observation(events=1, first_at=time(1, 30), first_late=True, evening=True),
                late_spec["tolerance"],
                None,
            ),
        )
        # The evening is judged by the passport in force that evening: a later passport regroups nothing.
        drifted = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Morning stretch",
                    "stage": "formation",
                    "level": {"done_by": "09:00"},
                    "start_date": three_back.isoformat(),
                },
                "reason": "morning habit",
                "effective_from": three_back.isoformat(),
            },
        ).json()
        client.post(
            f"/trackers/{drifted['tracker']['id']}/logs/",
            json={"amount": 1, "timestamp": datetime.combine(two_back, time(5, 30), TZ).isoformat()},
        )
        client.post(
            f"/cultivation/habits/{drifted['id']}/versions",
            json={
                "patch": {"level": {"done_by": "18:00"}},
                "reason": "evening now",
                "effective_from": local_today.isoformat(),
            },
        )
        drifted_days = {x["date"]: x for x in client.get(f"/cultivation/habits/{drifted['id']}/days").json()}
        check(
            "a later evening passport leaves an early-morning day where it was",
            drifted_days.get(two_back.isoformat(), {}).get("first_at") == "05:30"
            and drifted_days.get(two_back.isoformat(), {}).get("status") == "success"
            and drifted_days.get(three_back.isoformat(), {}).get("events") == 0,
            str([drifted_days.get(d.isoformat()) for d in (three_back, two_back)]),
        )
        starter = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Late start",
                    "stage": "formation",
                    "level": {"done_by": "18:00"},
                    "start_date": yesterday.isoformat(),
                },
                "reason": "evening habit",
                "effective_from": yesterday.isoformat(),
            },
        ).json()
        client.post(
            f"/trackers/{starter['tracker']['id']}/logs/",
            json={"amount": 1, "timestamp": datetime.combine(yesterday, time(0, 30), TZ).isoformat()},
        )
        starter_days = client.get(f"/cultivation/habits/{starter['id']}/days").json()
        check(
            "after midnight on the first day there is no evening before to count for",
            [d["date"] for d in starter_days][:1] == [yesterday.isoformat()]
            and starter_days[0]["first_at"] == "00:30"
            and "first_next_day" not in starter_days[0],
            str(starter_days[:2]),
        )
        turned = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Night to morning",
                    "stage": "formation",
                    "level": {"done_by": "18:00"},
                    "start_date": three_back.isoformat(),
                },
                "reason": "evening habit",
                "effective_from": three_back.isoformat(),
            },
        ).json()
        client.post(
            f"/cultivation/habits/{turned['id']}/versions",
            json={
                "patch": {"level": {"done_by": "07:00"}},
                "reason": "morning now",
                "effective_from": two_back.isoformat(),
            },
        )
        client.post(
            f"/trackers/{turned['tracker']['id']}/logs/",
            json={"amount": 1, "timestamp": datetime.combine(two_back, time(5, 30), TZ).isoformat()},
        )
        turned_days = {x["date"]: x for x in client.get(f"/cultivation/habits/{turned['id']}/days").json()}
        check(
            "a new morning passport keeps an early log on its own day",
            turned_days.get(two_back.isoformat(), {}).get("status") == "success"
            and turned_days.get(two_back.isoformat(), {}).get("first_at") == "05:30"
            and turned_days.get(three_back.isoformat(), {}).get("events") == 0,
            str([turned_days.get(d.isoformat()) for d in (three_back, two_back)]),
        )
        from backend import models as db_models
        from backend.database import SessionLocal

        with SessionLocal() as session:
            rows = session.query(db_models.CultivationPassportVersion).filter_by(habit_id=starter["id"]).all()
            saved = {row.id: row.spec_json for row in rows}
            for row in rows:
                row.spec_json = "{broken"
            session.commit()
        damaged = [
            client.get(f"/trackers/{starter['tracker']['id']}/analytics").status_code,
            client.get("/dashboard/summary").status_code,
        ]
        with SessionLocal() as session:
            for row in session.query(db_models.CultivationPassportVersion).filter_by(habit_id=starter["id"]):
                row.spec_json = saved[row.id]
            session.commit()
        check(
            "a damaged passport breaks neither the tracker page nor the dashboard", damaged == [200, 200], str(damaged)
        )
        if datetime.now(TZ).time() >= time(6, 0):
            client.post(
                f"/trackers/{starter['tracker']['id']}/logs/",
                json={"amount": 1, "timestamp": datetime.combine(local_today, time(0, 30), TZ).isoformat()},
            )
            starter_progress = client.get(f"/trackers/{starter['tracker']['id']}/analytics").json()["daily_progress"]
            summary_row = next(
                row
                for row in client.get("/dashboard/summary").json()["impact_rows"]
                if row["tracker"]["id"] == starter["tracker"]["id"]
            )
            check(
                "the tracker page and the dashboard both count the small hours for the evening before",
                starter_progress["total"] == 0 and summary_row["progress_percentage"] == 0,
                f"{starter_progress} / {summary_row['progress_percentage']}",
            )
        detail = client.get(f"/cultivation/habits/{work_id}").json()
        check(
            "today shows the deadline and the tolerance",
            detail["today"]["requirement"] == "≤ 18:00"
            and detail["today"]["tolerance"] == "≤ 19:00",
            str(detail["today"])[:300],
        )
        # A record awaited: active, expected that day, nothing recorded; an evening habit waits until 06:00.
        a_saturday = date(2026, 1, 3)
        check(
            "weekdays count from Monday as 1",
            a_saturday.isoweekday() == 6
            and cv.scheduled_on({"weekdays": [6]}, a_saturday)
            and not cv.scheduled_on({"weekdays": [6]}, a_saturday - timedelta(days=1))
            and cv.scheduled_on({}, a_saturday - timedelta(days=1)),
        )
        bad_weekdays = []
        for value in ([], [0], [8], [6, 6], ["6"], [True], 6):
            try:
                cv.validate_spec("boolean", {"name": "x", "stage": "formation", "weekdays": value})
                bad_weekdays.append(value)
            except cv.PassportError:
                pass
        check("a broken weekday list is refused", bad_weekdays == [], str(bad_weekdays))
        evening_versions = [{"effective_from": a_saturday - timedelta(days=5), "spec": {"level": {"done_by": "18:00"}}}]
        morning_versions = [{"effective_from": a_saturday - timedelta(days=5), "spec": {"level": {"done_by": "09:00"}}}]
        check(
            "before 06:00 an evening habit still waits for the evening before",
            cv.current_day("boolean", evening_versions, a_saturday, time(2, 0)) == a_saturday - timedelta(days=1)
            and cv.current_day("boolean", evening_versions, a_saturday, time(6, 0)) == a_saturday
            and cv.current_day("boolean", morning_versions, a_saturday, time(2, 0)) == a_saturday,
        )
        empty_day = cv.Day(a_saturday, "no_data")
        active = {"stage": "formation"}
        check(
            "only an active, expected habit without a record is awaited",
            cv.pending_on("boolean", active, empty_day, a_saturday)
            and cv.pending_on("boolean", active, None, a_saturday)
            and not cv.pending_on("boolean", active, cv.Day(a_saturday, "fail"), a_saturday)
            and not cv.pending_on("quit", active, empty_day, a_saturday)
            and not cv.pending_on("boolean", {"stage": "planned"}, empty_day, a_saturday)
            and not cv.pending_on("boolean", {**active, cv.PAUSED: True}, empty_day, a_saturday)
            and not cv.pending_on("boolean", {**active, "weekdays": [5]}, empty_day, a_saturday),
        )
        if datetime.now(TZ).time() >= time(6, 0):  # before 06:00 a fresh evening habit has no evening before
            weekday = local_today.isoweekday()
            due, off = (
                client.post(
                    "/cultivation/habits",
                    json={
                        "kind": "boolean",
                        "spec": {"name": name, "stage": "formation", "level": {}, "weekdays": days},
                        "reason": "schedule",
                    },
                ).json()
                for name, days in (("Due today", [weekday]), ("Due tomorrow", [weekday % 7 + 1]))
            )
            awaited = {
                h["id"]: h["today"]
                for group in ("active", "integrated")
                for h in client.get("/cultivation/overview").json()[group]
            }
            check(
                "today lists a habit expected today and skips one expected on another day",
                awaited[due["id"]]["pending"] is True
                and awaited[due["id"]]["pending_for"] == local_today.isoformat()
                and awaited[off["id"]]["pending"] is False,
                str([awaited.get(due["id"]), awaited.get(off["id"])]),
            )
            client.post(f"/trackers/{due['tracker']['id']}/logs/", json={"amount": 1})
            check(
                "a record ends the wait",
                client.get(f"/cultivation/habits/{due['id']}").json()["today"]["pending"] is False,
            )
        stats = client.get("/cultivation/stats", params={"days": 14})
        body = stats.json()
        check("combined statistics served", stats.status_code == 200 and len(body["daily"]) == 14, stats.text[:200])
        check(
            "statistics list active habits with their tracker colour field",
            work_id in {h["id"] for h in body["habits"]} and all("color" in h for h in body["habits"]),
            str([h.get("id") for h in body["habits"]]),
        )
        check(
            "statistics count the warning",
            body["summary"]["rates"]["7"]["warnings"] >= 1,
            str(body["summary"]["rates"]["7"]),
        )
        check("days are bounded", client.get("/cultivation/stats", params={"days": 2}).status_code == 422)

        lost = json.loads(json.dumps(exported))
        lost["trackers"][0]["type"] = "mystery"
        fourth = TestClient(app)
        fourth.post(
            "/auth/register", json={"username": "fourth", "email": "fourth@example.com", "password": "fourth-password"}
        )
        preview = fourth.post(
            "/import/",
            params={"mode": "merge", "dry_run": "true"},
            files={"file": ("b.json", json.dumps(lost), "application/json")},
        ).json()
        check(
            "preview warns that a habit loses its tracker",
            any("трекер не знайдено" in w for w in preview["warnings"]),
            str(preview["warnings"]),
        )

        later = fourth.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Later",
                    "stage": "formation",
                    "start_date": (local_today + timedelta(days=2)).isoformat(),
                },
                "reason": "starts later",
            },
        ).json()
        later_map = fourth.get(f"/trackers/{later['tracker']['id']}/analytics").json()["build_heatmap"]
        check(
            "a habit that has not started yet still has a map of day states",
            later_map["day_states"] is True
            and not any(cell["status"] for week in later_map["columns"] for cell in week),
            str(later_map.get("day_states")),
        )
        plain = fourth.post(
            "/trackers/", json={"name": "Read", "category": "Learning", "type": "build", "unit": "Pages"}
        ).json()
        plain_map = fourth.get(f"/trackers/{plain['id']}/analytics").json()["build_heatmap"]
        check(
            "a plain tracker keeps the regularity map",
            plain_map["day_states"] is False,
            str(plain_map.get("day_states")),
        )

        begun = (local_today - timedelta(days=11)).isoformat()
        reading = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "reason": "x",
                "effective_from": begun,
                "spec": {"name": "Read", "stage": "formation", "start_date": begun},
            },
        ).json()
        for back_days in range(1, 11):
            client.post(
                f"/cultivation/habits/{reading['id']}/marks",
                json={
                    "date": (local_today - timedelta(days=back_days)).isoformat(),
                    "status": "success",
                    "reason": "read",
                },
            )
        reading = client.get(f"/cultivation/habits/{reading['id']}").json()
        check(
            "ten good days move the habit to stabilization by themselves",
            reading["stage"] == "stabilization" and reading["stage_changes"][-1]["auto"] is True,
            str(reading["stage_changes"]),
        )
        undone = client.post(
            f"/cultivation/habits/{reading['id']}/stage", json={"stage": "planned", "reason": "not yet"}
        )
        after = client.get(f"/cultivation/habits/{reading['id']}").json()
        check(
            "a stage the criteria would leave at once is refused and leaves no version",
            undone.status_code == 409
            and "Формування" in undone.json()["detail"]
            and len(after["versions"]) == len(reading["versions"]),
            undone.text[:200],
        )
        again = client.post(
            f"/cultivation/habits/{reading['id']}/stage", json={"stage": "formation", "reason": "start over"}
        )
        check(
            "a stage set by hand begins a new attempt that ignores the earlier days",
            again.status_code == 201
            and again.json()["stage"] == "formation"
            and again.json()["attempt"]["start"] == local_today.isoformat()
            and again.json()["attempt"]["formation_since"] == local_today.isoformat()
            and again.json()["recommendation"] is None,
            again.text[:300],
        )
        soon = client.post(
            "/cultivation/habits", json={"kind": "boolean", "reason": "x", "spec": {"name": "Run", "stage": "planned"}}
        )
        check("a planned habit without a future start date is refused", soon.status_code == 422, soon.text[:200])
        later = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "reason": "x",
                "spec": {
                    "name": "Run",
                    "stage": "planned",
                    "start_date": (local_today + timedelta(days=3)).isoformat(),
                },
            },
        )
        check(
            "a planned habit with a future start date waits for it",
            later.status_code == 201 and later.json()["stage"] == "planned",
            later.text[:200],
        )
        for made in (reading, later.json() if later.status_code == 201 else None):
            if made:
                client.post(f"/cultivation/habits/{made['id']}/archive")

        # Levels: a ladder, a synthetic integrated habit, moves up and down.
        begin = local_today - timedelta(days=50)
        rungs = [
            {
                "name": "Base",
                "level": {"bed_by": "23:30", "wake_by": "08:00", "min_sleep_h": 7},
                "minimum": {"wake_by": "09:00", "min_sleep_h": 5.5},
            },
            {"name": "Firm", "level": {"bed_by": "23:00", "wake_by": "07:30", "min_sleep_h": 7}},
        ]
        ladder_habit = client.post(
            "/cultivation/habits",
            json={
                "kind": "sleep",
                "reason": "ladder",
                "effective_from": begin.isoformat(),
                "spec": {
                    "name": "Steps",
                    "stage": "formation",
                    "start_date": begin.isoformat(),
                    "level": rungs[0]["level"],
                    "minimum": rungs[0]["minimum"],
                    "levels": rungs,
                    "current_level": 1,
                },
            },
        )
        check("a habit with a ladder is created", ladder_habit.status_code == 201, ladder_habit.text[:300])
        lid = ladder_habit.json()["id"]
        first = ladder_habit.json()
        check(
            "ladder output of a fresh habit",
            first["ladder"]["current"] == 1
            and first["ladder"]["count"] == 2
            and first["ladder"]["levels"][0]["requirement"] == "відбій ≤ 23:30, підйом ≤ 08:00, ≥ 7 год"
            and first["ladder"]["levels"][1]["name"] == "Firm"
            and first["ladder"]["upgrade_blocker"] == "Формування провалено — потрібне рішення"  # 50 days in formation
            and not first["ladder"]["can_upgrade"]
            and first["level_changes"] == [],
            str(first["ladder"]),
        )
        early = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "up", "reason": "too early"})
        check(
            "up on a habit that is not integrated is refused and leaves no version",
            early.status_code == 409
            and early.json()["detail"] == "Підвищити рівень можна лише інтегрованій звичці"
            and len(client.get(f"/cultivation/habits/{lid}").json()["versions"]) == 1,
            early.text[:200],
        )
        for back_days in range(1, 51):
            client.post(
                f"/cultivation/habits/{lid}/marks",
                json={
                    "date": (local_today - timedelta(days=back_days)).isoformat(),
                    "status": "fail" if back_days == 30 else "success",
                    "reason": "mark",
                },
            )
        made = client.get(f"/cultivation/habits/{lid}").json()
        if made["stage"] != "integrated":
            by_hand_up = client.post(
                f"/cultivation/habits/{lid}/stage", json={"stage": "integrated", "reason": "synthetic history"}
            )
            check("the synthetic habit is put on integrated", by_hand_up.status_code == 201, by_hand_up.text[:300])
        made = client.get(f"/cultivation/habits/{lid}").json()
        check(
            "the integrated habit may go up",
            made["stage"] == "integrated"
            and made["ladder"]["can_upgrade"]
            and made["ladder"]["upgrade_blocker"] is None,
            str((made["stage"], made["ladder"])),
        )
        down_first = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "down", "reason": "no"})
        check(
            "down at the first level is refused",
            down_first.status_code == 409 and down_first.json()["detail"] == "Звичка вже на першому рівні",
            down_first.text[:200],
        )
        no_consent = agent.post(
            f"/cultivation/habits/{lid}/level",
            headers=headers,
            json={"direction": "up", "reason": "agent thinks so"},
        )
        check(
            "a token without confirmed_by_user cannot change the level",
            no_consent.status_code == 409
            and len(client.get(f"/cultivation/habits/{lid}").json()["versions"]) == len(made["versions"]),
            no_consent.text[:200],
        )
        before_levels = len(made["versions"])
        upgraded = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "up", "reason": "ready"})
        up = upgraded.json()
        check(
            "up makes level 2 and copies the rung into the passport",
            upgraded.status_code == 201
            and len(up["versions"]) == before_levels + 1
            and up["passport"]["current_level"] == 2
            and up["passport"]["level"] == rungs[1]["level"]
            and "minimum" not in up["passport"]
            and "tolerance" not in up["passport"]
            and up["passport"]["levels"] == rungs,
            upgraded.text[:400],
        )
        check(
            "an upgrade starts the new level in formation and keeps the rank level",
            up["stage"] == "formation"
            and up["stage_changes"][-1]["to"] == "formation"
            and up["stage_changes"][-1]["auto"] is False
            and up["rank_level"] == 1
            and up["attempt"]["start"] == local_today.isoformat()
            and up["attempt"]["level"] == 2
            and up["attempt"]["formation_since"] == local_today.isoformat()
            and up["attempt"]["days"] == 14
            and up["attempt"]["day"] == 1
            and up["attempt"]["failed_on"] is None
            and up["attempt"]["action"] is None
            and made["rank_level"] == 1,
            str((up["stage_changes"][-1], up["attempt"], up["rank_level"])),
        )
        check(
            "ladder and level changes show the move",
            up["ladder"]["current"] == 2
            and [x["current"] for x in up["ladder"]["levels"]] == [False, True]
            and up["ladder"]["can_downgrade"]
            and not up["ladder"]["can_upgrade"]
            and up["ladder"]["upgrade_blocker"] == "Наступного рівня в паспорті немає"
            and up["level_changes"]
            == [
                {
                    "date": local_today.isoformat(),
                    "from": 1,
                    "to": 2,
                    "reason": "ready",
                    "author": "user",
                    "auto": False,
                }
            ],
            str((up["ladder"], up["level_changes"])),
        )
        check(
            "versions hide the stage_set flag",
            all(cv.STAGE_SET not in v["spec"] for v in up["versions"]),
            str([v["spec"].keys() for v in up["versions"]][-2:]),
        )
        compact = next(h for h in client.get("/cultivation/habits").json() if h["id"] == lid)
        check("the compact habit carries the ladder", compact["ladder"] == up["ladder"], str(compact.get("ladder")))
        check(
            "the compact habit carries the attempt and the rank level",
            compact["attempt"] == up["attempt"] and compact["rank_level"] == up["rank_level"],
            str((compact.get("attempt"), compact.get("rank_level"))),
        )
        late_night = client.post(
            f"/cultivation/habits/{lid}/sleep",
            json={
                "bedtime": f"{(local_today - timedelta(days=1)).isoformat()}T23:30:00",
                "wake": f"{local_today.isoformat()}T07:00:00",
            },
        )
        check(
            "a night after the move is judged by the harder rung",
            late_night.status_code == 201 and late_night.json()["day"]["status"] == "fail",
            late_night.text[:300],
        )
        exported_levels = client.get("/export/?data_type=all&format=json").json()
        fifth = TestClient(app)
        fifth.post(
            "/auth/register", json={"username": "fifth", "email": "fifth@example.com", "password": "fifth-password"}
        )
        round_trip = restore(fifth, exported_levels)
        check("an export with levels imports", round_trip.status_code == 200, round_trip.text[:300])
        back_home = next((h for h in fifth.get("/cultivation/habits").json() if h["name"] == "Steps"), None)
        restored_levels = fifth.get(f"/cultivation/habits/{back_home['id']}").json() if back_home else {}
        check(
            "export and import keep levels and current_level",
            restored_levels.get("passport", {}).get("levels") == rungs
            and restored_levels["passport"].get("current_level") == 2
            and restored_levels["ladder"]["current"] == 2
            and restored_levels["stage"] == "formation"
            and restored_levels["attempt"]["start"] == local_today.isoformat(),
            str(restored_levels.get("passport")),
        )
        again_up = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "up", "reason": "more"})
        check(
            "up at the last rung is refused",
            again_up.status_code == 409 and again_up.json()["detail"] == "Наступного рівня в паспорті немає",
            again_up.text[:200],
        )
        stepped_down = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "down", "reason": "too hard"})
        down = stepped_down.json()
        check(
            "down returns to level 1 with its fields",
            stepped_down.status_code == 201
            and down["passport"]["current_level"] == 1
            and down["passport"]["level"] == rungs[0]["level"]
            and down["passport"]["minimum"] == rungs[0]["minimum"]
            and [c["to"] for c in down["level_changes"]] == [2, 1]
            and down["stage"] == "integrated"
            and down["rank_level"] == 1
            and down["attempt"]["start"] == local_today.isoformat()
            and down["attempt"]["formation_since"] is None,
            stepped_down.text[:400],
        )
        down_again = client.post(f"/cultivation/habits/{lid}/level", json={"direction": "down", "reason": "no"})
        check("down at level 1 is refused again", down_again.status_code == 409, down_again.text[:200])

        def edit(patch: dict):
            return client.post(f"/cultivation/habits/{lid}/versions", json={"patch": patch, "reason": "edit"})

        skipped = edit({"current_level": 2})
        check(
            "a passport edit cannot move the level",
            skipped.status_code == 409 and skipped.json()["detail"] == cv.LEVEL_MOVE_REFUSED,
            skipped.text[:200],
        )
        softer = [{**rungs[0], "tolerance": {"wake_by": "10:15"}}, rungs[1]]
        edited = edit({"levels": softer})
        check(
            "editing the current rung changes the passport's own fields",
            edited.status_code == 201 and edited.json()["passport"]["tolerance"] == {"wake_by": "10:15"},
            edited.text[:300],
        )
        mirrored = edit({"minimum": {"wake_by": "10:30"}})  # a merge patch: min_sleep_h stays
        mirrored_spec = mirrored.json().get("passport", {})
        check(
            "editing the passport's own fields is written into the current rung",
            mirrored.status_code == 201
            and mirrored_spec["levels"][0]["minimum"] == {"wake_by": "10:30", "min_sleep_h": 5.5}
            and mirrored_spec["levels"][1] == rungs[1],
            mirrored.text[:300],
        )
        dropped = edit({"levels": None})
        dropped_spec = dropped.json().get("passport", {})
        check(
            "removing the ladder keeps the current requirement",
            dropped.status_code == 201
            and "levels" not in dropped_spec
            and "current_level" not in dropped_spec
            and dropped_spec["minimum"] == {"wake_by": "10:30", "min_sleep_h": 5.5},
            dropped.text[:300],
        )
        high_start = edit({"levels": rungs, "current_level": 2})
        check(
            "a new ladder starts at level 1",
            high_start.status_code == 409 and high_start.json()["detail"] == cv.NEW_LADDER_AT_ONE,
            high_start.text[:200],
        )
        client.post(f"/cultivation/habits/{lid}/archive")

        made = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "spec": {
                    "name": "Ladder at creation",
                    "level": {"done_by": "18:00"},
                    "levels": [{"level": {"done_by": "18:00"}}, {"level": {"done_by": "17:00"}}],
                    "current_level": 2,
                },
                "reason": "created on level 2",
            },
        )
        check(
            "a habit created on a rung takes that rung's requirement",
            made.status_code == 201 and made.json()["passport"]["level"] == {"done_by": "17:00"},
            made.text[:300],
        )
        if made.status_code == 201:
            client.post(f"/cultivation/habits/{made.json()['id']}/archive")

        # Attempts: a short formation window runs out on its own; a ladder habit falls back.
        long_ago = local_today - timedelta(days=12)
        steps_ = [{"level": {"done_by": "18:00"}}, {"level": {"done_by": "17:00"}}]
        brief = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "reason": "short window",
                "effective_from": long_ago.isoformat(),
                "spec": {
                    "name": "Short",
                    "stage": "formation",
                    "start_date": long_ago.isoformat(),
                    "stabilization": {"formation_days": 3},
                },
            },
        )
        brief_id = brief.json()["id"]
        out = brief.json()["attempt"]
        check(
            "a formation past its window is flagged failed on the last day",
            out["failed_on"] == (long_ago + timedelta(days=2)).isoformat()
            and out["action"] == "new_attempt"
            and out["fallback_level"] is None
            and out["deadline"] == (long_ago + timedelta(days=2)).isoformat()
            and out["days"] == 3
            and out["day"] == 13
            and out["start"] == long_ago.isoformat()
            and brief.json()["stage"] == "formation"
            and brief.json()["recommendation"] is None,
            str(out),
        )
        fresh = client.post(
            "/cultivation/habits",
            json={"kind": "boolean", "reason": "new", "spec": {"name": "Fresh", "stage": "formation"}},
        ).json()
        running = client.post(
            f"/cultivation/habits/{fresh['id']}/attempt", json={"reason": "again", "confirmed_by_user": True}
        )
        check(
            "a new attempt is refused while the current one runs",
            running.status_code == 409 and running.json()["detail"] == "Спроба ще триває",
            running.text[:200],
        )
        unconfirmed = agent.post(f"/cultivation/habits/{brief_id}/attempt", headers=headers, json={"reason": "go"})
        check(
            "a token needs the user's confirmation for a new attempt",
            unconfirmed.status_code == 409 and "confirmed_by_user" in unconfirmed.json()["detail"],
            unconfirmed.text[:200],
        )
        read_only = agent.post(
            f"/cultivation/habits/{brief_id}/attempt",
            headers={"Authorization": f"Bearer {read_token}"},
            json={"reason": "go", "confirmed_by_user": True},
        )
        check("a read-only token cannot start an attempt", read_only.status_code == 403, read_only.text[:200])
        restarted = client.post(f"/cultivation/habits/{brief_id}/attempt", json={"reason": "second try"})
        again_out = restarted.json().get("attempt", {})
        check(
            "a new attempt after the failure restarts the formation window",
            restarted.status_code == 201
            and restarted.json()["stage"] == "formation"
            and again_out["failed_on"] is None
            and again_out["action"] is None
            and again_out["start"] == local_today.isoformat()
            and again_out["formation_since"] == local_today.isoformat()
            and again_out["deadline"] == (local_today + timedelta(days=2)).isoformat()
            and restarted.json()["versions"][-1]["reason"] == "second try",
            restarted.text[:300],
        )
        client.post(f"/cultivation/habits/{brief_id}/archive")
        client.post(f"/cultivation/habits/{fresh['id']}/archive")

        rank_habit = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "reason": "ladder",
                "effective_from": long_ago.isoformat(),
                "spec": {
                    "name": "Fallback",
                    "stage": "integrated",
                    "start_date": long_ago.isoformat(),
                    "level": steps_[0]["level"],
                    "levels": steps_,
                    "current_level": 1,
                    "stabilization": {"formation_days": 2},
                },
            },
        )
        rid = rank_habit.json()["id"]
        climbed = client.post(
            f"/cultivation/habits/{rid}/level",
            json={"direction": "up", "reason": "try", "effective_from": (local_today - timedelta(days=10)).isoformat()},
        )
        hard = climbed.json()
        check(
            "a harder level that ran out of time offers the fallback and keeps the rank level",
            climbed.status_code == 201
            and hard["stage"] == "formation"
            and hard["attempt"]["failed_on"] == (local_today - timedelta(days=9)).isoformat()
            and hard["attempt"]["action"] == "fallback"
            and hard["attempt"]["fallback_level"] == 1
            and hard["attempt"]["level"] == 2
            and hard["rank_level"] == 1,
            str((hard.get("attempt"), hard.get("rank_level"))),
        )
        above = client.post(f"/cultivation/habits/{rid}/attempt", json={"reason": "retry"})
        check(
            "above level 1 a failed attempt cannot restart, only fall back",
            above.status_code == 409
            and above.json()["detail"] == "Вище рівня 1 провалена спроба повертає на попередній рівень"
            and len(client.get(f"/cultivation/habits/{rid}").json()["versions"]) == len(hard["versions"]),
            above.text[:200],
        )
        fell = client.post(f"/cultivation/habits/{rid}/level", json={"direction": "down", "reason": "too hard"})
        soft = fell.json()
        check(
            "the fallback after a failed attempt puts the habit back in stabilization on the easier level",
            fell.status_code == 201
            and soft["stage"] == "stabilization"
            and soft["passport"]["current_level"] == 1
            and soft["rank_level"] == 0
            and soft["attempt"]["failed_on"] is None
            and soft["attempt"]["start"] == local_today.isoformat(),
            fell.text[:300],
        )
        forged = client.post(
            f"/cultivation/habits/{rid}/versions",
            json={"patch": {"current_level": 2, cv.STAGE_SET: True}, "reason": "sneaky"},
        )
        check("a passport edit cannot fake a level change", forged.status_code == 409, forged.text[:200])
        client.post(f"/cultivation/habits/{rid}/stage", json={"stage": "integrated", "reason": "earned again"})
        client.post(f"/cultivation/habits/{rid}/level", json={"direction": "up", "reason": "again"})
        stripped = client.post(
            f"/cultivation/habits/{rid}/versions", json={"patch": {"levels": None}, "reason": "no ladder"}
        )
        check(
            "removing a ladder above level 1 cannot fake a level change either",
            stripped.status_code == 409 and stripped.json()["detail"] == cv.LEVEL_MOVE_REFUSED,
            stripped.text[:200],
        )
        plain_start = local_today - timedelta(days=5)
        plain = client.post(
            "/cultivation/habits",
            json={
                "kind": "boolean",
                "reason": "plain",
                "effective_from": plain_start.isoformat(),
                "spec": {"name": "Plain", "stage": "formation", "start_date": plain_start.isoformat()},
            },
        ).json()
        flag = client.post(
            f"/cultivation/habits/{plain['id']}/versions",
            json={"patch": {"description": "note", cv.STAGE_SET: True}, "reason": "edit"},
        )
        check(
            "a stage_set flag in a passport edit is overwritten and begins no attempt",
            flag.status_code == 201
            and flag.json()["attempt"]["start"] == plain_start.isoformat()
            and flag.json()["attempt"]["formation_since"] == plain_start.isoformat()
            and len(flag.json()["stage_changes"]) == len(plain["stage_changes"]),
            flag.text[:300],
        )
        client.post(f"/cultivation/habits/{plain['id']}/archive")
        client.post(f"/cultivation/habits/{rid}/archive")

        # Levels by streak: a quit habit whose ladder rises by itself.
        began = local_today - timedelta(days=20)
        streak_rungs = [{"name": "Base"}, {"name": "Week", "streak_days": 7}, {"streak_days": 15}]
        streaker = client.post(
            "/cultivation/habits",
            json={
                "kind": "quit",
                "reason": "streak ladder",
                "effective_from": began.isoformat(),
                "spec": {
                    "name": "Streak",
                    "stage": "formation",
                    "start_date": began.isoformat(),
                    "levels": streak_rungs,
                    "current_level": 1,
                },
            },
        )
        check("a quit habit with a streak ladder and no level requirements is created", streaker.status_code == 201, streaker.text[:300])
        sid = streaker.json()["id"]
        streaked = streaker.json()
        check(
            "the streak raised the level twice by itself, with no stored version",
            streaked["passport"]["current_level"] == 3
            and streaked["ladder"]["current"] == 3
            and len(streaked["versions"]) == 1
            and [(c["to"], c["auto"], c["author"]) for c in streaked["level_changes"]] == [(2, True, "auto"), (3, True, "auto")]
            and streaked["level_changes"][0]["date"] == (began + timedelta(days=6)).isoformat()
            and streaked["level_changes"][0]["reason"] == "Серія без зриву 7 дн. — рівень 2"
            and streaked["attempt"]["start"] == (began + timedelta(days=14)).isoformat()
            and streaked["stage"] == "formation"
            and streaked["ladder"]["auto"] is None
            and streaked["ladder"]["streak"] == 20,
            str((streaked["level_changes"], streaked["attempt"], streaked["ladder"]["streak"])),
        )
        edit_text = client.post(
            f"/cultivation/habits/{sid}/versions", json={"patch": {"description": "note"}, "reason": "describe"}
        )
        edited_streak = edit_text.json()
        check(
            "a passport edit that stores the derived level begins no attempt and is no level change",
            edit_text.status_code == 201
            and edited_streak["passport"]["current_level"] == 3
            and edited_streak["attempt"]["start"] == streaked["attempt"]["start"]
            and edited_streak["level_changes"] == streaked["level_changes"],
            edit_text.text[:300],
        )
        back_one = client.post(f"/cultivation/habits/{sid}/level", json={"direction": "down", "reason": "easier"})
        check(
            "a voluntary step back from the streak level is a new attempt that is earned again",
            back_one.status_code == 201
            and back_one.json()["passport"]["current_level"] == 2
            and back_one.json()["attempt"]["start"] == local_today.isoformat()
            and back_one.json()["level_changes"][-1]["auto"] is False,
            back_one.text[:300],
        )
        client.post(f"/cultivation/habits/{sid}/archive")

        recent = local_today - timedelta(days=5)
        slow = client.post(
            "/cultivation/habits",
            json={
                "kind": "quit",
                "reason": "slow ladder",
                "effective_from": recent.isoformat(),
                "spec": {
                    "name": "Slow",
                    "stage": "integrated",
                    "start_date": recent.isoformat(),
                    "levels": [{"name": "Base"}, {"name": "Month", "streak_days": 30}],
                    "current_level": 1,
                },
            },
        )
        slow_out = slow.json()
        check(
            "the ladder shows the streak and the goal of the next automatic level",
            slow.status_code == 201
            and slow_out["ladder"]["auto"] is True
            and slow_out["ladder"]["streak"] == 5
            and slow_out["ladder"]["next_streak"] == 30
            and slow_out["ladder"]["levels"][1]["requirement"] == "30 дн. без зриву поспіль"
            and slow_out["ladder"]["levels"][1]["streak_days"] == 30
            and slow_out["ladder"]["levels"][1]["name"] == "Month"
            and not slow_out["ladder"]["can_upgrade"],
            str(slow_out.get("ladder")),
        )
        by_hand_up = client.post(f"/cultivation/habits/{slow_out['id']}/level", json={"direction": "up", "reason": "now"})
        check(
            "a level with a streak cannot be raised by hand",
            by_hand_up.status_code == 409
            and by_hand_up.json()["detail"] == "Рівень підвищиться сам після серії 30 дн. без зриву",
            by_hand_up.text[:200],
        )
        def quit_ladder_habit(name: str, days_ago: int, threshold: int = 7):
            start = local_today - timedelta(days=days_ago)
            made_ = client.post(
                "/cultivation/habits",
                json={
                    "kind": "quit",
                    "reason": name,
                    "effective_from": start.isoformat(),
                    "spec": {
                        "name": name,
                        "stage": "formation",
                        "start_date": start.isoformat(),
                        "levels": [{"name": "Base"}, {"streak_days": threshold}],
                        "current_level": 1,
                    },
                },
            )
            return made_.json(), start

        raised, start_a = quit_ladder_habit("Raised", 10)
        up_day = start_a + timedelta(days=6)
        check(
            "the streak ladder habit rose on the seventh clean day",
            raised["passport"]["current_level"] == 2
            and raised["attempt"]["start"] == up_day.isoformat()
            and raised["ladder"]["streak"] == 10,
            str((raised.get("attempt"), raised["ladder"])),
        )
        edit_on = client.post(
            f"/cultivation/habits/{raised['id']}/versions",
            json={"patch": {"description": "note"}, "reason": "edit", "effective_from": up_day.isoformat()},
        )
        edited_on = edit_on.json()
        check(
            "an edit on the day of the automatic level keeps the level and the streak",
            edit_on.status_code == 201
            and edited_on["passport"]["current_level"] == 2
            and edited_on["ladder"]["streak"] == 10
            and edited_on["attempt"]["start"] == up_day.isoformat()
            and [c["auto"] for c in edited_on["level_changes"]] == [True],
            edit_on.text[:300],
        )
        stage_on_day = client.post(
            f"/cultivation/habits/{raised['id']}/stage",
            json={"stage": "stabilization", "reason": "by hand", "effective_from": (up_day + timedelta(days=1)).isoformat()},
        )
        staged_on = stage_on_day.json()
        check(
            "a stage set by hand the next day keeps the level and the streak too",
            stage_on_day.status_code == 201
            and staged_on["passport"]["current_level"] == 2
            and staged_on["ladder"]["streak"] == 10
            and [c["auto"] for c in staged_on["level_changes"]] == [True]
            and staged_on["stage"] == "stabilization",
            stage_on_day.text[:300],
        )
        moved_level = client.post(
            f"/cultivation/habits/{raised['id']}/versions",
            json={"patch": {"current_level": 1}, "reason": "sneaky"},
        )
        check(
            "a passport edit cannot change the level of a streak ladder",
            moved_level.status_code == 409 and moved_level.json()["detail"] == cv.LEVEL_MOVE_REFUSED,
            moved_level.text[:200],
        )
        client.post(f"/cultivation/habits/{raised['id']}/archive")

        lowered, start_b = quit_ladder_habit("Lowered", 10)
        up_b = start_b + timedelta(days=6)
        stepped = client.post(
            f"/cultivation/habits/{lowered['id']}/level",
            json={"direction": "down", "reason": "easier", "effective_from": up_b.isoformat()},
        )
        stepped_out = stepped.json()
        check(
            "a step back on the day of the automatic level sticks and the streak restarts that day",
            stepped.status_code == 201
            and stepped_out["passport"]["current_level"] == 1
            and stepped_out["ladder"]["streak"] == 4
            and stepped_out["attempt"]["start"] == up_b.isoformat()
            and [(c["from"], c["to"], c["auto"]) for c in stepped_out["level_changes"]] == [(2, 1, False)]
            and stepped_out["level_changes"][0]["date"] == up_b.isoformat(),
            str((stepped_out["passport"]["current_level"], stepped_out["ladder"]["streak"], stepped_out["attempt"], stepped_out["level_changes"])),
        )
        client.post(f"/cultivation/habits/{lowered['id']}/archive")

        later, start_c = quit_ladder_habit("Later", 10)
        client.post(
            f"/cultivation/habits/{later['id']}/versions",
            json={"patch": {"description": "note"}, "reason": "edit", "effective_from": (start_c + timedelta(days=8)).isoformat()},
        )
        relapse = client.post(
            f"/cultivation/habits/{later['id']}/marks",
            json={"date": (start_c + timedelta(days=3)).isoformat(), "status": "fail", "reason": "slip"},
        )
        after_relapse = client.get(f"/cultivation/habits/{later['id']}").json()
        check(
            "a relapse added afterwards does not turn an earlier edit into a manual level up",
            relapse.status_code == 201
            and after_relapse["passport"]["current_level"] == 1
            and after_relapse["level_changes"] == []
            and after_relapse["attempt"]["start"] == start_c.isoformat(),
            str((after_relapse["level_changes"], after_relapse["attempt"])),
        )
        client.post(f"/cultivation/habits/{later['id']}/archive")

        lates = local_today - timedelta(days=20)
        tall = client.post(
            "/cultivation/habits",
            json={
                "kind": "quit",
                "reason": "three rungs",
                "effective_from": lates.isoformat(),
                "spec": {
                    "name": "Tall",
                    "stage": "formation",
                    "start_date": lates.isoformat(),
                    "levels": [{"name": "Base"}, {"streak_days": 7}, {"streak_days": 14}],
                    "current_level": 1,
                },
            },
        ).json()
        step_down = client.post(f"/cultivation/habits/{tall['id']}/level", json={"direction": "down", "reason": "easier"})
        for n in (5, 10, 15):
            client.post(
                f"/cultivation/habits/{tall['id']}/marks",
                json={"date": (lates + timedelta(days=n)).isoformat(), "status": "fail", "reason": "slip"},
            )
        tall_after = client.get(f"/cultivation/habits/{tall['id']}").json()
        check(
            "late relapses cannot turn a step back into a rise onto an automatic level",
            tall["passport"]["current_level"] == 3
            and step_down.status_code == 201
            and step_down.json()["passport"]["current_level"] == 2
            and tall_after["passport"]["current_level"] == 1
            and all(c["to"] < c["from"] or c["auto"] for c in tall_after["level_changes"]),
            str((tall_after["passport"]["current_level"], tall_after["level_changes"])),
        )
        client.post(f"/cultivation/habits/{tall['id']}/archive")

        switching, start_s = quit_ladder_habit("Switching", 10)
        manual_ladder = client.post(
            f"/cultivation/habits/{switching['id']}/versions",
            json={"patch": {"levels": [{"name": "Base"}, {"name": "Top"}]}, "reason": "manual ladder"},
        )
        manual_out = manual_ladder.json()
        check(
            "switching a streak ladder to a manual one keeps the level and begins no attempt",
            manual_ladder.status_code == 201
            and manual_out["passport"]["current_level"] == 2
            and manual_out["attempt"]["start"] == (start_s + timedelta(days=6)).isoformat()
            and [c["auto"] for c in manual_out["level_changes"]] == [True],
            manual_ladder.text[:300],
        )
        client.post(f"/cultivation/habits/{switching['id']}/archive")

        pausing, _start_p = quit_ladder_habit("Pausing", 3)
        pid, ptid = pausing["id"], pausing["tracker"]["id"]
        before_p = len(pausing["versions"])
        stopped = client.put(f"/trackers/{ptid}/stop")
        paused_out = client.get(f"/cultivation/habits/{pid}").json()
        check(
            "stopping the tracker pauses the habit with a version from today",
            stopped.status_code == 200
            and paused_out["paused"] is True
            and len(paused_out["versions"]) == before_p + 1
            and paused_out["versions"][-1]["reason"] == "Звичку призупинено"
            and paused_out["versions"][-1]["effective_from"] == local_today.isoformat()
            and paused_out["versions"][-1]["author"] == "user",
            str(paused_out["versions"][-1:]),
        )
        client.put(f"/trackers/{ptid}/stop")
        check(
            "a second stop adds no version",
            len(client.get(f"/cultivation/habits/{pid}").json()["versions"]) == before_p + 1,
        )
        listed = next(h for h in client.get("/cultivation/habits").json() if h["id"] == pid)
        overview = client.get("/cultivation/overview").json()
        in_overview = [h for key in ("active", "integrated", "planned") for h in overview[key] if h["id"] == pid]
        check(
            "paused shows in the compact habit and in the overview items",
            listed["paused"] is True and len(in_overview) == 1 and in_overview[0]["paused"] is True,
            str(in_overview),
        )
        forced = client.post(
            f"/cultivation/habits/{pid}/versions", json={"patch": {"paused": False, "description": "x"}, "reason": "try"}
        )
        check(
            "a passport edit cannot change the pause",
            forced.status_code == 201 and forced.json()["paused"] is True,
            forced.text[:200],
        )
        exported_p = client.get("/export/?data_type=all&format=json").json()
        seventh = TestClient(app)
        seventh.post(
            "/auth/register", json={"username": "seventh", "email": "seventh@example.com", "password": "seventh-password"}
        )
        restore(seventh, exported_p)
        carried_h = next((h for h in seventh.get("/cultivation/habits").json() if h["name"] == "Pausing"), None)
        check("an export and import keep the pause", bool(carried_h) and carried_h["paused"] is True, str(carried_h))
        client.put(f"/trackers/{ptid}/start")
        resumed = client.get(f"/cultivation/habits/{pid}").json()
        check(
            "starting the tracker resumes the habit on the same stage; a pause of no whole day begins no attempt",
            resumed["paused"] is False
            and resumed["versions"][-1]["reason"] == "Звичку відновлено"
            and resumed["attempt"]["start"] == pausing["attempt"]["start"]  # no whole day was paused
            and resumed["stage"] == paused_out["stage"],
            str(resumed["attempt"]),
        )
        before_r = len(resumed["versions"])
        client.put(f"/trackers/{ptid}/start")
        check("a second start adds no version", len(client.get(f"/cultivation/habits/{pid}").json()["versions"]) == before_r)
        exported_r = client.get("/export/?data_type=all&format=json").json()
        resume_spec = next(h for h in exported_r["cultivation"]["habits"] if h["id"] == pid)["versions"][-1]["spec"]
        check(
            "the resume version is no by-hand stage version",
            resume_spec.get("paused") is False and resume_spec.get("stage_set") is False,
            str(resume_spec),
        ) if "cultivation" in exported_r else None
        shown_passport = client.get(f"/cultivation/habits/{pid}").json()["passport"]
        check("the passport shown hides the pause key", "paused" not in shown_passport)
        read_token_p = client.post("/developer/tokens", json={"name": "reader2", "scope": "read"}).json()["token"]
        read_stop = agent.put(f"/trackers/{ptid}/stop", headers={"Authorization": f"Bearer {read_token_p}"})
        check("a read-only token cannot stop a tracker", read_stop.status_code == 403, read_stop.text[:200])
        client.patch(f"/trackers/{ptid}/", json={"is_active": False})
        check(
            "changing is_active through the tracker patch pauses the habit too",
            client.get(f"/cultivation/habits/{pid}").json()["paused"] is True,
        )
        client.patch(f"/trackers/{ptid}/", json={"is_active": True})
        client.put(f"/trackers/{ptid}/archive")
        check(
            "archiving the tracker pauses the habit; unarchiving resumes it",
            client.get(f"/cultivation/habits/{pid}").json()["paused"] is True
            and client.put(f"/trackers/{ptid}/unarchive").status_code == 200
            and client.get(f"/cultivation/habits/{pid}").json()["paused"] is False,
        )
        stopped_tracker = client.post(
            "/trackers/", json={"name": "Idle", "category": "Other", "type": "quit"}
        ).json()
        client.put(f"/trackers/{stopped_tracker['id']}/stop")
        on_stopped = client.post(
            "/cultivation/habits",
            json={
                "kind": "quit",
                "reason": "on a stopped tracker",
                "tracker_id": stopped_tracker["id"],
                "spec": {"name": "Idle habit", "stage": "formation"},
            },
        )
        check(
            "a habit created on a stopped tracker starts paused",
            on_stopped.status_code == 201 and on_stopped.json()["paused"] is True
            and on_stopped.json()["attempt"]["deadline"] is None and on_stopped.json()["recommendation"] is None,
            on_stopped.text[:200],
        )
        client.post(f"/cultivation/habits/{on_stopped.json()['id']}/archive")
        client.put(f"/trackers/{stopped_tracker['id']}/start")
        client.post(f"/cultivation/habits/{on_stopped.json()['id']}/unarchive")
        check(
            "unarchiving a habit brings its pause in step with the tracker",
            client.get(f"/cultivation/habits/{on_stopped.json()['id']}").json()["paused"] is False,
        )
        before_r = len(client.get(f"/cultivation/habits/{pid}").json()["versions"])
        client.post(f"/cultivation/habits/{pid}/archive")
        client.put(f"/trackers/{ptid}/stop")
        gone = client.get(f"/cultivation/habits/{pid}").json()
        check(
            "stopping the tracker of an archived habit adds no version",
            len(gone["versions"]) == before_r and gone["paused"] is False,
        )

        def refused_ladder(kind: str, rung: dict) -> int:
            return client.post(
                "/cultivation/habits",
                json={
                    "kind": kind,
                    "reason": "no streak here",
                    "spec": {"name": "Bad", "stage": "formation", "levels": [{"level": {}}, rung], "current_level": 1},
                },
            ).status_code

        check(
            "streak_days on a rung of any other kind is refused",
            refused_ladder("boolean", {"level": {}, "streak_days": 7}) == 422
            and refused_ladder("build", {"level": {"min_amount": 2}, "streak_days": 7}) == 422
            and refused_ladder("sleep", {"level": {"wake_by": "08:00"}, "streak_days": 7}) == 422
            and refused_ladder("quit", {"streak_days": 7.0}) == 422
            and refused_ladder("quit", {"streak_days": True}) == 422
            and refused_ladder("quit", {"streak_days": 7}) == 201,
        )
        sixth = TestClient(app)
        sixth.post(
            "/auth/register", json={"username": "sixth", "email": "sixth@example.com", "password": "sixth-password"}
        )
        carried = restore(sixth, client.get("/export/?data_type=all&format=json").json())
        carried_habit = next((h for h in sixth.get("/cultivation/habits").json() if h["name"] == "Slow"), None)
        carried_full = sixth.get(f"/cultivation/habits/{carried_habit['id']}").json() if carried_habit else {}
        check(
            "an export with streak rungs imports and keeps them",
            carried.status_code == 200
            and carried_full.get("passport", {}).get("levels") == [{"name": "Base"}, {"name": "Month", "streak_days": 30}]
            and carried_full["ladder"]["next_streak"] == 30,
            str(carried_full.get("passport")),
        )
        client.post(f"/cultivation/habits/{slow_out['id']}/archive")

        print("\n[5x] Timers")
        timed = TestClient(app)
        timed.post("/auth/register", json={"username": "timed", "email": "timed@example.com", "password": "timed-pass"})
        timed.patch("/auth/me", json={"timezone": "Europe/Kyiv"})
        t_today = datetime.now(TZ).date()

        def timed_habit(name: str, unit: str, goal: float, since: date, stage: str = "formation") -> dict:
            return timed.post(
                "/cultivation/habits",
                json={
                    "kind": "build",
                    "spec": {
                        "name": name,
                        "unit": unit,
                        "stage": stage,
                        "start_date": since.isoformat(),
                        "level": {"min_amount": goal},
                    },
                    "reason": "timer test",
                    "effective_from": min(since, t_today).isoformat(),
                },
            ).json()

        def set_started(habit_id: int, moment: datetime) -> None:
            with SessionLocal() as session:
                row = session.query(db_models.CultivationTimer).filter_by(habit_id=habit_id).one()
                row.started_at = moment.astimezone(ZoneInfo("UTC"))  # SQLite keeps the wall time as given
                session.commit()

        def set_confirmed(habit_id: int, moment: datetime) -> None:
            with SessionLocal() as session:
                row = session.query(db_models.CultivationTimer).filter_by(habit_id=habit_id).one()
                row.confirmed_at = moment.astimezone(ZoneInfo("UTC"))
                session.commit()

        def set_missed(habit_id: int, moment: datetime) -> None:
            with SessionLocal() as session:
                row = session.query(db_models.CultivationTimer).filter_by(habit_id=habit_id).one()
                row.missed_at = moment.astimezone(ZoneInfo("UTC"))
                session.commit()

        def timer_of(habit_id: int) -> dict:
            return next((t for t in timed.get("/cultivation/timers").json() if t["habit_id"] == habit_id), {})

        def day_of(habit_id: int, day: date) -> dict:
            days = timed.get(f"/cultivation/habits/{habit_id}/days", params={"start": day.isoformat()}).json()
            return next((d for d in days if d["date"] == day.isoformat()), {})

        night_habit = timed_habit("Night run", "хв", 30, t_today - timedelta(days=1))
        timed.post(f"/cultivation/habits/{night_habit['id']}/timer/start")
        set_started(night_habit["id"], datetime.combine(t_today - timedelta(days=1), time(23, 40), TZ))
        night_state = timer_of(night_habit["id"])
        night_day = day_of(night_habit["id"], t_today - timedelta(days=1))
        check(
            "a run left going stops at midnight and counts for its own day",
            night_state.get("running") is False
            and night_state.get("logged_minutes") == 0
            and abs(night_day.get("amount", 0) - 20) < 0.01
            and night_day.get("status") == "fail",
            f"{night_state} {night_day}",
        )

        focus = timed_habit("Focus", "хв", 30, t_today)
        pages = timed_habit("Pages", "pages", 30, t_today)
        planned_timer = timed_habit("Tomorrow", "хв", 30, t_today + timedelta(days=1), "planned")
        listed = [t["habit_id"] for t in timed.get("/cultivation/timers").json()]
        check(
            "only habits counted in time have a timer",
            focus["id"] in listed
            and pages["id"] not in listed
            and timed.post(f"/cultivation/habits/{pages['id']}/timer/start").status_code == 400,
            str(listed),
        )
        check(
            "a future habit's timer cannot be started",
            planned_timer["id"] not in listed
            and timed.post(f"/cultivation/habits/{planned_timer['id']}/timer/start").status_code == 409,
        )
        parallel = timed_habit("Parallel start", "хв", 30, t_today)
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(
                workers.map(lambda _: timed.post(f"/cultivation/habits/{parallel['id']}/timer/start"), range(4))
            )
        check(
            "simultaneous first starts open a single run",
            sorted(r.status_code for r in results) == [200, 409, 409, 409],
        )
        timed.post(f"/cultivation/habits/{parallel['id']}/timer/pause")
        first_start = timed.post(f"/cultivation/habits/{focus['id']}/timer/start")
        check(
            "a timer starts once",
            first_start.status_code == 200
            and first_start.json()["running"] is True
            and first_start.json()["goal_minutes"] == 30
            and timed.post(f"/cultivation/habits/{focus['id']}/timer/start").status_code == 409,
            first_start.text[:200],
        )
        check(
            "another user cannot see the timer",
            other.get(f"/cultivation/habits/{focus['id']}/timer").status_code == 404,
        )
        fractional = timed_habit("Fractional", "хв", 30, t_today)
        below = timed.put(f"/cultivation/habits/{fractional['id']}/timer", json={"minutes": 29.999}).json()
        check(
            "a value just below the goal is not rounded to completion",
            below.get("logged_minutes") == 29.999 and below.get("done") is False,
        )
        if time(1, 0) <= datetime.now(TZ).time() <= time(23, 0):
            set_started(focus["id"], datetime.now(TZ) - timedelta(minutes=10))
            paused = timed.post(f"/cultivation/habits/{focus['id']}/timer/pause").json()
            check(
                "a pause writes the run to the day",
                paused["running"] is False
                and 9.9 <= paused["logged_minutes"] <= 10.2
                and timed.post(f"/cultivation/habits/{focus['id']}/timer/pause").status_code == 409,
                str(paused),
            )
            focus_view = timed.get(f"/cultivation/habits/{focus['id']}").json()
            focus_map = timed.get(f"/trackers/{focus['tracker']['id']}/analytics").json()["build_heatmap"]
            focus_cell = {c["date"]: c for week in focus_map["columns"] for c in week}.get(t_today.isoformat(), {})
            check(
                "today below the timer's goal is open, not a failure",
                day_of(focus["id"], t_today).get("status") == "open"
                and focus_view["today"]["day"]["status_label"] == "Триває"
                and focus_view["today"]["pending"] is False
                and focus_view["recovery"]["current_deviation"] is None
                and focus_view["rates"]["30"]["observed_days"] == 0
                and focus_view["rates"]["30"]["counts"]["open"] == 1
                and focus_cell.get("status") == "open",
                f"{focus_view['today']} {focus_view['recovery']} {focus_cell}",
            )
            timed.post(f"/cultivation/habits/{focus['id']}/timer/start")
            set_started(focus["id"], datetime.now(TZ) - timedelta(minutes=40))
            finished = timer_of(focus["id"])
            focus_logs = timed.get(f"/trackers/{focus['tracker']['id']}/logs/").json()
            check(
                "the timer stops at the goal and the day is done",
                finished.get("running") is False
                and finished.get("logged_minutes") == 30
                and finished.get("done") is True
                and day_of(focus["id"], t_today).get("status") == "success"
                and len(focus_logs) == 1,
                f"{finished} {focus_logs}",
            )
            check(
                "a done day cannot be started again",
                timed.post(f"/cultivation/habits/{focus['id']}/timer/start").status_code == 409,
            )
            back = timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 12}).json()
            check(
                "the slider moved back makes the day not done again",
                back["logged_minutes"] == 12
                and back["done"] is False
                and day_of(focus["id"], t_today).get("status") != "success",
                str(back),
            )
            timed.post(f"/cultivation/habits/{focus['id']}/timer/start")
            set_started(focus["id"], datetime.now(TZ) - timedelta(minutes=5))
            moved = timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 25}).json()
            check(
                "a running timer goes on from the slider's value",
                moved["running"] is True and moved["logged_minutes"] == 25 and moved["elapsed_seconds"] < 30,
                str(moved),
            )
            reached = timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 30}).json()
            check(
                "the slider at the goal ends the run",
                reached["running"] is False and reached["done"] is True,
                str(reached),
            )
            cleared = timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 0}).json()
            check(
                "the slider at zero leaves no record",
                cleared["logged_minutes"] == 0
                and timed.get(f"/trackers/{focus['tracker']['id']}/logs/").json() == []
                and day_of(focus["id"], t_today).get("status") == "no_data",
                str(cleared),
            )
            timed.post(f"/trackers/{focus['tracker']['id']}/logs/", json={"amount": 5})
            check(
                "the slider cannot go below records made by hand",
                timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 3}).status_code == 409
                and timed.put(f"/cultivation/habits/{focus['id']}/timer", json={"minutes": 8}).json()["logged_minutes"] == 8,
            )
            from backend.routers import timers as timer_router

            kept = timed_habit("Kept", "хв", 30, t_today)
            timed.post(f"/cultivation/habits/{kept['id']}/timer/start")
            set_started(kept["id"], datetime.now(TZ) - timedelta(minutes=20))
            timed.post(f"/cultivation/habits/{kept['id']}/timer/pause")
            timed.post(f"/cultivation/habits/{kept['id']}/timer/start")
            timed.post(f"/trackers/{kept['tracker']['id']}/logs/", json={"amount": 15})
            kept_state = timer_of(kept["id"])
            check(
                "reaching the goal never lowers the time already recorded",
                kept_state.get("running") is False and 34.9 <= kept_state.get("logged_minutes", 0) <= 35.3,
                str(kept_state),
            )
            raced = timed_habit("Raced", "хв", 30, t_today)
            timed.post(f"/cultivation/habits/{raced['id']}/timer/start")
            set_started(raced["id"], datetime.now(TZ) - timedelta(minutes=5))
            with SessionLocal() as stale:
                stale_habit = stale.get(db_models.CultivatedHabit, raced["id"])
                stale_user = stale.get(db_models.User, stale_habit.user_id)
                stale.query(db_models.CultivationTimer).filter_by(habit_id=raced["id"]).one()
                timed.post(f"/cultivation/habits/{raced['id']}/timer/pause")
                second = timer_router.close_run(stale, stale_user, stale_habit, datetime.now(TZ), force=True)
                stale.commit()
            raced_logs = timed.get(f"/trackers/{raced['tracker']['id']}/logs/").json()
            check(
                "a run is written once even when two requests close it",
                second is False and len(raced_logs) == 1,
                f"{second} {raced_logs}",
            )
            archived = timed_habit("Shelved", "хв", 30, t_today)
            timed.post(f"/cultivation/habits/{archived['id']}/timer/start")
            set_started(archived["id"], datetime.now(TZ) - timedelta(minutes=5))
            timed.post(f"/cultivation/habits/{archived['id']}/archive")
            shelved_logs = timed.get(f"/trackers/{archived['tracker']['id']}/logs/").json()
            stopped = timed_habit("Stopped", "хв", 30, t_today)
            timed.post(f"/cultivation/habits/{stopped['id']}/timer/start")
            set_started(stopped["id"], datetime.now(TZ) - timedelta(minutes=5))
            timed.put(f"/trackers/{stopped['tracker']['id']}/stop")
            stopped_logs = timed.get(f"/trackers/{stopped['tracker']['id']}/logs/").json()
            check(
                "archiving or pausing a habit stops its timer with the run so far",
                [round(log["amount"]) for log in shelved_logs] == [5]
                and [round(log["amount"]) for log in stopped_logs] == [5]
                and timed.get(f"/cultivation/habits/{stopped['id']}/timer").json()["running"] is False,
                f"{shelved_logs} {stopped_logs}",
            )

            def checked_habit(name: str, goal: float) -> dict:
                habit = timed_habit(name, "хв", goal, t_today)
                timed.put(f"/cultivation/habits/{habit['id']}/timer/check", json={"minutes": 20})
                timed.post(f"/cultivation/habits/{habit['id']}/timer/start")
                return habit

            def minutes_until(moment: str | None) -> float:
                return (datetime.fromisoformat(moment) - datetime.now(ZoneInfo("UTC"))).total_seconds() / 60

            plain = timed_habit("Unchecked", "хв", 120, t_today)
            check(
                "the presence check is off until it is set, and only 5–240 minutes",
                timed.get(f"/cultivation/habits/{plain['id']}/timer").json()["check_minutes"] is None
                and timed.put(f"/cultivation/habits/{plain['id']}/timer/check", json={"minutes": 3}).status_code
                == 422
                and timed.put(f"/cultivation/habits/{pages['id']}/timer/check", json={"minutes": 20}).status_code
                == 400
                and timed.put(f"/cultivation/habits/{plain['id']}/timer/check", json={"minutes": 30}).json()[
                    "check_minutes"
                ]
                == 30
                and timed.put(f"/cultivation/habits/{plain['id']}/timer/check", json={"minutes": None}).json()[
                    "check_minutes"
                ]
                is None,
            )
            absent = checked_habit("Absent", 120)
            fresh = timer_of(absent["id"])
            check(
                "a started run asks a full interval later",
                fresh.get("running") is True and 19 < minutes_until(fresh.get("check_at")) <= 20,
                str(fresh),
            )
            set_started(absent["id"], datetime.now(TZ) - timedelta(minutes=30))
            lapsed = timer_of(absent["id"])
            check(
                "an unanswered check stops the run and counts it only up to the question",
                lapsed.get("running") is False
                and abs(lapsed.get("logged_minutes", 0) - 20) < 0.01
                and -11 < minutes_until(lapsed.get("missed_at")) < -9,
                str(lapsed),
            )
            check(
                "a late answer brings no time back",
                timed.post(f"/cultivation/habits/{absent['id']}/timer/confirm").status_code == 409
                and abs(timer_of(absent["id"]).get("logged_minutes", 0) - 20) < 0.01,
            )
            restarted = timed.post(f"/cultivation/habits/{absent['id']}/timer/start").json()
            check(
                "a new start forgets the missed check",
                restarted["running"] is True and restarted["missed_at"] is None,
                str(restarted),
            )

            present = checked_habit("Present", 120)
            set_started(present["id"], datetime.now(TZ) - timedelta(minutes=22))
            waiting = timer_of(present["id"])
            answered = timed.post(f"/cultivation/habits/{present['id']}/timer/confirm").json()
            check(
                "a check waits for its answer, and the answer moves the next one a full interval on",
                waiting.get("running") is True
                and minutes_until(waiting.get("check_at")) < 0 < minutes_until(waiting.get("check_answer_by"))
                and answered["running"] is True
                and 19 < minutes_until(answered["check_at"]) <= 20,
                f"{waiting} {answered}",
            )
            set_started(present["id"], datetime.now(TZ) - timedelta(minutes=50))
            set_confirmed(present["id"], datetime.now(TZ) - timedelta(minutes=27))
            after_answer = timer_of(present["id"])
            check(
                "after an answer the run counts up to the next unanswered question",
                after_answer.get("running") is False and abs(after_answer.get("logged_minutes", 0) - 43) < 0.05,
                str(after_answer),
            )

            forced = checked_habit("Forced", 120)
            set_started(forced["id"], datetime.now(TZ) - timedelta(minutes=40))
            forced_pause = timed.post(f"/cultivation/habits/{forced['id']}/timer/pause").json()
            check(
                "a pause after an unanswered check counts only up to the question",
                abs(forced_pause["logged_minutes"] - 20) < 0.01 and forced_pause["missed_at"] is not None,
                str(forced_pause),
            )
            set_missed(forced["id"], datetime.now(TZ) - timedelta(days=1))
            yesterday_missed = timer_of(forced["id"])
            set_missed(forced["id"], datetime.now(TZ) - timedelta(minutes=1))
            by_hand = timed.put(f"/cultivation/habits/{forced['id']}/timer", json={"minutes": 25}).json()
            check(
                "a missed check is shown only on its day and until the total is set by hand",
                yesterday_missed.get("missed_at") is None and by_hand["missed_at"] is None,
                f"{yesterday_missed} {by_hand}",
            )

            held = checked_habit("Held", 21)
            set_started(held["id"], datetime.now(TZ) - timedelta(minutes=22))
            held_waiting = timer_of(held["id"])
            held_answered = timed.post(f"/cultivation/habits/{held['id']}/timer/confirm").json()
            check(
                "a goal passed while the check waited ends the run at the goal once answered",
                held_waiting.get("running") is True
                and held_answered["running"] is False
                and held_answered["logged_minutes"] == 21
                and held_answered["done"] is True,
                f"{held_waiting} {held_answered}",
            )

            short = checked_habit("Short", 15)
            short_fresh = timer_of(short["id"])
            set_started(short["id"], datetime.now(TZ) - timedelta(minutes=30))
            short_done = timer_of(short["id"])
            check(
                "a goal reached before the check ends the run without asking",
                short_fresh.get("check_at") is None
                and short_done.get("running") is False
                and short_done.get("logged_minutes") == 15
                and short_done.get("done") is True
                and short_done.get("missed_at") is None,
                f"{short_fresh} {short_done}",
            )

        print("\n[5y] Day start")
        early = TestClient(app)
        early.post("/auth/register", json={"username": "early", "email": "early@example.com", "password": "early-pass"})
        check(
            "the day start is a preference from 0 to 6 o'clock",
            early.patch("/auth/me", json={"day_start_hour": 7}).status_code == 422
            and early.patch("/auth/me", json={"day_start_hour": -1}).status_code == 422
            and early.get("/auth/me").json().get("day_start_hour") == 0
            and early.patch("/auth/me", json={"day_start_hour": 5}).json().get("day_start_hour") == 5,
        )
        # A whole-hour zone where it is now 02:xx, so the checks hold at any hour of the run.
        offset = (2 - datetime.now(ZoneInfo("UTC")).hour) % 24
        offset = offset - 24 if offset > 14 else offset
        zone = ZoneInfo(f"Etc/GMT{-offset:+d}" if offset else "Etc/GMT")
        early.patch("/auth/me", json={"timezone": zone.key})
        calendar = datetime.now(zone).date()
        previous = calendar - timedelta(days=1)

        def early_habit(name: str, kind: str, spec: dict) -> dict:
            return early.post(
                "/cultivation/habits",
                json={
                    "kind": kind,
                    "spec": {"name": name, "stage": "formation", "start_date": (calendar - timedelta(days=3)).isoformat(), **spec},
                    "reason": "day start test",
                    "effective_from": (calendar - timedelta(days=3)).isoformat(),
                },
            ).json()

        def early_day(habit_id: int, day: date) -> dict:
            days = early.get(f"/cultivation/habits/{habit_id}/days", params={"start": day.isoformat()}).json()
            return next((d for d in days if d["date"] == day.isoformat()), {})

        walks = early_habit("Walks", "build", {"unit": "кроків", "level": {"min_amount": 100}})
        early.post(f"/trackers/{walks['tracker']['id']}/logs/", json={"amount": 150})
        walks_now = early.get(f"/cultivation/habits/{walks['id']}").json()
        walk_cells = [
            cell
            for week in early.get(f"/trackers/{walks['tracker']['id']}/analytics").json()["build_heatmap"]["columns"]
            for cell in week
            if not cell["is_filler"]
        ]
        check(
            "before the day start it is still yesterday and a log counts for it",
            walks_now["today"]["date"] == previous.isoformat()
            and early_day(walks["id"], previous).get("amount") == 150
            and early_day(walks["id"], previous).get("status") == "success",
            f"{walks_now['today']} {early_day(walks['id'], previous)}",
        )
        check(
            "the tracker's heatmap counts that log on the same day and ends on it",
            walk_cells[-1]["date"] == previous.isoformat() and walk_cells[-1]["amount"] == 150,
            str(walk_cells[-1:]),
        )

        evening = early_habit("Lights out", "boolean", {"level": {"done_by": "21:00"}, "tolerance": {"done_by": "22:00"}})
        early.post(f"/trackers/{evening['tracker']['id']}/logs/", json={"amount": 1})
        evening_now = early.get(f"/cultivation/habits/{evening['id']}").json()
        evening_day = early_day(evening["id"], previous)
        check(
            "an evening habit done in the small hours still counts late for the evening before",
            evening_now["today"]["pending_for"] == previous.isoformat()
            and evening_day.get("first_next_day") is True
            and evening_day.get("status") == "fail",
            f"{evening_now['today']} {evening_day}",
        )

        focus = early_habit("Focus", "build", {"unit": "хв", "level": {"min_amount": 600}})
        early.post(f"/cultivation/habits/{focus['id']}/timer/start")
        with SessionLocal() as session:
            row = session.query(db_models.CultivationTimer).filter_by(habit_id=focus["id"]).one()
            row.started_at = datetime.combine(previous, time(23, 30), zone).astimezone(ZoneInfo("UTC"))
            session.commit()
        focus_timer = next(t for t in early.get("/cultivation/timers").json() if t["habit_id"] == focus["id"])
        check(
            "a timer goes on past midnight until the day start, on its own day",
            focus_timer.get("running") is True and focus_timer.get("date") == previous.isoformat(),
            str(focus_timer),
        )
        early.post(f"/cultivation/habits/{focus['id']}/timer/pause")

        rest = early_habit("Rest", "sleep", {"level": {"wake_by": "09:00", "min_sleep_h": 7}})
        rested = early.post(
            f"/cultivation/habits/{rest['id']}/sleep",
            json={"bedtime": f"{previous.isoformat()}T22:00:00", "wake": f"{calendar.isoformat()}T01:30:00"},
        ).json()
        rest_cells = [
            cell
            for week in early.get(f"/trackers/{rest['tracker']['id']}/analytics").json()["build_heatmap"]["columns"]
            for cell in week
            if not cell["is_filler"]
        ]
        check(
            "a night keeps the morning it ends on, even before the day start, on its heatmap too",
            (rested.get("day") or {}).get("date") == calendar.isoformat()
            and rest_cells[-1]["date"] == calendar.isoformat()
            and rest_cells[-1]["amount"] == 3.5
            and rest_cells[-1].get("status") == "fail",
            f"{rested} {rest_cells[-2:]}",
        )
        # From 02:00 the day has begun, yet the night that ended at 01:30 is still this morning's.
        early.patch("/auth/me", json={"day_start_hour": 2})
        rest_row = next(
            row
            for row in early.get("/dashboard/summary").json()["impact_rows"]
            if row["tracker"]["id"] == rest["tracker"]["id"]
        )
        rest_today = early.get(f"/trackers/{rest['tracker']['id']}/analytics").json()["daily_progress"]
        check(
            "the dashboard counts a night before the day start on the same morning as its tracker",
            rest_today["total"] == 3.5 and rest_row["progress_percentage"] == rest_today["percentage"] > 0,
            f"{rest_row['progress_percentage']} {rest_today}",
        )

        early.patch("/auth/me", json={"day_start_hour": 0})
        check(
            "back at midnight the same log counts for the new day: nothing stored moved",
            early.get(f"/cultivation/habits/{walks['id']}").json()["today"]["date"] == calendar.isoformat()
            and early_day(walks["id"], calendar).get("amount") == 150
            and early_day(walks["id"], previous).get("status") == "no_data",
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print()
    if failures:
        print(f"{len(failures)} CHECK(S) FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("ALL CULTIVATION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
