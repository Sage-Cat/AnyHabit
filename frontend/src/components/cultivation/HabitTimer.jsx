import { Check, Pause, Play } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchTimersApi,
  pauseTimerApi,
  setTimerCheckApi,
  setTimerTotalApi,
  startTimerApi
} from '../../services/cultivationApi';
import { useAppState } from '../../state/appState';
import { formatTime } from '../../utils/date';
import { BUTTON_PRIMARY, CARD_CLASS, DAY_STATUS_LABELS } from './helpers';
import { CHECK_CHOICES, TIMERS_CHANGED, announceTimers, askToNotify } from './presence';

const clockText = (minutes) => {
  const seconds = Math.max(0, Math.floor(minutes * 60));
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = String(seconds % 60).padStart(2, '0');
  return hours ? `${hours}:${String(mins).padStart(2, '0')}:${secs}` : `${mins}:${secs}`;
};

function TimerControls({ timer, total, busy, onToggle, onSetTotal, onSetCheck }) {
  const [draft, setDraft] = useState(null);
  const pendingMinutes = useRef(null);
  const goal = timer.goal_minutes;
  // The last slider position is the exact goal, including a fractional minute.
  const max = goal === null ? 0 : Math.ceil(goal);
  const shown = draft === null ? total : Math.min(draft, goal);
  const reached = draft === null && (timer.goal_reached ?? timer.done);
  const dayOff = timer.off_schedule;
  // The share of the goal already spent, whole percents, never above 100.
  const percent = goal ? Math.min(100, Math.floor((shown / goal) * 100 + 1e-9)) : null;

  const clearDraft = () => {
    pendingMinutes.current = null;
    setDraft(null);
  };

  const checkChoices = CHECK_CHOICES.includes(timer.check_minutes)
    ? CHECK_CHOICES
    : [...CHECK_CHOICES, timer.check_minutes].filter(Boolean).sort((a, b) => a - b);
  // Without notifications the question shows only on an open AnyHabit page.
  const blocked =
    Boolean(timer.check_minutes) && typeof Notification !== 'undefined' && Notification.permission === 'denied';
  const checkText = timer.running
    ? timer.check_at && `спитаю, чи ви ще працюєте, о ${formatTime(timer.check_at)}`
    : timer.missed_at && `Зупинено о ${formatTime(timer.missed_at)}: ви не підтвердили, що ще працюєте`;

  const commit = () => {
    if (pendingMinutes.current === null) return;
    const minutes = Math.min(pendingMinutes.current, goal);
    clearDraft();
    onSetTotal(minutes);
  };

  return (
    <section
      className={`${CARD_CLASS} mx-4 mb-6 md:mx-10`}
      aria-label="Таймер"
      data-testid="timer"
      data-habit-id={timer.habit_id}
      data-running={timer.running ? 'true' : 'false'}
    >
      {/* One full-width line: clock, then the day's share of the goal on the slider, then the button. */}
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <div className="shrink-0">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-gray-500">Таймер</h2>
          <p className="font-mono text-3xl font-bold tabular-nums text-stone-900 sm:text-4xl" data-testid="timer-clock">
            {clockText(shown)}
          </p>
        </div>
        {goal !== null && (
          <div className="min-w-[12rem] flex-1">
            <div className="mb-1 flex items-baseline justify-between gap-3">
              <span className="text-lg font-bold tabular-nums text-stone-900" data-testid="timer-percent">
                {percent}%
              </span>
              <span className="text-xs text-gray-500">ціль {clockText(goal)}</span>
            </div>
            <input
              type="range"
              min={0}
              max={max}
              step={1}
              value={shown >= goal ? max : Math.floor(shown)}
              onChange={(event) => {
                pendingMinutes.current = event.currentTarget.valueAsNumber;
                setDraft(pendingMinutes.current);
              }}
              onPointerDown={(event) => {
                if (event.button === 0) event.currentTarget.setPointerCapture(event.pointerId);
              }}
              onPointerUp={commit}
              onPointerCancel={clearDraft}
              onKeyUp={commit}
              onBlur={commit}
              disabled={busy}
              className={`w-full cursor-pointer ${dayOff ? 'accent-stone-500' : 'accent-emerald-600'}`}
              aria-label="Хвилин за сьогодні"
              data-testid="timer-slider"
            />
          </div>
        )}
        <button
          type="button"
          onClick={onToggle}
          disabled={busy || draft !== null || reached}
          className={`${BUTTON_PRIMARY} inline-flex shrink-0 items-center gap-2`}
          data-testid="timer-toggle"
        >
          {timer.running ? <Pause size={16} /> : reached && !dayOff ? <Check size={16} /> : <Play size={16} />}
          {timer.running ? 'Призупинити' : reached ? (dayOff ? 'Ліміт таймера' : 'Виконано') : 'Запустити'}
        </button>
      </div>
      <p className="mt-2 text-xs text-gray-500" data-testid="timer-status">
        {dayOff
          ? DAY_STATUS_LABELS.off_schedule
          : reached
          ? 'Виконано'
          : goal !== null
            ? `залишилось ${clockText(goal - shown)}${timer.running ? '' : ' · пауза'}`
            : timer.running
              ? 'іде'
              : 'пауза'}
      </p>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-gray-100 pt-3 text-xs text-gray-500">
        <p
          className={timer.missed_at && !timer.running ? 'font-medium text-amber-700' : ''}
          data-testid="timer-check-status"
        >
          {checkText || ''}
        </p>
        <label className="inline-flex items-center gap-2">
          Питати, чи я ще працюю
          <select
            value={timer.check_minutes ?? ''}
            onChange={(event) => onSetCheck(event.currentTarget.value ? Number(event.currentTarget.value) : null)}
            disabled={busy}
            className="rounded-lg border border-gray-200 bg-white px-2 py-1 text-xs text-stone-700"
            data-testid="timer-check"
          >
            <option value="">ні</option>
            {checkChoices.map((minutes) => (
              <option key={minutes} value={minutes}>
                кожні {minutes} хв
              </option>
            ))}
          </select>
        </label>
        {blocked && (
          <p className="w-full text-amber-700" data-testid="timer-check-blocked">
            Браузер блокує сповіщення цього сайту, тож питання з’явиться лише на відкритій сторінці AnyHabit. Дозвольте
            сповіщення в налаштуваннях сайту (значок ліворуч від адреси).
          </p>
        )}
      </div>
    </section>
  );
}

