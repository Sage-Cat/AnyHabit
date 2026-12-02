import { Check, Pause, Play } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTimersApi, pauseTimerApi, setTimerTotalApi, startTimerApi } from '../../services/cultivationApi';
import { useAppState } from '../../state/appState';
import { BUTTON_PRIMARY, CARD_CLASS } from './helpers';

const clockText = (minutes) => {
  const seconds = Math.max(0, Math.floor(minutes * 60));
  const hours = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = String(seconds % 60).padStart(2, '0');
  return hours ? `${hours}:${String(mins).padStart(2, '0')}:${secs}` : `${mins}:${secs}`;
};

function TimerControls({ timer, total, busy, onToggle, onSetTotal }) {
  const [draft, setDraft] = useState(null);
  const pendingMinutes = useRef(null);
  const goal = timer.goal_minutes;
  // The last slider position is the exact goal, including a fractional minute.
  const max = goal === null ? 0 : Math.ceil(goal);
  const shown = draft === null ? total : Math.min(draft, goal);
  const done = draft === null && timer.done;
  // The share of the goal already spent, whole percents, never above 100.
  const percent = goal ? Math.min(100, Math.floor((shown / goal) * 100 + 1e-9)) : null;

  const clearDraft = () => {
    pendingMinutes.current = null;
    setDraft(null);
  };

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
              className="w-full cursor-pointer accent-emerald-600"
              aria-label="Хвилин за сьогодні"
              data-testid="timer-slider"
            />
          </div>
        )}
        <button
          type="button"
          onClick={onToggle}
          disabled={busy || draft !== null || done}
          className={`${BUTTON_PRIMARY} inline-flex shrink-0 items-center gap-2`}
          data-testid="timer-toggle"
        >
          {timer.running ? <Pause size={16} /> : done ? <Check size={16} /> : <Play size={16} />}
          {timer.running ? 'Призупинити' : done ? 'Виконано' : 'Запустити'}
        </button>
      </div>
      <p className="mt-2 text-xs text-gray-500" data-testid="timer-status">
        {done
          ? 'Виконано'
          : goal !== null
            ? `залишилось ${clockText(goal - shown)}${timer.running ? '' : ' · пауза'}`
            : timer.running
              ? 'іде'
              : 'пауза'}
      </p>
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
    return () => {
      readId.current += 1;
      clearInterval(sync);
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

  const act = async (call) => {
    if (writing.current) return;
    writing.current = true;
    const id = ++readId.current;
    setBusy(true);
    let needsReload = false;
    try {
      const result = await call();
      if (id === readId.current) update(result);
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
      onToggle={() => act(() => (running ? pauseTimerApi(habitId) : startTimerApi(habitId)))}
      onSetTotal={(minutes) => act(() => setTimerTotalApi(habitId, minutes))}
    />
  );
}
