from __future__ import annotations

import importlib

import pytest


@pytest.fixture()
def server(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANYHABIT_MCP_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ANYHABIT_MCP_TOKEN", "ahb_test")
    module = importlib.import_module("server")
    calls: list[tuple[str, str, dict]] = []

    class StubApi:
        def get(self, path, **kwargs):
            calls.append(("GET", path, kwargs))
            return {}

        def post(self, path, **kwargs):
            calls.append(("POST", path, kwargs))
            return {}

        def put(self, path, **kwargs):
            calls.append(("PUT", path, kwargs))
            return {}

        def patch(self, path, **kwargs):
            calls.append(("PATCH", path, kwargs))
            return {}

    monkeypatch.setattr(module, "api", StubApi())
    module.calls = calls
    return module


def test_passport_changes_need_user_confirmation(server):
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.change_habit_stage(1, "integrated", "looks ready", user_confirmed=False)
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.change_habit_passport(1, "stricter", user_confirmed=False, patch={"level": {}})
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.create_cultivated_habit("sleep", {"name": "x"}, "new", user_confirmed=False)
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.start_minimum_mode(1, "busy week", user_confirmed=False)
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.end_minimum_mode(1, user_confirmed=False)
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.change_habit_level(1, "up", "ready", user_confirmed=False)
    assert server.calls == []


def test_confirmed_minimum_mode_carries_consent(server):
    server.start_minimum_mode(4, "busy week", user_confirmed=True)
    method, path, kwargs = server.calls[-1]
    assert (method, path) == ("POST", "/cultivation/habits/4/modes/start")
    assert kwargs["json_body"]["confirmed_by_user"] is True


def test_confirmed_change_is_forwarded_with_consent_flag(server):
    server.change_habit_stage(3, "stabilization", "user agreed", user_confirmed=True)
    method, path, kwargs = server.calls[-1]
    assert (method, path) == ("POST", "/cultivation/habits/3/stage")
    assert kwargs["json_body"]["confirmed_by_user"] is True


def test_confirmed_passport_change_forwards_strict_weekdays(server):
    patch = {"weekdays": [1, 2, 3, 4, 5], "strict_weekdays": True}
    server.change_habit_passport(3, "Evaluate weekdays", user_confirmed=True, patch=patch, effective_from="2026-11-13")
    method, path, kwargs = server.calls[-1]
    assert (method, path) == ("POST", "/cultivation/habits/3/versions")
    assert kwargs["json_body"] == {
        "patch": patch,
        "reason": "Evaluate weekdays",
        "effective_from": "2026-11-13",
        "confirmed_by_user": True,
    }


def test_facts_are_recorded_without_confirmation(server):
    server.log_sleep(2, "2026-11-13T23:00", "2026-11-14T07:00", reason="", state="ok")
    server.mark_habit_day(2, "2026-11-12", "exception", "illness")
    paths = [path for _, path, _ in server.calls]
    assert paths == ["/cultivation/habits/2/sleep", "/cultivation/habits/2/marks"]


def test_stats_pass_the_window(server):
    server.get_cultivation_stats(30)
    assert server.calls[-1] == ("GET", "/cultivation/stats", {"params": {"days": 30}})


def test_progress_pass_the_window(server):
    server.get_cultivation_progress(365)
    assert server.calls[-1] == ("GET", "/cultivation/progress", {"params": {"days": 365}})


def test_confirmed_level_change_is_forwarded(server):
    server.change_habit_level(3, "up", "user agreed", user_confirmed=True, effective_from="2026-11-20")
    method, path, kwargs = server.calls[-1]
    assert (method, path) == ("POST", "/cultivation/habits/3/level")
    assert kwargs["json_body"] == {
        "direction": "up",
        "reason": "user agreed",
        "effective_from": "2026-11-20",
        "confirmed_by_user": True,
    }
    server.change_habit_level(3, "down", "too hard", user_confirmed=True)
    assert "effective_from" not in server.calls[-1][2]["json_body"]


def test_level_change_errors_pass_through(server, monkeypatch):
    def refuse(path, **kwargs):
        raise RuntimeError("409: Habit is already on the first level")

    monkeypatch.setattr(server.api, "post", refuse)
    with pytest.raises(RuntimeError, match="409"):
        server.change_habit_level(3, "down", "too hard", user_confirmed=True)


def test_new_attempt_requires_confirmation(server):
    with pytest.raises(ValueError, match="user_confirmed=true"):
        server.start_new_attempt(3, "try again", user_confirmed=False)
    assert server.calls == []


def test_confirmed_new_attempt_is_forwarded(server):
    server.start_new_attempt(3, "try again", user_confirmed=True, effective_from="2026-11-20")
    method, path, kwargs = server.calls[-1]
    assert (method, path) == ("POST", "/cultivation/habits/3/attempt")
    assert kwargs["json_body"] == {
        "reason": "try again",
        "effective_from": "2026-11-20",
        "confirmed_by_user": True,
    }
    server.start_new_attempt(3, "again", user_confirmed=True)
    assert "effective_from" not in server.calls[-1][2]["json_body"]


def test_new_attempt_errors_pass_through(server, monkeypatch):
    def refuse(path, **kwargs):
        raise RuntimeError("409: The attempt is still running")

    monkeypatch.setattr(server.api, "post", refuse)
    with pytest.raises(RuntimeError, match="409"):
        server.start_new_attempt(3, "again", user_confirmed=True)


def test_habit_archive_is_forwarded(server):
    server.archive_cultivated_habit(4)
    assert server.calls[-1][:2] == ("POST", "/cultivation/habits/4/archive")
    server.unarchive_cultivated_habit(4)
    assert server.calls[-1][:2] == ("POST", "/cultivation/habits/4/unarchive")


def test_timer_tools_reach_the_habit_timer(server):
    server.get_habit_timers()
    server.start_habit_timer(5)
    server.pause_habit_timer(5)
    server.set_habit_timer_total(5, 42.5)
    server.confirm_habit_timer(5)
    server.set_habit_timer_check(5, 20)
    assert server.calls == [
        ("GET", "/cultivation/timers", {}),
        ("POST", "/cultivation/habits/5/timer/start", {}),
        ("POST", "/cultivation/habits/5/timer/pause", {}),
        ("PUT", "/cultivation/habits/5/timer", {"json_body": {"minutes": 42.5}}),
        ("POST", "/cultivation/habits/5/timer/confirm", {}),
        ("PUT", "/cultivation/habits/5/timer/check", {"json_body": {"minutes": 20}}),
    ]


def test_day_start_is_a_preference(server):
    server.update_preferences(day_start_hour=5)
    assert server.calls[-1] == ("PATCH", "/auth/me", {"json_body": {"day_start_hour": 5}})
    server.update_preferences(day_start_hour=0)
    assert server.calls[-1][2]["json_body"] == {"day_start_hour": 0}
