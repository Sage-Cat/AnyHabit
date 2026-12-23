import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { fetchHabitApi } from '../../services/cultivationApi';
import { CARD_CLASS } from './helpers';

const ARROW = 9;
// Several events on one arc stand one under another, this far apart.
const LINE = 13;
// The width of one character of an arc's label, rounded up, to keep labels between the nodes.
const CHAR_WIDTH = 5.6;
// On a wide card a map grows up to this many times its drawn width, centred; larger, its circles get too big.
const MAX_SCALE = 1.5;
// The two maps stand side by side, at one scale, while both fit at this scale; smaller, they stand one under
// another, and a map scrolls sideways where even this is too wide.
const MIN_SCALE = 0.75;

// The stages left to right, a failed formation below them; a bend bulges an arc to the left of its direction.
const STAGE_LAYOUT = {
  width: 780,
  r: 44,
  init: { x: 24, y: 140 },
  first: 'planned',
  nodes: {
    planned: { x: 120, y: 140 },
    formation: { x: 310, y: 140 },
    stabilization: { x: 500, y: 140 },
    integrated: { x: 690, y: 140 },
    failed: { x: 215, y: 296 }
  },
  bends: {
    'formation>stabilization': -22,
    'stabilization>formation': -22,
    'stabilization>integrated': -22,
    'integrated>stabilization': -22,
    'integrated>formation': 150,
    'formation>integrated': 160,
    'formation>failed': -28,
    'failed>formation': -28,
    'failed>stabilization': 80
  },
  loopAngle: -2.25
};

/** The line an event takes on its arc, with its progress when it can happen now. */
const eventText = (event) => `${event.label}${event.open && event.progress ? ` ${event.progress}` : ''}`;

/** The levels in a row, spaced so the longest label fits between two circles. */
function levelLayout(graph) {
  const count = graph.states.length;
  const longest = Math.max(
    0,
    ...graph.transitions.flatMap((transition) => transition.events.map((event) => eventText(event).length))
  );
  const gap = Math.max(150, 64 + Math.ceil(longest * CHAR_WIDTH) + 20);
  const nodes = {};
  const bends = {};
  for (let number = 1; number <= count; number += 1) {
    nodes[number] = { x: 100 + (number - 1) * gap, y: 64 };
    bends[`${number}>${number + 1}`] = -18;
    bends[`${number + 1}>${number}`] = -18;
  }
  return { width: 100 + (count - 1) * gap + 110, r: 32, init: { x: 24, y: 64 }, first: 1, nodes, bends };
}

const unit = (dx, dy) => {
  const length = Math.hypot(dx, dy) || 1;
  return [dx / length, dy / length];
};

function arrowHead(tip, tx, ty) {
  const bx = tip.x - tx * ARROW;
  const by = tip.y - ty * ARROW;
  const nx = -ty * ARROW * 0.45;
  const ny = tx * ARROW * 0.45;
  return `M${tip.x} ${tip.y}L${bx + nx} ${by + ny}L${bx - nx} ${by - ny}Z`;
}

/** The lowest and highest y a Bézier curve through these points reaches. */
function curveSpan(points) {
  const at = (t) => {
    const u = 1 - t;
    if (points.length === 3) return u * u * points[0].y + 2 * t * u * points[1].y + t * t * points[2].y;
    return (
      u * u * u * points[0].y + 3 * t * u * u * points[1].y + 3 * t * t * u * points[2].y + t * t * t * points[3].y
    );
  };
  const ys = Array.from({ length: 11 }, (_, index) => at(index / 10));
  return [Math.min(...ys), Math.max(...ys)];
}

/** The height a label's lines take above the first baseline and below the last. */
const labelSpan = (label, lines) => [label.y - 11, label.y + (lines - 1) * LINE + 4];

const joinSpans = (...spans) => [Math.min(...spans.map((s) => s[0])), Math.max(...spans.map((s) => s[1]))];

