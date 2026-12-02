// The page is an iframe on the Swarm page (same origin, no sandbox). It keeps the
// design's own palette (the host's CSS variables are not copied, so they cannot
// override it) and mirrors only the host's theme attributes, following changes.

const MIRRORED_ATTRS = ['data-theme', 'data-color-mode'];

function parentRoot(): HTMLElement | null {
  try {
    if (window.parent === window) return null;
    return window.parent.document.documentElement;
  } catch {
    return null;
  }
}

function copy(source: HTMLElement): void {
  const target = document.documentElement;
  for (const attr of MIRRORED_ATTRS) {
    const value = source.getAttribute(attr);
    if (value === null) target.removeAttribute(attr);
    else target.setAttribute(attr, value);
  }
}

export function syncThemeWithHost(): void {
  const root = parentRoot();
  if (!root) return;
  copy(root);
  new MutationObserver(() => copy(root)).observe(root, { attributes: true, attributeFilter: MIRRORED_ATTRS });
}
