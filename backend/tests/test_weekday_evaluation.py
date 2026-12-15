"""Run with python -m backend.tests.test_weekday_evaluation."""

import os
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend import cultivation as cv

FRIDAY = date(2026, 11, 13)
SATURDAY = FRIDAY + timedelta(days=1)
SUNDAY = FRIDAY + timedelta(days=2)
MONDAY = FRIDAY + timedelta(days=3)
WEEKDAYS = [1, 2, 3, 4, 5]


def check_evaluation_clocks():
    spec = {
        "name": "Practice",
        "stage": "formation",
        "weekdays": WEEKDAYS,
        "strict_weekdays": True,
        "level": {"min_amount": 60},
        "stabilization": {"formation_days": 2, "min_observed_days": 3},
    }
    versions = [{"id": 1, "effective_from": FRIDAY, "spec": spec}]
    observations = {
        day: cv.Observation(amount=amount, events=1)
        for day, amount in zip((FRIDAY, SATURDAY, SUNDAY, MONDAY), (1, 100, 1, 100))
    }
    days = cv.build_days("build", versions, observations, {}, [], MONDAY)
    assert [day.status for day in days] == ["fail", "off_schedule", "off_schedule", "success"]
    attempts = {}
    cv.staged_versions(versions, days, MONDAY, attempts)
    assert [attempts[day].formation_day for day in (FRIDAY, SATURDAY, SUNDAY, MONDAY)] == [1, 1, 1, 2]
    assert attempts[FRIDAY].deadline == attempts[SUNDAY].deadline == MONDAY
    assert attempts[SUNDAY].failed_on is None and attempts[MONDAY].failed_on == MONDAY
    assert cv.find_episodes(days[:3], versions)[0].elapsed(SUNDAY) == 0
    episode = cv.find_episodes(days, versions)[0]
    assert episode.first_ok == MONDAY and episode.days_to_first_ok == 1 and episode.fail_days == 1
    assert cv.rate(days, 1, SUNDAY)["counts"]["fail"] == 1
    assert cv.rate(days, 2, MONDAY)["success_rate"] == 0.5

    # A rank's credit and a quit ladder's abstinence streak both hold over the weekend.
    integrated = [{**versions[0], "spec": {**spec, "stage": "integrated"}}]
    ranks = cv.simulate_stages(1, integrated, MONDAY)
    assert [(ranks[day].credit, ranks[day].held_days) for day in (FRIDAY, SATURDAY, SUNDAY, MONDAY)] == [
        (1, 1),
        (1, 1),
        (1, 1),
        (1, 2),
    ]
    quit_versions = [{**versions[0], "spec": {**spec, "levels": [{}, {"streak_days": 2}]}}]
    quit_days = cv.build_days(
        "quit", quit_versions, {SATURDAY: cv.Observation(events=1)}, {}, [], MONDAY + timedelta(days=1)
    )
    level_changes = []
    cv.staged_versions(quit_versions, quit_days, MONDAY + timedelta(days=1), level_log=level_changes)
    assert [entry["date"] for entry in level_changes] == [MONDAY.isoformat()]