/** Where a label of `lines` lines sits beside a point, on the side `[sx, sy]` points to: `y` is its first baseline. */
function placeLabel(point, [sx, sy], lines, gap = 8) {
  const x = point.x + sx * gap;
  const y = point.y + sy * gap;
  const extra = (lines - 1) * LINE;
  if (Math.abs(sy) >= Math.abs(sx)) return { x, y: sy < 0 ? y - 3 - extra : y + 10, anchor: 'middle' };
  return { x, y: y + 4 - extra / 2, anchor: sx > 0 ? 'start' : 'end' };
}

/** A quadratic arc from node `a` to node `b`, its arrowhead and its label of `lines` lines. */
function arcShape(a, b, bend, r, lines) {
  const [ux, uy] = unit(b.x - a.x, b.y - a.y);
  const [px, py] = [-uy, ux];
  const control = { x: (a.x + b.x) / 2 + px * bend, y: (a.y + b.y) / 2 + py * bend };
  const [sx, sy] = unit(control.x - a.x, control.y - a.y);
  const [ex, ey] = unit(control.x - b.x, control.y - b.y);
  const start = { x: a.x + sx * r, y: a.y + sy * r };
  const tip = { x: b.x + ex * r, y: b.y + ey * r };
  const [tx, ty] = unit(tip.x - control.x, tip.y - control.y);
  const end = { x: tip.x - tx * ARROW, y: tip.y - ty * ARROW };
  const middle = {
    x: 0.25 * start.x + 0.5 * control.x + 0.25 * tip.x,
    y: 0.25 * start.y + 0.5 * control.y + 0.25 * tip.y
  };
  const side = bend === 0 ? [0, -1] : [px * Math.sign(bend), py * Math.sign(bend)];
  const label = placeLabel(middle, side, lines);
  return {
    path: `M${start.x} ${start.y}Q${control.x} ${control.y} ${end.x} ${end.y}`,
    head: arrowHead(tip, tx, ty),
    label,
    span: joinSpans(curveSpan([start, control, tip]), labelSpan(label, lines))
  };
}

/** A move that leaves a state and comes back to it: a loop on the side `angle` points to. */
function loopShape(a, r, angle, lines) {
  const at = (direction, distance) => ({
    x: a.x + Math.cos(direction) * distance,
    y: a.y + Math.sin(direction) * distance
  });
  const start = at(angle - 0.42, r);
  const tip = at(angle + 0.42, r);
  const c1 = at(angle - 0.62, r * 2.5);
  const c2 = at(angle + 0.62, r * 2.5);
  const [tx, ty] = unit(tip.x - c2.x, tip.y - c2.y);
  const end = { x: tip.x - tx * ARROW, y: tip.y - ty * ARROW };
  const top = {
    x: 0.125 * start.x + 0.375 * c1.x + 0.375 * c2.x + 0.125 * tip.x,
    y: 0.125 * start.y + 0.375 * c1.y + 0.375 * c2.y + 0.125 * tip.y
  };
  // Beside the loop, on the side away from the node, so the text never crosses the line.
  const outward = Math.cos(angle) < 0 ? -1 : 1;
  const edge = outward < 0 ? Math.min(start.x, c1.x, c2.x, tip.x) : Math.max(start.x, c1.x, c2.x, tip.x);
  const label = {
    x: (top.x + edge) / 2 + outward * 6,
    y: top.y + 4 - ((lines - 1) * LINE) / 2,
    anchor: outward < 0 ? 'end' : 'start'
  };
  return {
    path: `M${start.x} ${start.y}C${c1.x} ${c1.y} ${c2.x} ${c2.y} ${end.x} ${end.y}`,
    head: arrowHead(tip, tx, ty),
    label,
    span: joinSpans(curveSpan([start, c1, c2, tip]), labelSpan(label, lines))
  };
}

// Only a move the criteria make by themselves back down is a risk; a decision of yours that is open is a possibility.
const eventTone = (event) => {
  if (!event.open) return 'idle';
  return event.tone === 'forward' || !event.auto ? 'go' : 'back';
};

function arcTone(events) {
  const tones = events.map(eventTone);
  if (tones.includes('go')) return 'go';
  if (tones.includes('back')) return 'back';
  return 'idle';
}