export default function HabitTimer({ habitId }) {
  const { notify } = useAppState();
  const [timer, setTimer] = useState(null);
  const [now, setNow] = useState(0);
  const [busy, setBusy] = useState(false);
  const latest = useRef(null);
  const readId = useRef(0);
  const writing = useRef(false);
  const origin = useRef({});

  const update = useCallback((next) => {
    const previous = latest.current;
    const receivedAt = Date.now();
    latest.current = next;
    setTimer(next ? { ...next, receivedAt } : null);
    setNow(receivedAt);
    if (
      next &&
      (next.logged_minutes !== (previous?.logged_minutes ?? 0) || (previous && previous.date !== next.date))
    ) {
      window.dispatchEvent(new Event('habits-changed'));
    }
  }, []);

  const reload = useCallback(async () => {
    if (writing.current) return;
    const id = ++readId.current;
    try {
      const timers = await fetchTimersApi();
      if (id === readId.current) update(timers.find((item) => item.habit_id === habitId) || null);
    } catch (error) {
      if (id === readId.current) notify.error(error?.message || 'Не вдалося завантажити таймер');
    }
  }, [habitId, notify, update]);

  useEffect(() => {
    reload();
    const sync = setInterval(reload, 60000);
    const onChange = (event) => {
      if (event.detail?.origin !== origin.current) reload();
    };
    window.addEventListener(TIMERS_CHANGED, onChange);
    return () => {
      readId.current += 1;
      clearInterval(sync);
      window.removeEventListener(TIMERS_CHANGED, onChange);
    };
  }, [reload]);

  const running = timer?.running;
  useEffect(() => {
    if (!running) return undefined;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [running]);

  const elapsed = running ? timer.elapsed_seconds + Math.max(0, now - timer.receivedAt) / 1000 : 0;
  const total = timer ? timer.logged_minutes + elapsed / 60 : 0;
  const goal = timer?.goal_minutes ?? null;
  const reached = running && goal !== null && total >= goal;
  useEffect(() => {
    if (reached) reload();
  }, [reached, reload]);
  // An unanswered presence check has stopped the run on the server: show what was counted.
  // The server's times are read on this clock, so a clock running wrong here does not matter.
  const skew = timer?.now ? Date.parse(timer.now) - timer.receivedAt : 0;
  const answerBy = running && timer.check_answer_by ? Date.parse(timer.check_answer_by) - skew : null;
  const unanswered = answerBy !== null && now >= answerBy;
  useEffect(() => {
    if (unanswered) reload();
  }, [unanswered, reload]);

  const act = async (call) => {
    if (writing.current) return;
    writing.current = true;
    const id = ++readId.current;
    setBusy(true);
    let needsReload = false;
    try {
      const result = await call();
      if (id === readId.current) update(result);
      announceTimers(origin.current);
    } catch (error) {
      if (id === readId.current) {
        needsReload = true;
        notify.error(error?.message || 'Не вдалося змінити таймер');
      }
    } finally {
      writing.current = false;
      if (id === readId.current) {
        setBusy(false);
        if (needsReload) reload();
      }
    }
  };

  if (!timer) return null;

  return (
    <TimerControls
      key={timer.date}
      timer={timer}
      total={running && goal !== null ? Math.min(total, goal) : total}
      busy={busy}
      onToggle={() => {
        if (!running && timer.check_minutes) askToNotify();
        act(() => (running ? pauseTimerApi(habitId) : startTimerApi(habitId)));
      }}
      onSetTotal={(minutes) => act(() => setTimerTotalApi(habitId, minutes))}
      onSetCheck={(minutes) => {
        if (minutes) askToNotify();
        act(() => setTimerCheckApi(habitId, minutes));
      }}
    />
  );
}
