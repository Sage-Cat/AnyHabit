import { useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { formatDay } from './helpers';
import { rankEmblemUrl } from './rankEmblems';

/** An id usable in `url(#…)`: React's own carries punctuation. */
const useSvgId = () => `cs${useId().replace(/[^a-zA-Z0-9]/g, '')}`;

// The realms of the default ladder of fourteen ranks, from the base up; a custom ladder has none.
const REALMS = [
  { name: 'Світ смертних', from: 0, to: 0, tone: 'mortal' },
  { name: 'Царство адептів', from: 1, to: 3, tone: 'adept' },
  { name: 'Царство магів', from: 4, to: 6, tone: 'mage' },
  { name: 'Зоряне царство', from: 7, to: 9, tone: 'star' },
  { name: 'Царство законів', from: 10, to: 11, tone: 'law' },
  { name: 'Вічність', from: 12, to: 12, tone: 'eternity' },
  { name: 'Шлях', from: 13, to: 13, tone: 'way' }
];
const DEFAULT_LADDER_SIZE = 14;

const TONES = {
  mortal: { main: '#a8a29e', glow: '#e7e5e4', deep: '#44403c' },
  adept: { main: '#34d399', glow: '#a7f3d0', deep: '#065f46' },
  mage: { main: '#38bdf8', glow: '#bae6fd', deep: '#075985' },
  star: { main: '#fbbf24', glow: '#fde68a', deep: '#92400e' },
  law: { main: '#a78bfa', glow: '#ddd6fe', deep: '#5b21b6' },
  eternity: { main: '#cbd5e1', glow: '#f8fafc', deep: '#475569' },
  way: { main: '#fde68a', glow: '#fffbeb', deep: '#b45309' }
};
const TONE_ORDER = ['mortal', 'adept', 'mage', 'star', 'law', 'eternity', 'way'];

// One tier of the tower: its height, the platform's top and radii, the emblem above it,
// the space between them and the rim of the emblem's medallion.
const ART_WIDTH = 120;
const GEOMETRY = {
  full: { height: 58, top: 42, rx: 44, ry: 7, emblem: 24, gap: 5, rim: 4 },
  compact: { height: 30, top: 20, rx: 28, ry: 4.5, emblem: 13, gap: 2.5, rim: 2.5 },
  current: { height: 96, top: 76, rx: 50, ry: 8, emblem: 0, gap: 0, rim: 0 }
};

/** Each rank's realm: the default ladder's seven, or one plain tier per rank of a custom ladder. */
function realmsOf(ladder, custom) {
  if (!custom && ladder.length === DEFAULT_LADDER_SIZE) return REALMS;
  const last = Math.max(1, ladder.length - 1);
  return ladder.map((step) => ({
    name: null,
    from: step.index,
    to: step.index,
    tone: TONE_ORDER[Math.round((step.index / last) * (TONE_ORDER.length - 1))]
  }));
}

function stateOf(index, rank) {
  if (index === rank.index) return 'current';
  if (index < rank.index) return 'passed';
  if (rank.next && index === rank.next.index) return 'next';
  if (index <= (rank.peak_index ?? -1)) return 'lost';
  return 'future';
}

/** A repeatable sky: the same stars on every render. */
function starsOf(count) {
  let seed = 7;
  const random = () => {
    seed = (seed * 16807) % 2147483647;
    return (seed - 1) / 2147483646;
  };
  return Array.from({ length: count }, (_, index) => ({
    x: random() * 1000,
    y: random() * 560,
    r: 0.4 + random() * 1.2,
    opacity: 0.3 + random() * 0.6,
    twinkle: index % 6 === 0,
    delay: random() * 4
  }));
}
const STARS = starsOf(90);

// The scene's lines of text, and how far (px) beyond a star's edge they are kept clear of it.
const TEXT_LINES = '.cs-head h2, .cs-head p, .cs-tower p, .cs-realm span';
const STAR_CLEARANCE = 4;

/**
 * The stars that fall on a line of text, by index: they are hidden, so a star never reads
 * as part of a letter.  Measured after layout and again whenever the scene changes size.
 */
function useStarsOverText(skyRef, watch) {
  const [over, setOver] = useState('');
  useLayoutEffect(() => {
    const sky = skyRef.current;
    const scene = sky?.closest('.cult-scheme');
    if (!scene) return undefined;
    const measure = () => {
      const ctm = sky.getScreenCTM();
      if (!ctm) return;
      const lines = [...scene.querySelectorAll(TEXT_LINES)].flatMap((element) => {
        const range = document.createRange();
        range.selectNodeContents(element);
        return [...range.getClientRects()];
      });
      const hidden = STARS.flatMap((star, index) => {
        const { x, y } = new DOMPoint(star.x, star.y).matrixTransform(ctm);
        const reach = star.r * ctm.a + STAR_CLEARANCE;
        const near = lines.some(
          (line) => x > line.left - reach && x < line.right + reach && y > line.top - reach && y < line.bottom + reach
        );
        return near ? [index] : [];
      });
      setOver(hidden.join(' '));
    };
    measure();
    document.fonts?.ready.then(measure);
    const observer = new ResizeObserver(measure);
    observer.observe(scene);
    return () => observer.disconnect();
  }, [skyRef, watch]);
  return useMemo(() => new Set(over.split(' ').filter(Boolean).map(Number)), [over]);
}

/** The night sky behind the tower; `watch` changes whenever the text over it may have moved. */
function Sky({ watch }) {
  const id = useSvgId();
  const ref = useRef(null);
  const over = useStarsOverText(ref, watch);
  return (
    <svg ref={ref} className="cs-sky" viewBox="0 0 1000 700" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs>
        <radialGradient id={`${id}-nebula`}>
          <stop offset="0" stopColor="#7c3aed" stopOpacity="0.32" />
          <stop offset="1" stopColor="#7c3aed" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}-nebula2`}>
          <stop offset="0" stopColor="#0ea5e9" stopOpacity="0.22" />
          <stop offset="1" stopColor="#0ea5e9" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}-moon`}>
          <stop offset="0" stopColor="#fef9c3" stopOpacity="0.95" />
          <stop offset="0.55" stopColor="#fde68a" stopOpacity="0.55" />
          <stop offset="1" stopColor="#fde68a" stopOpacity="0" />
        </radialGradient>
        <linearGradient id={`${id}-mist`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#cbd5e1" stopOpacity="0" />
          <stop offset="1" stopColor="#cbd5e1" stopOpacity="0.16" />
        </linearGradient>
      </defs>
      <ellipse cx="260" cy="190" rx="330" ry="150" fill={`url(#${id}-nebula)`} />
      <ellipse cx="760" cy="330" rx="300" ry="170" fill={`url(#${id}-nebula2)`} />
      {STARS.map((star, index) => (
        <circle
          key={`${star.x}-${star.y}`}
          cx={star.x}
          cy={star.y}
          r={star.r}
          fill="#f8fafc"
          opacity={star.opacity}
          className={`cs-star${star.twinkle ? ' is-twinkle' : ''}`}
          visibility={over.has(index) ? 'hidden' : undefined}
          style={star.twinkle ? { animationDelay: `${star.delay}s` } : undefined}
        />
      ))}
      <circle cx="930" cy="160" r="70" fill={`url(#${id}-moon)`} />
      <circle cx="930" cy="160" r="26" fill="#fefce8" opacity="0.9" />
      <path
        d="M0 600 L70 548 L130 576 L210 500 L290 566 L360 530 L440 586 L520 512 L600 570 L680 520 L760 580 L850 506 L930 560 L1000 532 L1000 700 L0 700Z"
        fill="#13243a"
      />
      <path
        d="M0 640 L90 596 L170 626 L250 584 L340 632 L430 600 L520 640 L610 596 L700 636 L790 598 L880 640 L1000 606 L1000 700 L0 700Z"
        fill="#0c182a"
      />
      <rect x="0" y="470" width="1000" height="230" fill={`url(#${id}-mist)`} />
    </svg>
  );
}

