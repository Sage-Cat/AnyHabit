import { useCallback, useEffect, useRef, useState } from 'react';
import { confirmTimerApi, fetchTimersApi, pauseTimerApi } from '../../services/cultivationApi';
import { useAppState } from '../../state/appState';
import { formatTime } from '../../utils/date';
import { BUTTON_PRIMARY, BUTTON_SECONDARY } from './helpers';
import { TIMERS_CHANGED, announceTimers, desktopNotice } from './presence';

// Often while a timer may ask, rarely otherwise: a check never comes sooner than five minutes after a start.
const POLL_ASKING_MS = 30000;
const POLL_IDLE_MS = 120000;
const TITLE_PREFIX = 'Ви ще працюєте? · ';
const REPORTED_KEY = 'anyhabit-missed-checks';
const moment = (iso) => (iso ? Date.parse(iso) : null);
const waitingAt = (timers, now) =>
  timers.filter(
    (timer) => timer.running && timer.check_at && now >= moment(timer.check_at) && now < moment(timer.check_answer_by)
  );
const reportKey = (timer) => `${timer.habit_id}@${timer.missed_at}`;

/** Runs stopped by a missed check and not told yet; kept across reloads so each is told once. */
function takeUnreported(timers) {
  let reported = [];
  try {
    reported = JSON.parse(localStorage.getItem(REPORTED_KEY) || '[]');
  } catch {
    reported = [];
  }
  const fresh = timers.filter((timer) => timer.missed_at && !reported.includes(reportKey(timer)));
  if (fresh.length) {
    try {
      localStorage.setItem(REPORTED_KEY, JSON.stringify([...reported, ...fresh.map(reportKey)].slice(-50)));
    } catch {
      // Without storage a stopped run may be told again after a reload.
    }
  }
  return fresh;
}

/**
 * Asks on every page whether the user still works on a running timer, with a desktop notification
 * that answers on a click. Unanswered, the server stops the run and counts it only up to the question.
 */