// A value keeps its sign, icon and unit on one line of a tooltip: «✅ ≥ 85%», «❌ → ✅ ≤ 2 дн.».
const keepTogether = (text) => text.replace(/([\d%≥≤<>→✅❌—]) (?=[\d%≥≤<>→✅❌—]|дн\.)/gu, '$1\u00a0');

const describe = (events) =>
  events.map((event) => `${event.label}: ${event.condition}${event.now ? `; зараз: ${event.now}` : ''}`).join('. ');

const MARGIN = 8;

/**
 * A tooltip beside the element `find(anchorKey)` returns: below it when it fits
 * in the window, above it otherwise, and never past the window's edges. It is
 * drawn on the page itself, so a map that scrolls sideways never cuts it off.
 */
function Tip({ anchorKey, find, children }) {
  const box = useRef(null);
  const place = useCallback(() => {
    const tip = box.current;
    const anchor = find(anchorKey);
    if (!tip || !anchor) return;
    const at = anchor.getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = tip;
    const fitsBelow = at.bottom + MARGIN + height <= window.innerHeight - MARGIN;
    const fitsAbove = at.top - MARGIN - height >= MARGIN;
    const below = fitsBelow || (!fitsAbove && window.innerHeight - at.bottom >= at.top);
    const left = Math.min(
      Math.max(at.left + at.width / 2 - width / 2, MARGIN),
      Math.max(MARGIN, window.innerWidth - MARGIN - width)
    );
    tip.style.left = `${left}px`;
    tip.style.top = `${below ? at.bottom + MARGIN : at.top - MARGIN - height}px`;
    tip.style.visibility = 'visible';
  }, [anchorKey, find]);

  // After every render, since the text may change its size, and whenever the page or the map scrolls.
  useLayoutEffect(place);
  useEffect(() => {
    window.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    return () => {
      window.removeEventListener('scroll', place, true);
      window.removeEventListener('resize', place);
    };
  }, [place]);

  return createPortal(
    <div
      ref={box}
      role="tooltip"
      data-testid="state-tip"
      className="pointer-events-none fixed z-50 w-max max-w-[18rem] rounded-xl border border-gray-200 bg-white px-3 py-2 text-xs text-stone-700 shadow-lg"
      style={{ left: 0, top: 0, visibility: 'hidden' }}
    >
      {children}
    </div>,
    document.body
  );
}

/**
 * One state diagram: states as circles with the current one lit, moves as arrows
 * named by their events. Hover, focus or tap on an arrow shows its condition.
 */
