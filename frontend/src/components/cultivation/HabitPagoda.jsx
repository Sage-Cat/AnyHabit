import { Link } from 'react-router-dom';
import { STAGE_COLOUR } from './stageMeta';

// Five storeys, one per habit level.
const PAGODA_FLOORS = 5;
// Storey widths, in % of the tower: the first is the widest, each higher one clearly narrower.
const BASE_WIDTH = 90;
const TAPER = 12;
const OVERHANG = 8;
const storeyWidth = (floor) => BASE_WIDTH - (floor - 1) * TAPER;

// The tiers of a storey, top-down: a habit climbs from formation to integration, then to the next storey.
// Levels above the fifth share a tier over the fifth storey's integration, so moving on never leads down.
const BEYOND = { stage: 'beyond', label: `Вище ${PAGODA_FLOORS}-го рівня` };
const CHAMBERS = [
  { stage: 'integrated', label: 'Інтегровані' },
  { stage: 'stabilization', label: 'Стабілізація' },
  { stage: 'formation', label: 'Формування' }
];
const STAGES = CHAMBERS.map((chamber) => chamber.stage);
const NEXT_STAGE = { formation: 'Стабілізація', stabilization: 'Інтегрована' };

const levelOf = (habit) => Math.max(1, Math.floor(Number(habit.ladder?.current)) || 1);
const floorOf = (habit) => Math.min(levelOf(habit), PAGODA_FLOORS);
const stageOf = (habit) => (STAGES.includes(habit.stage) ? habit.stage : 'formation');
const chamberOf = (habit) => (levelOf(habit) > PAGODA_FLOORS ? BEYOND.stage : stageOf(habit));
// Floor, not round: 99% must never read as ready.
const percentOf = (habit) => {
  const value = Number(habit.readiness);
  return habit.readiness == null || !Number.isFinite(value)
    ? null
    : Math.max(0, Math.min(100, Math.floor(value * 100)));
};

/** Readiness for the next stage as a ring; an integrated habit gets a full seal instead. */
function Ring({ percent, colour, sealed }) {
  const radius = 7;
  const length = 2 * Math.PI * radius;
  return (
    <svg className="pg-ring" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r={radius} className="pg-ring-track" />
      {sealed ? (
        <circle cx="9" cy="9" r={radius - 2.5} fill={colour} />
      ) : (
        percent > 0 && (
          <circle
            cx="9"
            cy="9"
            r={radius}
            className="pg-ring-arc"
            stroke={colour}
            strokeDasharray={`${(length * percent) / 100} ${length}`}
            transform="rotate(-90 9 9)"
          />
        )
      )}
    </svg>
  );
}

function HabitToken({ habit, heldDays }) {
  const level = levelOf(habit);
  const integrated = habit.stage === 'integrated';
  const planned = habit.stage === 'planned';
  const percent = integrated || planned ? null : percentOf(habit);
  const failed = Boolean(habit.attempt?.failed_on);
  const facts = [habit.stage_label || '', `рівень ${level}`];
  if (percent != null && NEXT_STAGE[habit.stage]) facts.push(`готовність до «${NEXT_STAGE[habit.stage]}» ${percent}%`);
  if (integrated && heldDays) facts.push(`утримується ${heldDays} дн.`);
  if (habit.paused) facts.push('на паузі');
  if (failed) facts.push('спробу провалено');
  return (
    <li
      className={`pg-habit${habit.paused ? ' is-paused' : ''}${failed ? ' is-failed' : ''}`}
      data-testid="pagoda-habit"
      data-habit-id={habit.id}
    >
      <Link
        to={`/practice/${habit.id}`}
        className="pg-token"
        title={`${habit.name}: ${facts.filter(Boolean).join(' · ')}`}
      >
        <span className="pg-main">
          {!planned && <Ring percent={percent ?? 0} colour={STAGE_COLOUR[stageOf(habit)]} sealed={integrated} />}
          <span className="pg-name">{habit.name}</span>
        </span>
        {level > PAGODA_FLOORS && <span className="pg-tag">р. {level}</span>}
        {percent != null && (
          <span className="pg-percent" data-testid="pagoda-percent">
            {percent}%
          </span>
        )}
        {habit.paused && (
          <span className="pg-tag" data-testid="habit-paused">
            пауза
          </span>
        )}
        {failed && <span className="pg-tag is-failed">провал</span>}
      </Link>
    </li>
  );
}

/** A storey's roof with upturned eaves; its flat top is the balcony the next storey stands on. */
function Roof({ floor, lit, top }) {
  // The top roof rises to the finial; the others slope up to a narrow ledge round the storey above.
  const eave = storeyWidth(floor) + OVERHANG;
  const ledge = 1;
  const a = top ? 40 : Math.max(5, ((eave - storeyWidth(floor + 1)) / 2 - ledge) * (100 / eave));
  const b = 100 - a;
  return (
    <div className={`pg-roof${lit ? ' is-lit' : ''}${top ? ' is-top' : ''}`} aria-hidden="true">
      <svg viewBox="0 0 100 30" preserveAspectRatio="none">
        <path
          className="pg-roof-tiles"
          d={`M${a} 0 H${b} Q${b + (a - 2) * 0.3} 15 98 20 Q99.4 17 100 9 Q100.6 22 97 27 H3 Q-0.6 22 0 9 Q0.6 17 2 20 Q${100 - (b + (a - 2) * 0.3)} 15 ${a} 0 Z`}
        />
        <path className="pg-roof-ridge" d={`M${a} 0.6 H${b}`} vectorEffect="non-scaling-stroke" />
        <path className="pg-roof-eave" d="M0 9 Q-0.6 22 3 27 H97 Q100.6 22 100 9" vectorEffect="non-scaling-stroke" />
      </svg>
      <span className="pg-lantern is-left" />
      <span className="pg-lantern is-right" />
    </div>
  );
}