export default function TimerPresenceCheck() {
  const { notify } = useAppState();
  const [timers, setTimers] = useState([]);
  const [now, setNow] = useState(0);
  const [busy, setBusy] = useState(null);
  const skew = useRef(0); // the server's clock minus this one: a wrong clock here must not hide a question
  const asked = useRef(new Map()); // habit id -> { checkAt, notice } of a question shown
  const origin = useRef({});

  const load = useCallback(async () => {
    try {
      const next = await fetchTimersApi();
      const list = Array.isArray(next) ? next : [];
      const serverNow = moment(list[0]?.now);
      if (serverNow !== null) skew.current = serverNow - Date.now();
      setTimers(list);
    } catch {
      // The timer card reports a failed load; the prompt only tries again later.
    }
    setNow(Date.now() + skew.current);
  }, []);

  const answer = useCallback(
    async (habitId, working) => {
      asked.current.get(habitId)?.notice?.close();
      setBusy(habitId);
      try {
        await (working ? confirmTimerApi(habitId) : pauseTimerApi(habitId));
        announceTimers(origin.current);
      } catch (error) {
        notify.error(error?.message || 'Не вдалося відповісти');
      } finally {
        setBusy(null);
        load();
      }
    },
    [load, notify]
  );

  useEffect(() => {
    load();
    const onChange = (event) => {
      if (event.detail?.origin !== origin.current) load();
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') load();
    };
    window.addEventListener(TIMERS_CHANGED, onChange);
    document.addEventListener('visibilitychange', onVisible);
    const shown = asked.current;
    return () => {
      window.removeEventListener(TIMERS_CHANGED, onChange);
      document.removeEventListener('visibilitychange', onVisible);
      for (const { notice } of shown.values()) notice?.close();
    };
  }, [load]);

  const checking = timers.some((timer) => timer.running && timer.check_minutes);
  useEffect(() => {
    const poll = setInterval(load, checking ? POLL_ASKING_MS : POLL_IDLE_MS);
    return () => clearInterval(poll);
  }, [load, checking]);

  // Wake up exactly when a question is due or its answer time runs out, between the regular polls.
  useEffect(() => {
    const at = Date.now() + skew.current;
    const next = timers
      .filter((timer) => timer.running)
      .flatMap((timer) => [moment(timer.check_at), moment(timer.check_answer_by)])
      .filter((value) => value !== null && value > at);
    if (!next.length) return undefined;
    const wake = setTimeout(load, Math.min(Math.min(...next) - at + 500, POLL_ASKING_MS));
    return () => clearTimeout(wake);
  }, [timers, load]);

  // One desktop notification per question; a run stopped for want of an answer is told once.
  useEffect(() => {
    const open = new Set();
    for (const timer of waitingAt(timers, now)) {
      open.add(timer.habit_id);
      const seen = asked.current.get(timer.habit_id);
      if (seen?.checkAt === timer.check_at) continue;
      seen?.notice?.close();
      const notice = desktopNotice('Ви ще працюєте?', {
        body: `«${timer.name}»: натисніть, щоб підтвердити. Без відповіді таймер зупиниться о ${formatTime(timer.check_answer_by)}.`,
        tag: `habit-check-${timer.habit_id}`,
        requireInteraction: true
      });
      if (notice) {
        notice.onclick = () => {
          notice.close();
          answer(timer.habit_id, true);
        };
      }
      asked.current.set(timer.habit_id, { checkAt: timer.check_at, notice });
    }
    for (const [habitId, seen] of asked.current) {
      if (open.has(habitId)) continue;
      seen.notice?.close();
      asked.current.delete(habitId);
    }
    for (const timer of takeUnreported(timers.filter((item) => !item.running))) {
      const text = `Таймер «${timer.name}» зупинено: ви не підтвердили, що працюєте. Зараховано час до ${formatTime(timer.missed_at)}.`;
      notify.info(text, { duration: 0 });
      desktopNotice('Таймер зупинено', { body: text, tag: `habit-check-${timer.habit_id}` });
    }
  }, [timers, now, answer, notify]);

  const waiting = waitingAt(timers, now);
  const asking = waiting.length > 0;
  // The page may rename the tab meanwhile, so the hint is put back on each poll and only it is removed.
  useEffect(() => {
    if (!asking) return undefined;
    if (!document.title.startsWith(TITLE_PREFIX)) document.title = `${TITLE_PREFIX}${document.title}`;
    return () => {
      if (document.title.startsWith(TITLE_PREFIX)) document.title = document.title.slice(TITLE_PREFIX.length);
    };
  }, [asking, now]);

  return (
    <div
      className="pointer-events-none fixed inset-x-0 bottom-4 z-[85] flex flex-col items-center gap-2 px-4"
      aria-live="assertive"
    >
      {waiting.map((timer) => (
        <section
          key={timer.habit_id}
          aria-labelledby={`presence-${timer.habit_id}`}
          className="app-toast pointer-events-auto w-full max-w-md rounded-2xl border border-amber-300 bg-white px-4 py-3 text-sm text-stone-800 shadow-lg"
          data-testid="presence-check"
          data-habit-id={timer.habit_id}
        >
          <p id={`presence-${timer.habit_id}`} className="font-semibold text-stone-900">
            Ви ще працюєте над «{timer.name}»?
          </p>
          <p className="mt-1 text-xs text-gray-500">
            Без відповіді до {formatTime(timer.check_answer_by)} таймер зупиниться й зарахує час лише до{' '}
            {formatTime(timer.check_at)}.
          </p>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              className={BUTTON_PRIMARY}
              onClick={() => answer(timer.habit_id, true)}
              disabled={busy === timer.habit_id}
              data-testid="presence-confirm"
            >
              Так, працюю
            </button>
            <button
              type="button"
              className={BUTTON_SECONDARY}
              onClick={() => answer(timer.habit_id, false)}
              disabled={busy === timer.habit_id}
              data-testid="presence-stop"
            >
              Ні, зупинити
            </button>
          </div>
        </section>
      ))}
    </div>
  );
}