// How high the seated figure rises over its platform: the light shows above its head.
const FIGURE_HEIGHT = 40;

/** A figure seated in meditation, with its aura; `base` is the platform it sits on. */
function Figure({ cx, base, aura }) {
  return (
    <g transform={`translate(${cx - 24} ${base - FIGURE_HEIGHT + 0.5})`}>
      <circle cx="24" cy="20" r="27" fill={`url(#${aura})`} className="cs-aura" />
      <g className="cs-figure">
        <circle cx="24" cy="2.4" r="1.6" />
        <circle cx="24" cy="7.6" r="4.1" />
        <path d="M22.3 12.4C22.3 13.7 21.5 14.3 19.7 14.7C16.7 15.3 14.7 16.9 13.9 19.7L11.5 27.3C11 28.9 11.7 30.3 13.3 30.7L20.5 32.1H27.5L34.7 30.7C36.3 30.3 37 28.9 36.5 27.3L34.1 19.7C33.3 16.9 31.3 15.3 28.3 14.7C26.5 14.3 25.7 13.7 25.7 12.4ZM17.8 21.2L15.6 28.5L19.7 29.3C19.5 26.2 18.9 23.4 17.8 21.2ZM30.2 21.2L32.4 28.5L28.3 29.3C28.5 26.2 29.1 23.4 30.2 21.2Z" />
        <path d="M4.5 38.6C6 34.4 12.5 32.6 18 33.2H30C35.5 32.6 42 34.4 43.5 38.6C40.5 41.4 7.5 41.4 4.5 38.6Z" />
      </g>
    </g>
  );
}

