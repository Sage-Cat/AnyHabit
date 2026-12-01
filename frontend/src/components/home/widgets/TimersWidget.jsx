import { Check, Pause, Play } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchTimersApi, pauseTimerApi, setTimerTotalApi, startTimerApi } from '../../../services/cultivationApi';
import { useAppState } from '../../../state/appState';
import { WidgetEmptyState, WidgetLoading } from './shared';

/** 95.5 minutes -> "1:35:30"; under an hour -> "35:30". */
const clockText = (minutes) => {
  const seconds = Math.max(0, Math.floor(minutes * 60));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(seconds % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
};

function TimerCard({ timer, total, onToggle, onCommit, busy }) {
  const [draft, setDraft] = useState(null);
  const goal = timer.goal_minutes;
  // Whole minutes on the slider; its end is the goal itself, even a goal like 12.5 min.
  const top = goal === null ? 0 : Math.ceil(goal);
  const shown = draft === null ? total : Math.min(draft, goal);
  const done = draft === null && !timer.running ? timer.done : goal !== null && shown + 1e-9 >= goal;
  const commit = () => {
    if (draft === null) return;
    const value = Math.min(draft, goal);
    setDraft(null);
    onCommit(timer, value);
  };
  // A drag released outside the slider sends no pointerup: save once it rests.
  useEffect(() => {
    if (draft === null) return undefined;
    const id = setTimeout(commit, 600);
    return () => clearTimeout(id);
  });

  return (
    <li
      className="flex flex-col gap-3 rounded-2xl border border-gray-100 bg-stone-50 p-4"
      data-testid="timer"
      data-habit-id={timer.habit_id}
      data-running={timer.running ? 'true' : 'false'}
    >
      <div className="flex items-baseline justify-between gap-3">
        <p className="truncate text-sm font-semibold text-stone-800">{timer.name}</p>
        {goal !== null && <p className="shrink-0 text-xs text-gray-500">ціль {clockText(goal)}</p>}
      </div>
      <div className="flex items-center justify-between gap-4">
        <p className="font-mono text-4xl font-bold tabular-nums text-stone-900" data-testid="timer-clock">
          {clockText(shown)}
        </p>
        <button
          type="button"
          onClick={() => onToggle(timer)}
          disabled={busy || (!timer.running && done)}
          className="inline-flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-stone-900 text-white transition-colors hover:bg-stone-700 disabled:cursor-not-allowed disabled:bg-emerald-500"
          aria-label={timer.running ? 'Пауза' : done ? 'Виконано' : 'Старт'}
          title={timer.running ? 'Пауза' : done ? 'Виконано' : 'Старт'}
          data-testid="timer-toggle"
        >
          {timer.running ? <Pause size={22} /> : done ? <Check size={22} /> : <Play size={22} />}
        </button>
      </div>
      {goal !== null && (
        <input
          type="range"
          min={0}
          max={top}
          step={1}
          value={done ? top : Math.floor(shown)}
          onChange={(event) => setDraft(Number(event.target.value))}
          onPointerUp={commit}
          onKeyUp={commit}
          onBlur={commit}
          disabled={busy}
          className="w-full accent-stone-900"
          aria-label={`${timer.name}: хвилин за сьогодні`}
          data-testid="timer-slider"
        />
      )}
      <p className="text-xs text-gray-500" data-testid="timer-status">
        {done
          ? 'Виконано'
          : goal !== null
            ? `залишилось ${clockText(goal - shown)}${timer.running ? '' : ' · пауза'}`
            : timer.running
              ? 'іде'
              : 'пауза'}
      </p>
    </li>
  );
}

/**
 * Timers of the habits counted in time. A pause writes the run to the day; at
 * the goal the timer stops by itself and the day is done. The slider sets the
 * day's total: moved back below the goal, the day is not done again.
 */
export function TimersWidget() {
  const { notify } = useAppState();
  // The timers and when they were read: a run's clock goes on from there.
  const [loaded, setLoaded] = useState(null);
  const [error, setError] = useState('');
  const [busyId, setBusyId] = useState(null);
  const [now, setNow] = useState(0);
  const settling = useRef(false);
  const timers = loaded?.timers;

  const reload = useCallback(async () => {
    try {
      const data = await fetchTimersApi();
      const at = Date.now();
      settling.current = false;
      setLoaded({ timers: data, at });
      setNow(at);
      setError('');
    } catch (loadError) {
      setError(loadError?.message || 'Не вдалося завантажити таймери');
    }
  }, []);

  useEffect(() => {
    reload();
    // Refresh finished timers at midnight and pick up starts from other clients.
    const sync = setInterval(reload, 60000);
    window.addEventListener('habits-changed', reload);
    return () => {
      clearInterval(sync);
      window.removeEventListener('habits-changed', reload);
    };
  }, [reload]);

  const running = timers?.some((timer) => timer.running);
  useEffect(() => {
    if (!running) return undefined;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [running]);

  const totalOf = (timer) => {
    const run = timer.running ? (timer.elapsed_seconds + Math.max(0, now - loaded.at) / 1000) / 60 : 0;
    const total = timer.logged_minutes + run;
    return timer.running && timer.goal_minutes !== null ? Math.min(total, timer.goal_minutes) : total;
  };

  // At the goal the server stops the run and writes it; read it back once.
  const reached = timers?.some(
    (timer) => timer.running && timer.goal_minutes !== null && totalOf(timer) >= timer.goal_minutes
  );
  useEffect(() => {
    if (!reached || settling.current) return;
    settling.current = true;
    reload().then(() => window.dispatchEvent(new Event('habits-changed')));
  }, [reached, reload]);

  const act = async (timer, call) => {
    setBusyId(timer.habit_id);
    try {
      await call();
      window.dispatchEvent(new Event('habits-changed'));
    } catch (actionError) {
      notify.error(actionError?.message || 'Не вдалося змінити таймер');
      reload();
    } finally {
      setBusyId(null);
    }
  };

  if (!timers && !error) return <WidgetLoading />;
  if (error && !timers) return <WidgetEmptyState title="Таймери недоступні" hint={error} />;
  if (timers.length === 0) {
    return (
      <div data-testid="timers-empty" className="h-full">
        <WidgetEmptyState title="Немає звичок із таймером" hint="Потрібна звичка-накопичення в хв чи год із ціллю." />
      </div>
    );
  }

  return (
    <ul className="grid gap-3 sm:grid-cols-2" data-testid="timers">
      {timers.map((timer) => (
        <TimerCard
          key={timer.habit_id}
          timer={timer}
          total={totalOf(timer)}
          busy={busyId === timer.habit_id}
          onToggle={(item) =>
            act(item, () => (item.running ? pauseTimerApi(item.habit_id) : startTimerApi(item.habit_id)))
          }
          onCommit={(item, minutes) => act(item, () => setTimerTotalApi(item.habit_id, minutes))}
        />
      ))}
    </ul>
  );
}
