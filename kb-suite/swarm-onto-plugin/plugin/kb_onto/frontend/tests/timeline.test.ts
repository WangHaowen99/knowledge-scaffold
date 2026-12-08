import { describe, expect, it } from 'vitest';
import { appearAt, clockFor, LIVE_WINDOW_MS, local, pace, settleAt, stateTimes } from '../cards/timeline';

const T0 = Date.parse('2026-11-30T01:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();

describe('card clock', () => {
  it('maps the latest server time of a fresh card to the moment it is first seen', () => {
    const state = { t: iso(T0), items: [{ t0: iso(T0 + 500) }] };
    const seenAt = T0 + 500 + 1200; // 1.2 s later on the browser clock, whatever the skew
    const clock = clockFor(state, seenAt);
    expect(clock.live).toBe(true);
    expect(local(clock, iso(T0 + 500))).toBe(seenAt);
    expect(appearAt(clock, state)).toBe(seenAt - 500);
    expect(local(clock, iso(T0 + 2500))).toBe(seenAt + 2000);
  });

  it('shows a card from history at its end state', () => {
    const clock = clockFor({ t: iso(T0) }, T0 + LIVE_WINDOW_MS + 1);
    expect(clock.live).toBe(false);
    expect(appearAt(clock, { t: iso(T0) })).toBe(-Infinity);
    expect(local(clock, iso(T0))).toBe(-Infinity);
  });

  it('decides a card without times by the hint', () => {
    expect(clockFor({}, T0, false).live).toBe(false);
    expect(appearAt(clockFor({}, T0, true), {})).toBe(T0);
  });

  it('finds times at any depth', () => {
    expect(stateTimes({ a: [{ t: iso(T0) }, { b: { t1: iso(T0 + 1) } }], t0: 'not a time' })).toEqual([T0, T0 + 1]);
  });
});

describe('pacing', () => {
  it('keeps the design gap when everything arrives at once, and real times when they are slower', () => {
    expect(pace([T0, T0, T0], T0 + 400, 0.5)).toEqual([T0 + 400, T0 + 900, T0 + 1400]);
    expect(pace([T0, T0 + 3000], null, 0.5)).toEqual([T0, T0 + 3000]);
    expect(pace([null, T0], null, 0.5)).toEqual([null, T0]);
    expect(pace([-Infinity, -Infinity], -Infinity, 0.5)).toEqual([-Infinity, -Infinity]);
  });

  it('settles after the last moment', () => {
    expect(settleAt([T0, null, T0 + 100], 0.5)).toBe(T0 + 600);
    expect(settleAt([-Infinity])).toBe(0);
  });
});
