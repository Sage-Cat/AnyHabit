"""Outbound webhook delivery.

Self-hosting means wiring AnyHabit into whatever else you run — Home Assistant,
Discord, n8n, a shell script behind a tiny HTTP server, or another app that
mirrors your habits. These are the hooks for that.

Delivery rules, all in service of two goals — **a webhook must never affect the
request that triggered it**, and **an event that was announced is not lost**:

* An event is written to the ``webhook_deliveries`` table (an outbox), in the
  same transaction as the change itself.
* A background worker sends the queued rows with a short timeout. A failure is
  recorded and retried later with a growing pause (10 s, 1 min, 5 min, 30 min,
  then 2 h) up to ``MAX_ATTEMPTS`` tries; pending rows survive a restart.
* Every attempt updates the webhook row too, so a broken endpoint is visible in
  the UI rather than only in the container log.
* Every try of one event carries the same ``event_id``: a receiver that sees it
  twice should treat it as one event.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import event as sa_event
from sqlalchemy import update

from .database import SessionLocal
from .security import sign_webhook_payload
from .time_utils import utcnow
from .version import APP_VERSION

logger = logging.getLogger("anyhabit.webhooks")

DELIVERY_TIMEOUT_SECONDS = 5.0
MAX_ERROR_LENGTH = 500

# The pause after the first, second, ... failed attempt; the last one repeats.
RETRY_DELAYS_SECONDS = (10, 60, 5 * 60, 30 * 60, 2 * 60 * 60)
MAX_ATTEMPTS = 8
# While a row is being sent it is pushed this far ahead, so a crash mid-send
# leaves it due again rather than stuck.
CLAIM_SECONDS = 60
WORKER_POLL_SECONDS = 2.0
DELIVERED_KEPT = timedelta(days=7)
FAILED_KEPT = timedelta(days=30)

# Everything a webhook can be subscribed to. Keep these stable: they are part
# of the integration contract, not internal names.
EVENT_TYPES = (
    "log.created",
    "log.updated",
    "log.deleted",
    "journal.created",
    "tracker.created",
    "tracker.updated",
    "tracker.relapse",
    "tracker.archived",
    "tracker.unarchived",
    "tracker.deleted",
    "day.marked",
    "habit.created",
    "habit.updated",
    "habit.archived",
    "habit.unarchived",
    "streak.milestone",
)

# Streak lengths worth announcing. Firing on every single day would make the
# event useless as a notification trigger.
STREAK_MILESTONES = (3, 7, 14, 21, 30, 50, 60, 75, 100, 150, 180, 200, 250, 300, 365, 500, 730, 1000)


def _matches(subscribed: str, event: str) -> bool:
    if not subscribed or subscribed.strip() == "*":
        return True
    return event in {part.strip() for part in subscribed.split(",") if part.strip()}


def retry_delay(attempts_made: int) -> timedelta:
    """The pause before the next try, once ``attempts_made`` tries have failed."""
    index = min(max(attempts_made, 1), len(RETRY_DELAYS_SECONDS)) - 1
    return timedelta(seconds=RETRY_DELAYS_SECONDS[index])


# ---------------------------------------------------------------------------
# Queueing
# ---------------------------------------------------------------------------


def _with_ids(data: dict[str, Any]) -> dict[str, Any]:
    """Flat ``tracker_id`` / ``log_id`` next to the nested objects older receivers read."""
    data = dict(data)
    tracker = data.get("tracker")
    if "tracker_id" not in data and isinstance(tracker, dict) and tracker.get("id") is not None:
        data["tracker_id"] = tracker["id"]
    log = data.get("log")
    if "log_id" not in data and isinstance(log, dict) and log.get("id") is not None:
        data["log_id"] = log["id"]
    return data


def _build_body(event: str, event_id: str, data: dict[str, Any]) -> str:
    return json.dumps(
        {
            "event": event,
            "event_id": event_id,
            "sent_at": utcnow().isoformat(),
            "version": APP_VERSION,
            "data": data,
        },
        separators=(",", ":"),
        default=str,
    )


def enqueue(
    db, user_id: int, event: str, data: dict[str, Any], *, only_webhook_id: int | None = None
) -> int:
    """Queue ``event`` for every active webhook of the user subscribed to it.

    The rows join the caller's transaction and go out when it commits; if it
    rolls back, nothing is announced. Returns how many deliveries were queued.
    """
    from . import models

    query = db.query(models.Webhook).filter(models.Webhook.user_id == user_id, models.Webhook.is_active.is_(True))
    if only_webhook_id is not None:
        query = query.filter(models.Webhook.id == only_webhook_id)
    queued = 0
    data = _with_ids(data)
    for webhook in query.all():
        if only_webhook_id is None and not _matches(webhook.events or "*", event):
            continue
        event_id = str(uuid.uuid4())
        db.add(
            models.WebhookDelivery(
                webhook_id=webhook.id,
                event=event,
                event_id=event_id,
                body=_build_body(event, event_id, data),
                attempts=0,
                next_attempt_at=utcnow(),
                created_at=utcnow(),
            )
        )
        queued += 1
    if queued:
        db.info["webhook_wake"] = True
    return queued


def dispatch(db, user_id: int, event: str, data: dict[str, Any], *, only_webhook_id: int | None = None) -> None:
    """Queue ``event`` and commit it. Use after the change itself is committed.

    A failure to queue is logged and swallowed: it must not fail the request.
    """
    try:
        if enqueue(db, user_id, event, data, only_webhook_id=only_webhook_id):
            db.commit()
    except Exception:  # pragma: no cover - a queue failure must not fail the request
        logger.exception("Could not queue webhook event %s", event)
        db.rollback()


@sa_event.listens_for(SessionLocal, "after_commit")
def _wake_after_commit(session) -> None:
    if session.info.pop("webhook_wake", False):
        wake_worker()


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

_process_lock = threading.Lock()


def _attempt(session, delivery, webhook, now: datetime) -> None:
    """Send one queued delivery once and record the outcome on both rows."""
    body = delivery.body.encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"AnyHabit/{APP_VERSION}",
        "X-AnyHabit-Event": delivery.event,
        "X-AnyHabit-Event-Id": delivery.event_id,
    }
    if webhook.secret:
        # Receivers verify this instead of trusting the URL being secret.
        headers["X-AnyHabit-Signature"] = f"sha256={sign_webhook_payload(webhook.secret, body)}"

    error = ""
    status_code: int | None = None
    try:
        response = httpx.post(webhook.url, content=body, headers=headers, timeout=DELIVERY_TIMEOUT_SECONDS)
        status_code = response.status_code
        if not response.is_success:
            error = f"HTTP {response.status_code}"
    except Exception as exc:  # noqa: BLE001 - a bad URL must not surface to the user
        error = str(exc) or exc.__class__.__name__
        logger.info("Webhook %s failed: %s", webhook.id, error)
    error = error[:MAX_ERROR_LENGTH]

    delivery.attempts = (delivery.attempts or 0) + 1
    delivery.last_status = status_code
    delivery.last_error = error
    webhook.last_triggered_at = now
    webhook.delivery_count = (webhook.delivery_count or 0) + 1
    webhook.last_status = status_code
    webhook.last_error = error
    if not error:
        delivery.delivered_at = utcnow()
        return

    webhook.failure_count = (webhook.failure_count or 0) + 1
    if delivery.attempts >= MAX_ATTEMPTS:
        delivery.failed_at = utcnow()
    else:
        delivery.next_attempt_at = utcnow() + retry_delay(delivery.attempts)


def process_due(now: datetime | None = None, limit: int = 50) -> int:
    """Send every delivery that is due. Returns how many were attempted."""
    from . import models

    now = now or utcnow()
    attempted = 0
    with _process_lock:
        session = SessionLocal()
        try:
            due = (
                session.query(models.WebhookDelivery.id)
                .filter(
                    models.WebhookDelivery.delivered_at.is_(None),
                    models.WebhookDelivery.failed_at.is_(None),
                    models.WebhookDelivery.next_attempt_at <= now,
                )
                .order_by(models.WebhookDelivery.id)
                .limit(limit)
                .all()
            )
            for (delivery_id,) in due:
                delivery = session.get(models.WebhookDelivery, delivery_id)
                if delivery is None:
                    continue
                # Claim it: if the process dies mid-send the row is simply due again.
                claimed = session.execute(
                    update(models.WebhookDelivery)
                    .where(
                        models.WebhookDelivery.id == delivery_id,
                        models.WebhookDelivery.delivered_at.is_(None),
                        models.WebhookDelivery.failed_at.is_(None),
                        models.WebhookDelivery.next_attempt_at <= now,
                    )
                    .values(next_attempt_at=utcnow() + timedelta(seconds=CLAIM_SECONDS))
                    .execution_options(synchronize_session=False)
                )
                session.commit()
                if claimed.rowcount != 1:
                    continue
                session.refresh(delivery)
                webhook = session.get(models.Webhook, delivery.webhook_id)
                if webhook is None or not webhook.is_active:
                    delivery.failed_at = utcnow()
                    delivery.last_error = "Вебхук вимкнено або видалено"
                else:
                    _attempt(session, delivery, webhook, now)
                    attempted += 1
                session.commit()
        except Exception:  # pragma: no cover - never let the worker die loudly
            logger.exception("Webhook delivery raised unexpectedly")
            session.rollback()
        finally:
            session.close()
    return attempted


def prune_deliveries(now: datetime | None = None) -> int:
    """Drop old finished deliveries so the outbox does not grow forever."""
    from . import models

    now = now or utcnow()
    session = SessionLocal()
    try:
        removed = (
            session.query(models.WebhookDelivery)
            .filter(
                (models.WebhookDelivery.delivered_at < now - DELIVERED_KEPT)
                | (models.WebhookDelivery.failed_at < now - FAILED_KEPT)
            )
            .delete(synchronize_session=False)
        )
        session.commit()
        return removed
    except Exception:  # pragma: no cover
        session.rollback()
        return 0
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

_wake = threading.Event()
_stop = threading.Event()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()


def _worker_enabled() -> bool:
    return os.environ.get("ANYHABIT_WEBHOOK_WORKER", "true").strip().lower() not in {"0", "false", "no", "off"}


def _run(poll_seconds: float) -> None:
    last_prune = 0.0
    while not _stop.is_set():
        try:
            process_due()
            if time.monotonic() - last_prune > 3600:
                last_prune = time.monotonic()
                prune_deliveries()
        except Exception:  # pragma: no cover
            logger.exception("Webhook worker pass failed")
        _wake.wait(poll_seconds)
        _wake.clear()


def start_worker(poll_seconds: float = WORKER_POLL_SECONDS) -> None:
    """Start the delivery thread if it is not running. Queued rows resume at once."""
    global _worker
    if not _worker_enabled():
        return
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return
        _stop.clear()
        _worker = threading.Thread(target=_run, args=(poll_seconds,), daemon=True, name="webhook-worker")
        _worker.start()


def stop_worker(timeout: float = 10.0) -> None:
    global _worker
    with _worker_lock:
        _stop.set()
        _wake.set()
        thread, _worker = _worker, None
    if thread is not None:
        thread.join(timeout)


def wake_worker() -> None:
    """Start the worker if needed and make it look at the queue now."""
    start_worker()
    _wake.set()


def milestone_reached(streak: int) -> bool:
    return streak in STREAK_MILESTONES
