// Small shared pieces: letter tiles, file badges, spinner, buttons, entrance
// animations (same curves as the design: fade + 8 px rise, ease-out cubic), toast.

import { useEffect, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from 'react';
import consumeImg from '../assets/hub/Team-2.png';
import modelImg from '../assets/hub/Team-3.png';
import daImg from '../assets/hub/Team-4.png';
import leaderImg from '../assets/hub/teamleader.png';
import type { FileKind } from '../logic/format.ts';
import { Icon } from './Icon.tsx';

export function Kt({ cls, ch }: { cls: string; ch: string }) {
  return <span className={`kt ${cls}`}>{ch}</span>;
}

const FI_LABEL: Record<FileKind, string> = { pdf: 'PDF', doc: 'DOC', xls: 'XLS', ppt: 'PPT', md: 'MD', web: 'WEB', py: 'PY', json: '{ }', yaml: 'YML', sql: 'SQL' };
export function Fi({ t, cls = '' }: { t: FileKind; cls?: string }) {
  return <span className={`fi ${t}${cls ? ` ${cls}` : ''}`}>{FI_LABEL[t]}</span>;
}

export function Spin({ c = '' }: { c?: string }) {
  return <span className={`spin s${c ? ` ${c}` : ''}`} />;
}

const EASE = 'cubic-bezier(.33,1,.68,1)';
// the design's inStyle(t, delay, dur, rise): fade in and rise, once, on mount
export function inStyle(delay = 0, dur = 0.35, rise = 8): CSSProperties {
  return { animation: `om-in ${dur}s ${EASE} ${delay}s both`, ['--rise' as string]: `${rise}px` };
}
export function fadeStyle(delay = 0, dur = 0.35): CSSProperties {
  return { animation: `om-fade ${dur}s ${EASE} ${delay}s both` };
}

function activate(fn?: () => void) {
  return (e: KeyboardEvent) => {
    if (fn && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      fn();
    }
  };
}

type ClickProps = { className?: string; style?: CSSProperties; k?: string; onClick?: () => void; title?: string; children?: ReactNode };

// a span that behaves like a button (keeps the design's markup and CSS)
export function Tap({ className, style, k, onClick, title, children }: ClickProps) {
  return (
    <span className={className} style={style} data-k={k} title={title} role="button" tabIndex={0} onClick={onClick} onKeyDown={activate(onClick)}>
      {children}
    </span>
  );
}

// a link-styled action (the design uses <a> for these)
export function A({ k, onClick, children, className }: ClickProps) {
  return (
    <a className={className} data-k={k} role="button" tabIndex={0} onClick={onClick} onKeyDown={activate(onClick)}>
      {children}
    </a>
  );
}

export function TBtn({ icon, children, ...rest }: ClickProps & { icon?: Parameters<typeof Icon>[0]['name'] }) {
  return (
    <Tap className="tbtn" {...rest}>
      {icon && <Icon name={icon} />}
      {children}
    </Tap>
  );
}

const AGENT_IMG: Record<string, string> = { 'kb-consumer': consumeImg, 'kb-modeling': modelImg, deepanalyze: daImg, jiuwen: leaderImg };
export function Ava({ agent, size }: { agent: string; size: number }) {
  const src = AGENT_IMG[agent] ?? leaderImg;
  return <img className="hav" src={src} alt="" style={{ width: size, height: size }} />;
}

// ---------- toast: one line, bottom centre, 2.6 s ----------
type ToastMsg = { id: number; text: string; bad?: boolean };
let toastSeq = 0;
const toastListeners = new Set<(t: ToastMsg) => void>();
export function toast(text: string, bad = false): void {
  toastSeq += 1;
  for (const l of toastListeners) l({ id: toastSeq, text, bad });
}

export function ToastHost() {
  const [msg, setMsg] = useState<ToastMsg | null>(null);
  useEffect(() => {
    const l = (t: ToastMsg) => setMsg(t);
    toastListeners.add(l);
    return () => {
      toastListeners.delete(l);
    };
  }, []);
  useEffect(() => {
    if (!msg) return undefined;
    const timer = window.setTimeout(() => setMsg(null), 2600);
    return () => window.clearTimeout(timer);
  }, [msg]);
  return (
    <div id="toast" aria-live="polite">
      {msg && (
        <div key={msg.id} className={`tst${msg.bad ? ' bad' : ''}`}>
          <Icon name={msg.bad ? 'x' : 'check'} />
          {msg.text}
        </div>
      )}
    </div>
  );
}
