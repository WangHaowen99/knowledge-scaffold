// Server times on a card state → local display times for the entrance motion.
//
// A card first seen while it is fresh (its latest time is within LIVE_WINDOW_MS of the browser clock) plays
// its entrance: the latest server time at first sight maps to that moment, later times keep their distance,
// so the motion does not depend on the two clocks agreeing. A card first seen later (page reload, history)
// shows its end state at once. Elements are also paced: one after the other at least `gap` seconds apart,
// as in the design, even when the data arrived all at once.
import type { Moment } from '../ui/motion';

export const LIVE_WINDOW_MS = 10_000;

export interface CardClock {
  live: boolean;
  /** local = server + offset */
  offset: number;
  /** local time the card was first seen */
  seenAt: number;
}

export function parseTime(value: unknown): number | null {
  if (typeof value !== 'string' || !value) return null;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? null : parsed;
}

/** Every `t`, `t0`, `t1` in a state, at any depth. */
export function stateTimes(state: unknown, found: number[] = []): number[] {
  if (Array.isArray(state)) {
    for (const item of state) stateTimes(item, found);
  } else if (state && typeof state === 'object') {
    for (const [key, value] of Object.entries(state as Record<string, unknown>)) {
      const time = key === 't' || key === 't0' || key === 't1' ? parseTime(value) : null;
      if (time != null) found.push(time);
      else if (value && typeof value === 'object') stateTimes(value, found);
    }
  }
  return found;
}

/** The clock of a card first seen at `seenAt`; `liveHint` decides for a state without times. */
export function clockFor(state: unknown, seenAt: number, liveHint = true): CardClock {
  const times = stateTimes(state);
  if (times.length === 0) return { live: liveHint, offset: 0, seenAt };
  const latest = Math.max(...times);
  const live = seenAt - latest < LIVE_WINDOW_MS;
  return { live, offset: live ? seenAt - latest : 0, seenAt };
}

/** A server time on the local clock; -Infinity for a card from history, `fallback` when there is no time. */
export function local(clock: CardClock, value: unknown, fallback: Moment = null): Moment {
  if (!clock.live) return -Infinity;
  const parsed = parseTime(value);
  return parsed == null ? fallback : parsed + clock.offset;
}

/** When the card itself appears. */
export function appearAt(clock: CardClock, state: { t?: unknown } | undefined): number {
  if (!clock.live) return -Infinity;
  const own = local(clock, state?.t, null);
  return own ?? clock.seenAt;
}

/** Display times: each at its own time, but not before `start` nor sooner than `gap` s after the previous. */
export function pace(times: Moment[], start: Moment, gap: number): Moment[] {
  const out: Moment[] = [];
  let previous: Moment = null;
  for (const time of times) {
    if (time == null) {
      out.push(null);
      continue;
    }
    const floor: Moment = previous == null ? start : previous + gap * 1000;
    const shownAt: number = floor == null ? time : Math.max(time, floor);
    out.push(shownAt);
    previous = shownAt;
  }
  return out;
}

/** The time after which nothing on the card moves; drives the frame clock. */
export function settleAt(moments: Moment[], tail = 0.8): number {
  let last = -Infinity;
  for (const moment of moments) if (moment != null && moment > last) last = moment;
  return last === -Infinity ? 0 : last + tail * 1000;
}