function StateDiagram({ graph, layout, testId, title, nodeTip, nodeClass }) {
  const [active, setActive] = useState(null);
  const scroller = useRef(null);
  const picture = useRef(null);
  const findAnchor = useCallback((key) => picture.current?.querySelector(`[data-anchor="${key}"]`), []);
  const { width, r, nodes } = layout;
  const currentX = nodes[graph.current]?.x;

  // On a narrow screen the map scrolls sideways: start with the current state in view.
  useLayoutEffect(() => {
    const box = scroller.current;
    if (!box || currentX === undefined || box.scrollWidth <= box.clientWidth) return;
    box.scrollLeft = (currentX / width) * box.scrollWidth - box.clientWidth / 2;
  }, [currentX, width]);

  const arcs = graph.transitions.map((transition) => {
    const key = `${transition.from}>${transition.to}`;
    const a = nodes[transition.from];
    const b = nodes[transition.to];
    if (!a || !b) return null;
    const lines = transition.events.length;
    const shape =
      transition.from === transition.to
        ? loopShape(a, r, layout.loopAngle ?? -Math.PI / 2, lines)
        : arcShape(a, b, layout.bends[key] ?? 0, r, lines);
    return { key, transition, shape };
  });

  // The picture is cropped to what it draws: no room is kept for arcs a habit does not have.
  const [top, bottom] = joinSpans(
    [layout.init.y - 6, layout.init.y + 6],
    ...graph.states.filter((state) => nodes[state.id]).map((state) => [nodes[state.id].y - r, nodes[state.id].y + r]),
    ...arcs.filter(Boolean).map((item) => item.shape.span)
  );
  const viewTop = Math.floor(top - 8);
  const height = Math.ceil(bottom + 8) - viewTop;

  const shown = active && arcs.find((item) => item?.key === active);
  const shownNode = active?.startsWith('node:') ? active.slice(5) : null;
  const hide = (key) => setActive((value) => (value === key ? null : value));
  const handlers = (key) => ({
    tabIndex: 0,
    onMouseEnter: () => setActive(key),
    onMouseLeave: () => hide(key),
    onFocus: () => setActive(key),
    onBlur: () => hide(key),
    onClick: (event) => {
      event.stopPropagation();
      setActive(key);
    },
    onKeyDown: (event) => {
      if (event.key === 'Escape') setActive(null);
    }
  });
  const initTarget = nodes[layout.first];

  return (
    <figure
      style={{
        flex: `${width} 1 ${Math.round(width * MIN_SCALE)}px`,
        maxWidth: Math.round(width * MAX_SCALE),
        minWidth: `min(100%, ${Math.round(width * MIN_SCALE)}px)`
      }}
    >
      <figcaption className="mb-1 text-xs font-semibold uppercase tracking-wider text-gray-500">{title}</figcaption>
      <div ref={scroller} className="overflow-x-auto">
        <div style={{ minWidth: Math.round(width * MIN_SCALE) }}>
          <svg
            ref={picture}
            viewBox={`0 ${viewTop} ${width} ${height}`}
            className="block h-auto w-full select-none"
            role="group"
            aria-label={title}
            data-testid={testId}
            onClick={() => setActive(null)}
          >
            {initTarget && (
              <g aria-hidden="true">
                <circle cx={layout.init.x} cy={layout.init.y} r={6} className="sm-init" />
                <path
                  d={`M${layout.init.x + 6} ${layout.init.y}L${initTarget.x - r - ARROW} ${initTarget.y}`}
                  className="sm-line"
                />
                <path d={arrowHead({ x: initTarget.x - r, y: initTarget.y }, 1, 0)} className="sm-head" />
              </g>
            )}
            {arcs.map((item) => {
              if (!item) return null;
              const { key, transition, shape } = item;
              const tone = arcTone(transition.events);
              const manual = transition.events.every((event) => !event.auto);
              return (
                <g
                  key={key}
                  role="button"
                  aria-label={describe(transition.events)}
                  className={`sm-arc is-${tone}${manual ? ' is-manual' : ''}${active === key ? ' is-active' : ''}`}
                  data-testid="state-arc"
                  data-from={transition.from}
                  data-to={transition.to}
                  data-open={tone === 'idle' ? 'false' : 'true'}
                  {...handlers(key)}
                >
                  <path d={shape.path} className="sm-hit" />
                  <path d={shape.path} className="sm-line" />
                  <path d={shape.head} className="sm-head" />
                  <text
                    x={shape.label.x}
                    y={shape.label.y}
                    textAnchor={shape.label.anchor}
                    className="sm-label"
                    data-anchor={key}
                  >
                    {transition.events.map((event, index) => (
                      <tspan
                        key={event.label}
                        x={shape.label.x}
                        dy={index > 0 ? LINE : undefined}
                        className={`is-${eventTone(event)}`}
                      >
                        {eventText(event)}
                      </tspan>
                    ))}
                  </text>
                </g>
              );
            })}
            {graph.states.map((state) => {
              const at = nodes[state.id];
              if (!at) return null;
              const isCurrent = String(state.id) === String(graph.current);
              const detail = isCurrent ? graph.detail : null;
              const key = `node:${state.id}`;
              const tip = nodeTip?.(state);
              return (
                <g
                  key={state.id}
                  data-testid="state-node"
                  data-state={state.id}
                  data-current={isCurrent ? 'true' : 'false'}
                  {...(tip
                    ? { ...handlers(key), role: 'button', 'aria-label': `${state.label}. ${tip.join('. ')}` }
                    : {})}
                >
                  <circle
                    cx={at.x}
                    cy={at.y}
                    r={r}
                    className={`sm-node${isCurrent ? ' is-current' : ''} ${nodeClass?.(state, isCurrent) || ''}`}
                    data-anchor={key}
                  />
                  <text x={at.x} y={detail ? at.y - 1 : at.y + 4} textAnchor="middle" className="sm-node-label">
                    {state.label}
                  </text>
                  {detail && (
                    <text x={at.x} y={at.y + 14} textAnchor="middle" className="sm-node-detail">
                      {detail}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
          {shown && (
            <Tip anchorKey={shown.key} find={findAnchor}>
              {shown.transition.events.map((event, index) => (
                <div key={event.label} className={`space-y-0.5${index > 0 ? ' mt-2' : ''}`}>
                  <p className="font-semibold text-stone-900">
                    {event.label}
                    {event.auto ? <span className="font-normal text-gray-500"> · авто</span> : null}
                  </p>
                  <p>{keepTogether(event.condition)}</p>
                  {event.now && <p className="text-gray-500">зараз: {keepTogether(event.now)}</p>}
                </div>
              ))}
            </Tip>
          )}
          {shownNode && nodes[shownNode] && (
            <Tip anchorKey={active} find={findAnchor}>
              {(nodeTip?.(graph.states.find((state) => String(state.id) === shownNode)) || []).map((line) => (
                <p key={line}>{line}</p>
              ))}
            </Tip>
          )}
        </div>
      </div>
      {graph.note && <p className="mt-1 text-xs text-stone-400">{graph.note}</p>}
    </figure>
  );
}

/**
 * The two state diagrams of a cultivated habit: its stages towards integration
 * and its levels. The engine sends the graphs; this only draws them.
 */
export default function HabitStateMaps({ habit }) {
  const [full, setFull] = useState(null);
  const [failed, setFailed] = useState(false);

  // The habit object is new after every change, so the maps follow the stage shown above.
  useEffect(() => {
    let cancelled = false;
    fetchHabitApi(habit.id, 0)
      .then((data) => {
        if (cancelled) return;
        setFull(data);
        setFailed(false);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [habit]);

  const machine = full?.id === habit.id ? full.machine : null;
  const rungs = full?.ladder?.levels || [];
  const rungTip = (state) => {
    const rung = rungs.find((entry) => entry.number === state.id);
    if (!rung) return null;
    return [
      rung.name,
      `ціль: ${rung.requirement}`,
      rung.tolerance && `допуск: ${rung.tolerance}`,
      rung.minimum && `мінімум: ${rung.minimum}`
    ].filter(Boolean);
  };

  return (
    <section
      className={`${CARD_CLASS} state-map mx-4 mb-6 md:mx-10`}
      aria-label="Карти станів"
      data-testid="habit-state-maps"
      style={{ minHeight: machine ? undefined : 120 }}
    >
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
        <h2 className="text-sm font-semibold text-stone-800">Карти станів</h2>
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500">
          <span className="inline-flex items-center gap-1.5">
            <span className="sm-key is-go" aria-hidden="true" /> можливо зараз
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="sm-key is-back" aria-hidden="true" /> ризик зараз
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="sm-key is-manual" aria-hidden="true" /> ваше рішення
          </span>
        </p>
      </div>
      {!machine && failed && (
        <p className="text-sm text-gray-500" role="alert">
          Не вдалося завантажити карти станів.
        </p>
      )}
      {machine && (
        <div className="flex flex-wrap justify-center gap-x-10 gap-y-6">
          <StateDiagram
            graph={machine.stages}
            layout={STAGE_LAYOUT}
            testId="state-map-stages"
            title="Етапи звички"
            nodeClass={(state, isCurrent) =>
              [
                isCurrent && state.id === 'failed' ? 'is-failed' : '',
                isCurrent && machine.stages.paused ? 'is-paused' : ''
              ].join(' ')
            }
          />
          <StateDiagram
            graph={machine.levels}
            layout={levelLayout(machine.levels)}
            testId="state-map-levels"
            title="Розвиток"
            nodeTip={rungTip}
          />
        </div>
      )}
    </section>
  );
}
