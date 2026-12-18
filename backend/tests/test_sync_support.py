"""Sync support: idempotent writes, the webhook outbox, the extra events and read-only tokens.

Run with:  python -m backend.tests.test_sync_support
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path


class _Receiver(http.server.BaseHTTPRequestHandler):
    """Records deliveries; answers 500 while ``failures`` is above zero."""

    received: list[dict] = []
    failures = 0

    def do_POST(self):  # noqa: N802 - name mandated by BaseHTTPRequestHandler
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _Receiver.received.append(
            {
                "event": self.headers.get("X-AnyHabit-Event"),
                "event_id": self.headers.get("X-AnyHabit-Event-Id"),
                "signature": self.headers.get("X-AnyHabit-Signature"),
                "raw": body,
                "body": json.loads(body.decode()),
            }
        )
        if _Receiver.failures > 0:
            _Receiver.failures -= 1
            self.send_response(500)
        else:
            self.send_response(200)
        self.end_headers()

    def log_message(self, *args):  # noqa: A003
        return


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="anyhabit-sync-"))
    os.environ["ANYHABIT_DATA_DIR"] = str(workdir / "data")
    os.environ["ANYHABIT_SECRET_KEY"] = "sync-secret"
    os.environ["ANYHABIT_COOKIE_SECURE"] = "false"
    os.environ["ANYHABIT_BOOTSTRAP_PASSWORD"] = "sync-password"
    # The tests drive the queue by hand; the worker is started explicitly where it is the thing under test.
    os.environ["ANYHABIT_WEBHOOK_WORKER"] = "false"

    from fastapi.testclient import TestClient

    from backend import models, webhooks
    from backend.database import SessionLocal
    from backend.main import app
    from backend.time_utils import utcnow

    failures: list[str] = []

    def check(label: str, condition: bool, detail: str = "") -> None:
        if condition:
            print(f"  PASS  {label}")
        else:
            failures.append(f"{label} {detail}".strip())
            print(f"  FAIL  {label} {detail}")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    receiver_url = f"http://127.0.0.1:{server.server_address[1]}/hook"

    def deliveries() -> list[models.WebhookDelivery]:
        with SessionLocal() as session:
            rows = session.query(models.WebhookDelivery).order_by(models.WebhookDelivery.id).all()
            session.expunge_all()
            return rows

    def drain() -> None:
        """Send everything that is queued, whatever its backoff says."""
        webhooks.process_due(now=utcnow() + timedelta(days=1))

    def reset_receiver() -> None:
        _Receiver.received.clear()
        _Receiver.failures = 0

    client = TestClient(app)
    client.post("/auth/login", json={"identifier": "owner@anyhabit.local", "password": "sync-password"})
    client.patch("/auth/me", json={"timezone": "Europe/Kyiv"})

    hook = client.post("/developer/webhooks", json={"name": "Mirror", "url": receiver_url, "events": "*"}).json()
    secret = hook["secret"]

    tracker = client.post(
        "/trackers/",
        json={
            "name": "Read",
            "category": "Learning",
            "type": "build",
            "unit": "Pages",
            "units_per_amount": 10,
            "units_per": "day",
        },
    ).json()
    tid = tracker["id"]
    drain()
    reset_receiver()

    print("\n[1] A repeated Idempotency-Key returns the first log")
    headers = {"Idempotency-Key": "phone-0001"}
    first = client.post(f"/trackers/{tid}/logs/", json={"amount": 7, "note": "once"}, headers=headers)
    check("first write is created", first.status_code == 201, first.text[:200])
    replay = client.post(f"/trackers/{tid}/logs/", json={"amount": 7, "note": "once"}, headers=headers)
    check("the repeat is 200", replay.status_code == 200, f"{replay.status_code} {replay.text[:200]}")
    check("the repeat has the same body", replay.json() == first.json(), f"{first.json()} / {replay.json()}")
    stored = [log for log in client.get(f"/trackers/{tid}/logs/").json() if log["note"] == "once"]
    check("only one log exists", len(stored) == 1, str(len(stored)))
    queued = [d for d in deliveries() if d.event == "log.created"]
    check("only one log.created is queued", len(queued) == 1, str(len(queued)))
    drain()
    check("the receiver got one log.created", sum(r["event"] == "log.created" for r in _Receiver.received) == 1, "")

    other = client.post(f"/trackers/{tid}/logs/", json={"amount": 1}, headers={"Idempotency-Key": "phone-0002"})
    check("another key writes another log", other.status_code == 201 and other.json()["id"] != first.json()["id"], "")
    plain = [client.post(f"/trackers/{tid}/logs/", json={"amount": 1}) for _ in range(2)]
    check("without the header every write is new", [r.status_code for r in plain] == [201, 201], "")
    check(
        "key length is checked",
        client.post(f"/trackers/{tid}/logs/", json={"amount": 1}, headers={"Idempotency-Key": "x" * 129}).status_code
        == 422,
        "",
    )
    check(
        "an empty key is refused",
        client.post(f"/trackers/{tid}/logs/", json={"amount": 1}, headers={"Idempotency-Key": ""}).status_code == 422,
        "",
    )

    second_tracker = client.post(
        "/trackers/",
        json={
            "name": "Walk",
            "category": "Health",
            "type": "build",
            "unit": "km",
            "units_per_amount": 1,
            "units_per": "day",
        },
    ).json()
    same_key = client.post(f"/trackers/{second_tracker['id']}/logs/", json={"amount": 2}, headers=headers)
    check("the key is scoped to its tracker", same_key.status_code == 201, str(same_key.status_code))

    print("\n[2] A repeated key on a day mark returns the first mark")
    habit = client.post(
        "/cultivation/habits",
        json={
            "kind": "boolean",
            "spec": {"name": "Stretch", "stage": "formation", "level": {}},
            "reason": "sync test",
        },
    )
    check("habit created", habit.status_code == 201, habit.text[:300])
    habit_id = habit.json()["id"]
    day = (utcnow() - timedelta(days=1)).date().isoformat()
    mark_headers = {"Idempotency-Key": "mark-0001"}
    mark = client.post(
        f"/cultivation/habits/{habit_id}/marks",
        json={"date": day, "status": "success", "reason": "did it"},
        headers=mark_headers,
    )
    check("first mark is created", mark.status_code == 201, mark.text[:200])
    again = client.post(
        f"/cultivation/habits/{habit_id}/marks",
        json={"date": day, "status": "success", "reason": "did it"},
        headers=mark_headers,
    )
    check(
        "the repeat is 200 with the same body",
        again.status_code == 200 and again.json() == mark.json(),
        again.text[:200],
    )
    with SessionLocal() as session:
        count = session.query(models.CultivationDayMark).filter(models.CultivationDayMark.habit_id == habit_id).count()
    check("only one mark row exists", count == 1, str(count))
    check("only one day.marked is queued", sum(d.event == "day.marked" for d in deliveries()) == 1, "")
    check(
        "a mark without a key still works",
        client.post(
            f"/cultivation/habits/{habit_id}/marks", json={"date": day, "status": "minimum", "reason": "later"}
        ).status_code
        == 201,
        "",
    )

    print("\n[3] Failed deliveries are retried, then succeed")
    drain()
    reset_receiver()
    _Receiver.failures = 2
    client.post(f"/trackers/{tid}/logs/", json={"amount": 3, "note": "retry"}, headers={"Idempotency-Key": "retry-1"})
    row = next(d for d in deliveries() if d.event == "log.created" and '"retry"' in d.body)
    webhooks.process_due()
    row = next(d for d in deliveries() if d.id == row.id)
    check(
        "first attempt failed and is recorded",
        row.attempts == 1 and row.delivered_at is None and "500" in row.last_error,
        str((row.attempts, row.last_error)),
    )
    due_in = (row.next_attempt_at.replace(tzinfo=None) - utcnow().replace(tzinfo=None)).total_seconds()
    check("the retry waits about ten seconds", 5 < due_in <= 11, str(due_in))
    check("it is not retried before it is due", webhooks.process_due() == 0, "")
    state = next(w for w in client.get("/developer/webhooks").json() if w["id"] == hook["id"])
    check(
        "the webhook status shows the failure", state["failure_count"] >= 1 and state["last_status"] == 500, str(state)
    )
    drain()
    drain()
    row = next(d for d in deliveries() if d.id == row.id)
    check(
        "delivered on the third attempt",
        row.attempts == 3 and row.delivered_at is not None,
        str((row.attempts, row.delivered_at)),
    )
    tries = [r for r in _Receiver.received if r["event"] == "log.created"]
    check(
        "every try carried the same event id",
        len({r["event_id"] for r in tries}) == 1 and len(tries) == 3,
        str(len(tries)),
    )
    final = tries[-1]
    check("the body names the event id", final["body"]["event_id"] == final["event_id"], "")
    expected = hmac.new(secret.encode(), final["raw"], hashlib.sha256).hexdigest()
    check("the signature covers the raw body", final["signature"] == f"sha256={expected}", str(final["signature"]))
    check(
        "the envelope has event, sent_at, version, data",
        {"event", "event_id", "sent_at", "version", "data"} <= set(final["body"]),
        "",
    )
    state = next(w for w in client.get("/developer/webhooks").json() if w["id"] == hook["id"])
    check("the webhook ends on a success", state["last_status"] == 200 and state["last_error"] == "", str(state))

    print("\n[4] Backoff schedule and giving up")
    delays = [int(webhooks.retry_delay(n).total_seconds()) for n in range(1, 8)]
    check("delays are 10s, 1m, 5m, 30m, 2h, then 2h", delays == [10, 60, 300, 1800, 7200, 7200, 7200], str(delays))
    reset_receiver()
    _Receiver.failures = 100
    client.post(f"/trackers/{tid}/logs/", json={"amount": 1, "note": "doomed"})
    doomed = next(d for d in deliveries() if '"doomed"' in d.body)
    for _ in range(webhooks.MAX_ATTEMPTS + 2):
        drain()
    doomed = next(d for d in deliveries() if d.id == doomed.id)
    check(
        "it gives up after eight attempts",
        doomed.attempts == webhooks.MAX_ATTEMPTS and doomed.failed_at is not None,
        str((doomed.attempts, doomed.failed_at)),
    )
    check("no pending work is left", webhooks.process_due(now=utcnow() + timedelta(days=30)) == 0, "")
    _Receiver.failures = 0

    print("\n[5] Pending deliveries resume after a restart")
    reset_receiver()
    _Receiver.failures = 1
    client.post(f"/trackers/{tid}/logs/", json={"amount": 1, "note": "survivor"})
    survivor = next(d for d in deliveries() if '"survivor"' in d.body)
    webhooks.process_due()
    survivor = next(d for d in deliveries() if d.id == survivor.id)
    check("it is pending after a failed try", survivor.delivered_at is None and survivor.attempts == 1, "")
    # "Restart": nothing from the old process remains but the row. Make it due and boot a fresh worker.
    with SessionLocal() as session:
        session.query(models.WebhookDelivery).filter(models.WebhookDelivery.id == survivor.id).update(
            {"next_attempt_at": utcnow() - timedelta(seconds=1)}
        )
        session.commit()
    os.environ["ANYHABIT_WEBHOOK_WORKER"] = "true"
    webhooks.stop_worker()
    webhooks.start_worker(poll_seconds=0.2)
    for _ in range(60):
        if next(d for d in deliveries() if d.id == survivor.id).delivered_at is not None:
            break
        time.sleep(0.1)
    webhooks.stop_worker()
    os.environ["ANYHABIT_WEBHOOK_WORKER"] = "false"
    check(
        "the new worker delivered it", next(d for d in deliveries() if d.id == survivor.id).delivered_at is not None, ""
    )

    print("\n[6] The test endpoint still delivers")
    reset_receiver()
    tested = client.post(f"/developer/webhooks/{hook['id']}/test")
    check("test accepted", tested.status_code == 200, tested.text[:200])
    drain()
    check(
        "the test event arrived", any(r["event"] == "webhook.test" for r in _Receiver.received), str(_Receiver.received)
    )

    print("\n[7] Every new event fires")
    drain()
    reset_receiver()
    log = client.post(f"/trackers/{tid}/logs/", json={"amount": 2, "note": "to edit"}).json()
    client.patch(f"/trackers/{tid}/logs/{log['id']}", json={"amount": 4})
    client.delete(f"/trackers/{tid}/logs/{log['id']}")
    client.patch(f"/trackers/{tid}/", json={"name": "Read more"})
    client.put(f"/trackers/{tid}/archive")
    client.put(f"/trackers/{tid}/unarchive")
    doomed_tracker = client.post(
        "/trackers/",
        json={
            "name": "Temp",
            "category": "General",
            "type": "build",
            "unit": "x",
            "units_per_amount": 1,
            "units_per": "day",
        },
    ).json()
    client.delete(f"/trackers/{doomed_tracker['id']}")
    new_habit = client.post(
        "/cultivation/habits",
        json={"kind": "boolean", "spec": {"name": "Floss", "stage": "formation", "level": {}}, "reason": "events"},
    ).json()
    nid = new_habit["id"]
    client.post(f"/cultivation/habits/{nid}/stage", json={"stage": "stabilization", "reason": "moved by hand"})
    client.post(f"/cultivation/habits/{nid}/marks", json={"date": day, "status": "success", "reason": "ok"})
    client.put(f"/trackers/{new_habit['tracker']['id']}/stop")
    client.post(f"/cultivation/habits/{nid}/archive")
    client.post(f"/cultivation/habits/{nid}/unarchive")
    drain()
    seen = {r["event"]: r["body"]["data"] for r in _Receiver.received}
    expected_events = [
        "log.created",
        "log.updated",
        "log.deleted",
        "tracker.created",
        "tracker.updated",
        "tracker.archived",
        "tracker.unarchived",
        "tracker.deleted",
        "habit.created",
        "habit.updated",
        "day.marked",
        "habit.archived",
        "habit.unarchived",
    ]
    for name in expected_events:
        check(f"{name} fired", name in seen, str(sorted(seen)))
    catalogue = client.get("/developer/webhooks/events").json()
    check(
        "the catalogue lists every event",
        all(name in catalogue for name in expected_events + ["journal.created", "tracker.relapse", "streak.milestone"]),
        str(catalogue),
    )
    check(
        "log.updated carries tracker_id and log_id",
        seen.get("log.updated", {}).get("tracker_id") == tid and seen["log.updated"].get("log_id") == log["id"],
        str(seen.get("log.updated")),
    )
    check(
        "log.deleted carries tracker_id and log_id",
        seen.get("log.deleted", {}).get("log_id") == log["id"],
        str(seen.get("log.deleted")),
    )
    check(
        "tracker.deleted names the tracker",
        seen.get("tracker.deleted", {}).get("tracker_id") == doomed_tracker["id"],
        str(seen.get("tracker.deleted")),
    )
    check(
        "day.marked carries habit_id, tracker_id and date",
        {"habit_id": nid, "date": day}.items() <= seen.get("day.marked", {}).items()
        and seen["day.marked"].get("tracker_id") == new_habit["tracker"]["id"],
        str(seen.get("day.marked")),
    )
    check(
        "habit.created carries habit_id and tracker_id",
        seen.get("habit.created", {}).get("habit_id") == nid,
        str(seen.get("habit.created")),
    )
    changes = {r["body"]["data"].get("change") for r in _Receiver.received if r["event"] == "habit.updated"}
    check("habit.updated covers the passport and the pause", {"passport", "pause"} <= changes, str(changes))
    check("habit.archived carries habit_id", seen.get("habit.archived", {}).get("habit_id") == nid, "")

    print("\n[8] A read-only token cannot change anything")
    token = client.post("/developer/tokens", json={"name": "viewer", "scope": "read"}).json()["token"]
    reader = TestClient(app)
    auth = {"Authorization": f"Bearer {token}"}
    check("it can still read", reader.get("/trackers/", headers=auth).status_code == 200, "")
    check("it can read cultivation", reader.get("/cultivation/habits", headers=auth).status_code == 200, "")
    attempts = {
        "POST log": ("post", f"/trackers/{tid}/logs/", {"amount": 1}),
        "PATCH log": ("patch", f"/trackers/{tid}/logs/1", {"amount": 1}),
        "DELETE log": ("delete", f"/trackers/{tid}/logs/1", None),
        "POST tracker": (
            "post",
            "/trackers/",
            {"name": "x", "type": "build", "unit": "x", "units_per_amount": 1, "units_per": "day"},
        ),
        "PATCH tracker": ("patch", f"/trackers/{tid}/", {"name": "nope"}),
        "PUT archive": ("put", f"/trackers/{tid}/archive", None),
        "DELETE tracker": ("delete", f"/trackers/{tid}", None),
        "POST relapse": ("post", f"/trackers/{tid}/reset", None),
        "POST journal": ("post", f"/trackers/{tid}/journal/", {"content": "x", "mood": 3}),
        "POST mark": ("post", f"/cultivation/habits/{nid}/marks", {"date": day, "status": "success", "reason": "x"}),
        "POST habit archive": ("post", f"/cultivation/habits/{nid}/archive", None),
        "POST timer": ("post", f"/cultivation/habits/{nid}/timer/start", None),
        "POST webhook": ("post", "/developer/webhooks", {"url": "http://127.0.0.1:9/x"}),
        "POST webhook test": ("post", f"/developer/webhooks/{hook['id']}/test", None),
        "POST token": ("post", "/developer/tokens", {"name": "escalate"}),
        "POST group": ("post", "/groups/", {"name": "x"}),
        "PUT dashboard": ("put", "/dashboard/home", {"widgets": [], "layouts": {}}),
    }
    for label, (method, path, body) in attempts.items():
        response = getattr(reader, method)(path, headers=auth, **({"json": body} if body is not None else {}))
        check(f"{label} is 403", response.status_code == 403, f"{response.status_code} {response.text[:120]}")
    with SessionLocal() as session:
        check(
            "nothing was written", session.query(models.Tracker).filter(models.Tracker.name == "nope").count() == 0, ""
        )
    full = client.post("/developer/tokens", json={"name": "writer", "scope": "read_write"}).json()["token"]
    check(
        "a read_write token still writes",
        TestClient(app)
        .post(f"/trackers/{tid}/logs/", headers={"Authorization": f"Bearer {full}"}, json={"amount": 1})
        .status_code
        == 201,
        "",
    )

    print("\n[9] Removing a webhook removes its queue")
    client.delete(f"/developer/webhooks/{hook['id']}")
    check("its deliveries are gone", not [d for d in deliveries() if d.webhook_id == hook["id"]], "")

    server.shutdown()
    shutil.rmtree(workdir, ignore_errors=True)

    print("\n" + "=" * 60)
    if failures:
        print(f"{len(failures)} CHECK(S) FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("ALL SYNC SUPPORT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
