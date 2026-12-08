import { useLayoutEffect, useRef, useState } from 'react';

const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes('Files');
const contains = (root, target) => !!target?.nodeType && root.contains(target);
export const FILE_DRAG_IDLE_MS = 1200;

// All state belongs to this mounted workbench. Global events only cancel a drag.
export function bindFileDrop(root, { onActive, onFiles }) {
  const doc = root.ownerDocument;
  const win = doc.defaultView;
  let active = false;
  let idleTimer;
  const show = (value) => {
    if (active === value) return;
    active = value;
    onActive(value);
  };
  const reset = () => {
    win.clearTimeout(idleTimer);
    idleTimer = undefined;
    show(false);
  };
  const over = (event) => {
    if (!hasFiles(event) || event.target?.closest?.('[data-material-drop]')) {
      reset();
      return;
    }
    event.preventDefault();
    show(true);
    // External file drags can end outside the browser without a final leave/end.
    win.clearTimeout(idleTimer);
    idleTimer = win.setTimeout(reset, FILE_DRAG_IDLE_MS);
  };
  const leave = (event) => {
    if (!contains(root, event.relatedTarget)) reset();
  };
  const drop = (event) => {
    reset();
    if (!hasFiles(event) || event.target?.closest?.('[data-material-drop]')) return;
    event.preventDefault();
    if (event.dataTransfer.files?.length) onFiles(event.dataTransfer.files);
  };
  const outside = (event) => {
    if (!contains(root, event.target) || event.target?.closest?.('[data-material-drop]') || !hasFiles(event)) reset();
  };
  const hidden = () => { if (doc.visibilityState === 'hidden') reset(); };
  const escape = (event) => {
    if (!active || event.key !== 'Escape') return;
    reset();
    // Cancelling an attachment drag must not interrupt a modeling command.
    event.preventDefault();
    event.stopPropagation();
  };
  const listeners = [
    [root, 'dragover', over], [root, 'dragleave', leave], [root, 'drop', drop],
    [win, 'dragover', outside, true], [win, 'drop', reset, true],
    [win, 'dragend', reset, true], [win, 'blur', reset], [win, 'pagehide', reset],
    [win, 'keydown', escape, true], [doc, 'visibilitychange', hidden],
  ];
  listeners.forEach(([target, type, listener, capture]) => target.addEventListener(type, listener, capture));
  return () => {
    listeners.forEach(([target, type, listener, capture]) => target.removeEventListener(type, listener, capture));
    reset();
  };
}

export function useFileDrop(scope, onFiles) {
  const rootRef = useRef(null);
  const filesRef = useRef(onFiles);
  filesRef.current = onFiles;
  const [activeScope, setActiveScope] = useState(null);
  useLayoutEffect(() => bindFileDrop(rootRef.current, {
    onActive: (active) => setActiveScope(active ? scope : null),
    onFiles: (files) => filesRef.current(files),
  }), [scope]);
  return { rootRef, active: activeScope === scope };
}