/** The finial: a pole with five rings and a pearl. */
function Spire() {
  return (
    <svg className="pg-spire" viewBox="0 0 40 70" aria-hidden="true">
      <circle cx="20" cy="9" r="8" className="pg-pearl-glow" />
      <circle cx="20" cy="9" r="4.5" className="pg-pearl" />
      <rect x="18.8" y="13" width="2.4" height="52" className="pg-pole" />
      {[0, 1, 2, 3, 4].map((ring) => (
        <ellipse key={ring} cx="20" cy={24 + ring * 8} rx={6 + ring * 1.4} ry="1.8" className="pg-spire-ring" />
      ))}
      <path d="M8 70 Q20 60 32 70 Z" className="pg-spire-base" />
    </svg>
  );
}

/** Background: dusk, a moon, far mountains and mist; nothing of it reaches the text. */
function Scenery() {
  return (
    <div className="pg-scenery" aria-hidden="true">
      <span className="pg-moon" />
      <svg className="pg-hills" viewBox="0 0 1000 300" preserveAspectRatio="none">
        <path d="M0 170 Q90 90 190 150 T380 120 T560 160 T760 100 T1000 150 V300 H0 Z" className="pg-hill-far" />
        <path d="M0 230 Q120 170 250 215 T520 200 T780 220 T1000 190 V300 H0 Z" className="pg-hill-near" />
      </svg>
    </div>
  );
}

/**
 * The habit pagoda: a storey per habit level, and in each storey a tier per stage,
 * so a habit climbs with every stage and level it gains. Planned habits wait at the foot.
 */
function HabitPagoda({ overview }) {
  const habits = [...(overview?.active || []), ...(overview?.integrated || [])];
  const planned = overview?.planned || [];
  const held = Object.fromEntries((overview?.rank?.habits || []).map((item) => [item.habit_id, item.held_days]));
  const above = habits.some((habit) => levelOf(habit) > PAGODA_FLOORS);
  const floors = [];
  for (let floor = PAGODA_FLOORS; floor >= 1; floor -= 1) {
    floors.push({ floor, habits: habits.filter((habit) => floorOf(habit) === floor) });
  }

  return (
    <section className="habit-pagoda" aria-label="Пагода звичок" data-testid="habit-pagoda">
      <header className="pg-head">
        <h2 className="pg-title">Пагода звичок</h2>
        <p className="pg-sub">
          Поверх — рівень звички, ярус у ньому — етап. Кільце й відсоток — готовність до наступного етапу.
        </p>
      </header>
      <div className="pg-scene">
        <Scenery />
        <ol className="pg-tower" aria-label="Поверхи пагоди">
          {floors.map(({ floor, habits: here }, order) => (
            <li
              key={floor}
              className={`pg-floor${here.length ? '' : ' is-empty'}`}
              style={{ '--s': `${storeyWidth(floor)}%` }}
              data-testid="pagoda-floor"
              data-floor={floor}
              aria-label={`Рівень ${floor}${floor === PAGODA_FLOORS && above ? ' і вище' : ''}`}
            >
              {order === 0 && <Spire />}
              <Roof floor={floor} lit={here.length > 0} top={order === 0} />
              <div className="pg-storey">
                <p className="pg-plaque">
                  Рівень {floor}
                  {floor === PAGODA_FLOORS && above ? '+' : ''}
                </p>
                {here.length > 0 && (
                  <ol className="pg-chambers">
                    {(floor === PAGODA_FLOORS && above ? [BEYOND, ...CHAMBERS] : CHAMBERS).map((chamber) => {
                      const inside = here.filter((habit) => chamberOf(habit) === chamber.stage);
                      return (
                        <li
                          key={chamber.stage}
                          className={`pg-chamber${inside.length ? '' : ' is-empty'}`}
                          data-testid="pagoda-chamber"
                          data-stage={chamber.stage}
                        >
                          <p className="pg-chamber-label">{chamber.label}</p>
                          {inside.length > 0 && (
                            <ul className="pg-habits">
                              {inside.map((habit) => (
                                <HabitToken key={habit.id} habit={habit} heldDays={held[habit.id]} />
                              ))}
                            </ul>
                          )}
                        </li>
                      );
                    })}
                  </ol>
                )}
              </div>
            </li>
          ))}
        </ol>
        <div className="pg-base" aria-hidden="true">
          <span className="pg-slab" />
          <span className="pg-slab is-lower" />
          <span className="pg-steps" />
        </div>
        {planned.length > 0 && (
          <div className="pg-ground" data-testid="pagoda-ground">
            <p className="pg-chamber-label">Біля підніжжя — заплановані</p>
            <ul className="pg-habits">
              {planned.map((habit) => (
                <HabitToken key={habit.id} habit={habit} />
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}

export default HabitPagoda;