def check_entry_points():
    from fastapi.testclient import TestClient

    from backend import analytics, time_utils
    from backend.main import app
    from backend.routers import cultivation, logs, trackers

    today = FRIDAY - timedelta(days=7)

    def clock():
        return datetime.combine(today, datetime.min.time(), timezone.utc) + timedelta(hours=18)

    def stamp(day):
        return f"{day}T12:00:00Z"

    with ExitStack() as stack:
        for module in (analytics, time_utils, cultivation, logs, trackers):
            stack.enter_context(patch.object(module, "utcnow", clock))
        client = stack.enter_context(TestClient(app))

        def post(path, payload):
            response = client.post(path, json=payload)
            assert response.is_success, response.text
            return response.json()

        post("/auth/login", {"identifier": "owner@anyhabit.local", "password": "local-test-password"})
        tracker = post(
            "/trackers/",
            {
                "name": "Focus schedule",
                "type": "build",
                "unit": "хв",
                "units_per_amount": 60,
                "start_date": stamp(today),
            },
        )
        track = f"/trackers/{tracker['id']}"
        habit = post(
            "/cultivation/habits",
            {
                "kind": "build",
                "tracker_id": tracker["id"],
                "spec": {"name": "Focus schedule", "weekdays": WEEKDAYS, "level": {"min_amount": 60}},
            },
        )
        path = f"/cultivation/habits/{habit['id']}"

        old_saturday, old_sunday = SATURDAY - timedelta(days=7), SUNDAY - timedelta(days=7)
        today = FRIDAY
        for day, amount in ((old_saturday, 75), (old_sunday, 15), (FRIDAY, 70)):
            post(f"{track}/logs/", {"timestamp": stamp(day), "amount": amount})
        before = {d["date"]: d for d in client.get(f"{path}/days").json()}
        assert [before[str(day)]["status"] for day in (old_saturday, old_sunday, FRIDAY)] == [
            "success",
            "fail",
            "success",
        ]
        old_changes = client.get(path).json()["stage_changes"]
        update = {"effective_from": str(FRIDAY), "reason": "Evaluate the schedule"}
        bad = client.post(f"{path}/versions", json={**update, "patch": {"strict_weekdays": "true"}})
        assert bad.status_code == 422
        changed = post(f"{path}/versions", {**update, "patch": {"strict_weekdays": True}})
        assert changed["passport"]["strict_weekdays"] is True
        assert changed["stage_changes"] == old_changes
        assert changed["passport"]["level"] == {"min_amount": 60}

        today = SATURDAY
        post(f"{track}/logs/", {"timestamp": stamp(SATURDAY), "amount": 90})
        marked = post(f"{path}/marks", {"date": str(SATURDAY), "status": "success", "reason": "Retained mark"})
        assert (marked["status"], marked["marked"], marked["reason"]) == ("off_schedule", True, "Retained mark")
        saturday = client.get(f"{track}/analytics").json()
        assert saturday["daily_progress"]["scheduled"] is False and saturday["daily_progress"]["percentage"] == 0
        assert saturday["daily_progress"]["total"] == 90 and saturday["daily_progress"]["evaluated_total"] == 0
        assert saturday["streak_stats"]["current"] == 1 and saturday["current_math"]["main_unit"] == 250
        timer = client.get(f"{path}/timer").json()
        assert (timer["logged_minutes"], timer["goal_minutes"], timer["goal_reached"], timer["done"]) == (
            90,
            60,
            True,
            False,
        )
        assert client.get(path).json()["today"]["pending"] is False
        dashboard = client.get("/dashboard/summary").json()
        assert dashboard["overview"]["due_today"] == dashboard["overview"]["completed_today"] == 0
        assert dashboard["impact_rows"][0]["main_amount"] == 250
        metrics = client.get("/developer/metrics")
        assert metrics.is_success
        assert "anyhabit_due_current_period 0\n" in metrics.text

        today = SUNDAY
        post(f"{track}/logs/", {"timestamp": stamp(SUNDAY), "amount": 20})
        post(f"{path}/marks", {"date": str(SUNDAY), "status": "fail", "reason": "Also retained"})
        sunday = client.get(f"{track}/analytics").json()
        assert sunday["streak_stats"] == saturday["streak_stats"] and sunday["consistency"] == saturday["consistency"]

        today = MONDAY
        assert client.get(path).json()["today"]["pending"] is True
        post(f"{track}/logs/", {"timestamp": stamp(MONDAY), "amount": 65})
        detail = client.get(path).json()
        by_date = {d["date"]: d for d in detail["days"]}
        assert all(by_date[str(day)] == before[str(day)] for day in (old_saturday, old_sunday, FRIDAY))
        for day, amount in ((SATURDAY, 90), (SUNDAY, 20)):
            assert (by_date[str(day)]["status"], by_date[str(day)]["amount"], by_date[str(day)]["marked"]) == (
                "off_schedule",
                amount,
                True,
            )
        assert [(mark["status"], mark["off_schedule"]) for mark in detail["recent_marks"]] == [
            ("fail", True),
            ("success", True),
        ]
        assert detail["rates"]["7"]["observed_days"] == 3 and detail["rates"]["7"]["success_rate"] == 2 / 3
        stats = client.get("/cultivation/stats", params={"days": 14}).json()
        assert stats["summary"]["clean_streak"] == 2
        bundle = client.get(f"{track}/bundle").json()
        generic = bundle["analytics"]
        assert generic["streak_stats"]["current"] == 2 and generic["consistency"]["total_periods"] == 9
        assert sorted(log["amount"] for log in bundle["habit_logs"]) == [15, 20, 65, 70, 75, 90]
        cells = {cell["date"]: cell for week in generic["build_heatmap"]["columns"] for cell in week}
        assert [(cells[str(day)]["status"], cells[str(day)]["amount"]) for day in (SATURDAY, SUNDAY)] == [
            ("off_schedule", 90),
            ("off_schedule", 20),
        ]

        today = SATURDAY + timedelta(days=7)
        post(f"{path}/versions", {"patch": {"strict_weekdays": False}, "reason": "Return to daily evaluation"})
        post(f"{track}/logs/", {"timestamp": stamp(today), "amount": 80})
        after = {d["date"]: d for d in client.get(f"{path}/days").json()}
        assert after[str(today)]["status"] == "success" and after[str(SATURDAY)]["status"] == "off_schedule"


if __name__ == "__main__":
    check_evaluation_clocks()
    with (
        TemporaryDirectory(prefix="anyhabit-weekday-test-") as data_dir,
        patch.dict(
            os.environ,
            {
                "ANYHABIT_DATA_DIR": data_dir,
                "ANYHABIT_SECRET_KEY": "local-weekday-test",
                "ANYHABIT_COOKIE_SECURE": "false",
                "ANYHABIT_BOOTSTRAP_PASSWORD": "local-test-password",
            },
            clear=True,
        ),
    ):
        check_entry_points()
    print("Weekday evaluation checks passed")
