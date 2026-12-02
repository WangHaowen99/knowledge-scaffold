// Icons, file badges, letter tiles and the spinner, drawn as in the design prototype.
import type { CSSProperties } from 'react';

const PATHS = {
  folder: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  right: '<path d="m9 18 6-6-6-6"/>',
  down: '<path d="m6 9 6 6 6-6"/>',
  left: '<path d="m15 18-6-6 6-6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  sliders: '<path d="M21 4h-7M10 4H3M21 12h-9M8 12H3M21 20h-5M12 20H3M14 2v4M8 10v4M16 18v4"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  out: '<path d="M7 7h10v10"/><path d="M7 17 17 7"/>',
  book: '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  cross: '<circle cx="12" cy="12" r="9"/><path d="M22 12h-4M6 12H2M12 6V2M12 22v-4"/>',
  db: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/>',
  cube: '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="M3.3 7 12 12l8.7-5"/><path d="M12 22V12"/>',
  graph: '<circle cx="5" cy="6" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M7.2 7.2 10.6 16M16.8 7.2 13.4 16M7.5 6h9"/>',
  lineage: '<rect x="2" y="4" width="6" height="5" rx="1.2"/><rect x="2" y="15" width="6" height="5" rx="1.2"/><rect x="16" y="9.5" width="6" height="5" rx="1.2"/><path d="M8 6.5c4 0 4 5.5 8 5.5M8 17.5c4 0 4-5.5 8-5.5"/>',
  sparkle: '<path d="M12 3l1.8 4.9L19 9.7l-4.9 1.8L12 16.4l-1.8-4.9L5.3 9.7l4.9-1.8z"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size, style, className }: {
  name: IconName; size?: number; style?: CSSProperties; className?: string;
}) {
  const sized = size ? { width: size, height: size, ...style } : style;
  return (
    <svg
      className={className ? `kbo-i ${className}` : 'kbo-i'}
      viewBox="0 0 24 24"
      style={sized}
      aria-hidden="true"
      // static path data from the table above, never user input
      dangerouslySetInnerHTML={{ __html: PATHS[name] }}
    />
  );
}

export function Chevron() {
  return <Icon name="down" className="kbo-chev" />;
}

const FILE_LABEL: Record<string, string> = {
  pdf: 'PDF', doc: 'DOC', xls: 'XLS', ppt: 'PPT', md: 'MD', web: 'WEB', py: 'PY', json: '{ }', yaml: 'YML', sql: 'SQL',
};

export type FileKind = keyof typeof FILE_LABEL;

export function FileBadge({ kind, size = '' }: { kind: string; size?: '' | 'xl' }) {
  const known = kind in FILE_LABEL ? kind : 'md';
  return <span className={`kbo-fi kbo-fi-${known}${size ? ` kbo-fi-${size}` : ''}`}>{FILE_LABEL[known]}</span>;
}

/** A letter tile in one of four colours; the colour is stable for an ID. */
export function Tile({ id, name, className = '' }: { id: string; name: string; className?: string }) {
  return <span className={`kbo-kt kbo-kt-${tileColour(id)}${className ? ` ${className}` : ''}`}>{firstChar(name)}</span>;
}

export function tileColour(id: string): 'a' | 'b' | 'c' | 'd' {
  let hash = 0;
  for (const ch of id) hash = (hash * 31 + (ch.codePointAt(0) ?? 0)) % 1000003;
  return (['a', 'b', 'c', 'd'] as const)[hash % 4];
}

export function firstChar(name: string): string {
  return [...(name || '?').trim()][0] ?? '?';
}

export function Spin() {
  return <span className="kbo-spin" />;
}