/**
 * The light column through one tier: lit below the current rank, rising from the seated
 * figure's head towards the next one by «Прорив», faint above.  `rise` is how far the
 * light climbs into the current tier (`above`) and into the next one (`below`).
 */
function beamOf(state, index, top, height, rise, last) {
  const parts = [];
  const add = (from, to, kind) => to > from && parts.push({ from, to, kind });
  if (index > 0) {
    if (state === 'current' || state === 'passed') add(top, height, 'lit');
    else if (state === 'next' && rise.below > 0) {
      add(height - rise.below, height, 'rise');
      add(top, height - rise.below, 'dim');
    } else add(top, height, 'dim');
  }
  if (!last) {
    const reach = state === 'current' ? top - FIGURE_HEIGHT : top;
    if (state === 'passed') add(0, top, 'lit');
    else if (state === 'current' && rise.above > 0) {
      add(reach - rise.above, reach, 'rise');
      add(0, reach - rise.above, 'dim');
    } else add(0, reach, 'dim');
  }
  return parts;
}

/**
 * A tier's drawing: the platform, its emblem or the seated figure, the light through it.
 * The emblem sits on a dark medallion, so the light passes behind it rather than across.
 * A row taller than the drawing, its text wrapped, carries the light on above and below.
 */
function TierArt({ index, state, tone, geometry, rise, last, percent }) {
  const id = useSvgId();
  const cx = ART_WIDTH / 2;
  const { height, top, rx, ry, emblem, gap, rim } = geometry;
  const lit = state === 'current' || state === 'passed';
  const ring = state === 'next' && percent != null ? emblem / 2 + 6 : 0;
  const ringLength = 2 * Math.PI * ring;
  const emblemTop = top - ry - emblem - gap;
  const emblemMid = emblemTop + emblem / 2;
  const beam = beamOf(state, index, top, height, rise, last);
  const fill = (part) => `cs-fill${part ? ` is-${part.kind}` : ''}`;
  return (
    <div className="cs-art" aria-hidden="true">
      <span className={fill(beam.find((part) => part.from === 0))} />
      <div className="cs-art-body" style={{ height }}>
        <svg width={ART_WIDTH} height={height} viewBox={`0 0 ${ART_WIDTH} ${height}`}>
          <defs>
            <linearGradient id={`${id}-top`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={tone.glow} />
              <stop offset="1" stopColor={tone.main} />
            </linearGradient>
            <linearGradient id={`${id}-rock`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={tone.deep} />
              <stop offset="1" stopColor={tone.deep} stopOpacity="0" />
            </linearGradient>
            <radialGradient id={`${id}-aura`}>
              <stop offset="0" stopColor={tone.glow} stopOpacity="0.95" />
              <stop offset="0.5" stopColor={tone.main} stopOpacity="0.35" />
              <stop offset="1" stopColor={tone.main} stopOpacity="0" />
            </radialGradient>
          </defs>
          {beam.map((part) => (
            <g key={`${part.kind}-${part.from}`} className={`cs-beam is-${part.kind}`}>
              {part.kind !== 'dim' && <line x1={cx} x2={cx} y1={part.from} y2={part.to} className="cs-beam-glow" />}
              <line x1={cx} x2={cx} y1={part.from} y2={part.to} className="cs-beam-core" />
            </g>
          ))}
          {lit && <ellipse cx={cx} cy={top + 2} rx={rx * 1.2} ry={ry * 2.4} fill={`url(#${id}-aura)`} opacity="0.55" />}
          <path
            d={`M${cx - rx} ${top}C${cx - rx * 0.5} ${top + ry * 2.6} ${cx + rx * 0.5} ${top + ry * 2.6} ${cx + rx} ${top}Z`}
            fill={`url(#${id}-rock)`}
          />
          <ellipse
            cx={cx}
            cy={top}
            rx={rx}
            ry={ry}
            fill={`url(#${id}-top)`}
            className={`cs-platform${state === 'lost' ? ' is-lost' : ''}`}
          />
          {state === 'current' && <Figure cx={cx} base={top} aura={`${id}-aura`} />}
          {emblem > 0 && <circle cx={cx} cy={emblemMid} r={emblem / 2 + rim} className="cs-medal" />}
          {ring > 0 && (
            <g transform={`rotate(-90 ${cx} ${emblemMid})`}>
              <circle cx={cx} cy={emblemMid} r={ring} className="cs-ring-track" />
              {percent > 0 && (
                <circle
                  cx={cx}
                  cy={emblemMid}
                  r={ring}
                  className="cs-ring"
                  strokeDasharray={`${(ringLength * percent) / 100} ${ringLength}`}
                />
              )}
            </g>
          )}
        </svg>
        {emblem > 0 && (
          <span
            className="cs-emblem"
            style={{
              left: cx - emblem / 2,
              top: emblemTop,
              width: emblem,
              height: emblem,
              mask: `url("${rankEmblemUrl(index)}") center / contain no-repeat`,
              WebkitMask: `url("${rankEmblemUrl(index)}") center / contain no-repeat`
            }}
          />
        )}
      </div>
      <span className={fill(beam.find((part) => part.to === height))} />
    </div>
  );
}

/** A short date, with its year once it is not this year's. */
const shortDay = (value) =>
  formatDay(value, {
    day: 'numeric',
    month: 'short',
    ...(String(value).startsWith(String(new Date().getFullYear())) ? {} : { year: 'numeric' })
  });

/** What a tier says under its name. */
function noteOf(state, step, reached, percent, peak) {
  const proposal = step.confirmed === false ? ' (пропозиція)' : '';
  if (state === 'current') return reached ? `з ${shortDay(reached)}` : '';
  if (state === 'passed') return reached ? `досягнуто ${shortDay(reached)}` : 'пройдено';
  if (state === 'next') {
    const again = step.index <= peak ? ' · уже досягали' : '';
    const conditions = step.progress?.length
      ? step.progress
          .map((item) =>
            item.have != null && item.need != null
              ? `${item.label.toLowerCase()} ${item.have}/${item.need}`
              : item.label.toLowerCase()
          )
          .join(' · ')
      : step.requirement;
    return `${percent != null ? `готовність ${percent}% · ` : ''}${conditions}${proposal}${again}`;
  }
  if (state === 'lost') return `досягали${reached ? ` ${shortDay(reached)}` : ''} · ${step.requirement}${proposal}`;
  return `${step.requirement}${proposal}`;
}

/**
 * The cultivation scheme: every rank a tier of a tower in the night sky, the light
 * rising from the base to where the user sits, and on towards the next tier as far as
 * «Прорив» has come.  Tiers far from the current one are drawn small, so it stays in view.
 */
function CultivationScheme({ rank }) {
  const ladder = rank?.ladder || [];
  if (!ladder.length) return null;
  const count = ladder.length;
  const current = Math.min(Math.max(rank.index || 0, 0), count - 1);
  const placed = { ...rank, index: current };
  const realms = realmsOf(ladder, rank.custom_ladder);
  const named = realms.some((realm) => realm.name);
  const realmOf = (index) => realms.find((realm) => index >= realm.from && index <= realm.to) || realms[0];
  const next = rank.next && rank.next.index < count ? rank.next : null;
  const percent = next?.breakthrough == null ? null : Math.max(0, Math.min(100, Math.round(next.breakthrough)));
  const peak = rank.peak_index ?? current;
  // A rank is dated by the last climb to it; the current one by the last move to it, a fall included.
  const reached = {};
  let since = null;
  [...(rank.history || [])]
    .sort((a, b) => String(a.date).localeCompare(String(b.date)))
    .forEach((entry) => {
      if (entry.to > entry.from) reached[entry.to] = entry.date;
      if (entry.to === current) since = entry.date;
    });

  const low = current - 2;
  const high = (next ? next.index : current) + 1;
  const geometryOf = (index, state) => {
    if (state === 'current') return GEOMETRY.current;
    return index < low || index > high ? GEOMETRY.compact : GEOMETRY.full;
  };

  // How far the light has climbed from the current platform towards the next one.
  const rise = { above: 0, below: 0 };
  if (next && percent) {
    const nextGeometry = geometryOf(next.index, 'next');
    const headroom = GEOMETRY.current.top - FIGURE_HEIGHT;
    const way = headroom + (nextGeometry.height - nextGeometry.top);
    const climbed = (way * percent) / 100;
    rise.above = Math.min(climbed, headroom);
    rise.below = Math.max(0, climbed - headroom);
  }

  const here = realmOf(current);
  return (
    <section className="cult-scheme" aria-label="Схема культивації" data-testid="cultivation-scheme">
      <Sky watch={rank} />
      <header className="cs-head">
        <div className="min-w-0">
          <h2 className="cs-kicker">Схема культивації</h2>
          <p className="cs-title" data-testid="scheme-rank-name">
            {ladder[current].name}
          </p>
          <p className="cs-sub">
            {here.name ? `${here.name} · ` : ''}щабель {current + 1} з {count}
            {peak > current && rank.peak_name ? ` · найвищий: ${rank.peak_name}` : ''}
          </p>
        </div>
        {next ? (
          <div className="cs-break" data-testid="scheme-breakthrough">
            {percent != null && (
              <p className="cs-break-value" data-testid="scheme-breakthrough-percent">
                {percent}%
              </p>
            )}
            <p className="cs-break-label">готовність до прориву в ранг «{next.name}»</p>
          </div>
        ) : (
          <p className="cs-break-label">Найвищий ранг драбини</p>
        )}
      </header>
      <ol className={`cs-tower${named ? '' : ' no-realms'}`} aria-label="Ранги від вершини до основи">
        {[...ladder].reverse().map((step) => {
          const index = step.index;
          const state = stateOf(index, { ...placed, next, peak_index: peak });
          const geometry = geometryOf(index, state);
          const compact = geometry === GEOMETRY.compact;
          const realm = realmOf(index);
          const tone = TONES[realm.tone];
          const realmTop = index === realm.to;
          const realmBottom = index === realm.from;
          const note = noteOf(
            state,
            state === 'next' ? next : step,
            state === 'current' ? since : reached[index],
            percent,
            peak
          );
          return (
            <li
              key={index}
              className={`cs-tier is-${state}${compact ? ' is-compact' : ''}`}
              data-testid="scheme-tier"
              data-index={index}
              data-state={state}
              aria-current={state === 'current' ? 'step' : undefined}
              title={compact ? `${step.name}${note ? ` — ${note}` : ''}` : undefined}
              style={{ '--tone': tone.main, '--glow': tone.glow }}
            >
              {named && (
                <div className={`cs-realm${realmTop ? ' is-top' : ''}${realmBottom ? ' is-bottom' : ''}`}>
                  {realmTop && <span>{realm.name}</span>}
                </div>
              )}
              <TierArt
                index={index}
                state={state}
                tone={tone}
                geometry={geometry}
                rise={rise}
                last={index === count - 1}
                percent={percent}
              />
              <div className="cs-text">
                {named && realmTop && <p className="cs-realm-caption">{realm.name}</p>}
                <p className="cs-name">
                  {step.name}
                  {state === 'current' && <span className="cs-here">ви тут</span>}
                </p>
                {note && (compact ? <span className="sr-only">{note}</span> : <p className="cs-note">{note}</p>)}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

export default CultivationScheme;
