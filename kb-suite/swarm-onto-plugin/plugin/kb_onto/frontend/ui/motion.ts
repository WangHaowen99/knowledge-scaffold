// Entrance motion as in the design prototype: an element that appears at time t fades in and rises a few
// pixels; styles are computed per frame from a clock. Times are local epoch milliseconds; -Infinity means
// "long ago" (history: show the end state at once), null means "not yet".
import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';

export type Moment = number | null;

export const clamp01 = (x: number): number => Math.max(0, Math.min(1, x));
export const easeOut = (x: number): number => 1 - (1 - clamp01(x)) ** 3;

/** Seconds since t; -1 when t has not come. */
export function age(t: Moment, now: number): number {
  if (t == null) return -1;
  if (t === -Infinity) return Infinity;
  return (now - t) / 1000;
}

export function shown(t: Moment, now: number, after = 0): boolean {
  return t != null && age(t, now) >= after;
}

export function at(t: Moment, seconds: number): Moment {
  return t == null ? null : t + seconds * 1000;
}

/** Fade in and rise; the prototype's inStyle. */
export function enter(t: Moment, now: number, delay = 0, dur = 0.35, rise = 8): CSSProperties {
  const p = easeOut((age(t, now) - delay) / dur);
  if (p >= 1) return {};
  return { opacity: Number(p.toFixed(3)), transform: `translateY(${((1 - p) * rise).toFixed(1)}px)` };
}

/** Opacity only, for elements placed with their own transform. */
export function fade(t: Moment, now: number, delay = 0, dur = 0.35): CSSProperties {
  const p = easeOut((age(t, now) - delay) / dur);
  return p >= 1 ? {} : { opacity: Number(p.toFixed(3)) };
}

/** The current time, re-read about 30 times a second until `until` has passed. */
export function useNow(until: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!(until > Date.now())) {
      setNow(Date.now());
      return undefined;
    }
    const timer = window.setInterval(() => {
      const current = Date.now();
      setNow(current);
      if (current > until) window.clearInterval(timer);
    }, 33);
    return () => window.clearInterval(timer);
  }, [until]);
  return now;
}
