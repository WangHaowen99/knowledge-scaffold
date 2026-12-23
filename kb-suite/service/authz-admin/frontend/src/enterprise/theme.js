import { theme as antdTheme } from 'antd';
import { useEffect, useState } from 'react';

export const THEME_KEY = 'theme';
export const FONT_FAMILY =
  '"HarmonyOS Sans SC", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif';

function readStoredTheme(storage) {
  try {
    const value = storage?.getItem?.(THEME_KEY);
    return value === 'dark' || value === 'light' ? value : null;
  } catch {
    return null;
  }
}

export function getParentDocumentElement(win = globalThis.window) {
  try {
    if (win && win.parent && win.parent !== win) {
      return win.parent.document?.documentElement ?? null;
    }
  } catch {
    // Cross-origin parent window: fall back to own storage.
  }
  return null;
}

export function resolveEnterpriseTheme(win = globalThis.window) {
  const parentRoot = getParentDocumentElement(win);
  if (parentRoot) {
    const attr = parentRoot.getAttribute?.('data-theme');
    if (attr === 'light') return 'light';
    if (attr === 'dark') return 'dark';
    // Manager removes `data-theme` in dark mode and writes `localStorage.theme = 'dark'`.
    // Before Manager's inline init script finishes, `data-theme` can also be temporarily absent
    // while localStorage is empty (default light). Check stored theme to disambiguate.
    const stored = readStoredTheme(win?.parent?.localStorage) ?? readStoredTheme(win?.localStorage);
    return stored === 'dark' ? 'dark' : 'light';
  }
  return readStoredTheme(win?.localStorage) === 'dark' ? 'dark' : 'light';
}

export function applyEnterpriseTheme(mode, doc = globalThis.document) {
  const normalized = mode === 'dark' ? 'dark' : 'light';
  const root = doc?.documentElement;
  if (!root) return normalized;
  root.setAttribute('data-theme', normalized);
  if (root.style) root.style.colorScheme = normalized;
  return normalized;
}

export function subscribeEnterpriseTheme(listener, win = globalThis.window, doc = globalThis.document) {
  let current = applyEnterpriseTheme(resolveEnterpriseTheme(win), doc);

  const sync = () => {
    const next = resolveEnterpriseTheme(win);
    if (next !== current) {
      current = applyEnterpriseTheme(next, doc);
      listener(current);
    }
  };

  const parentRoot = getParentDocumentElement(win);
  let observer = null;
  const Observer = win?.MutationObserver ?? globalThis.MutationObserver;
  if (parentRoot && typeof Observer === 'function') {
    observer = new Observer(sync);
    observer.observe(parentRoot, { attributes: true, attributeFilter: ['data-theme'] });
  }

  const onStorage = (event) => {
    if (!event || event.key === THEME_KEY || event.key === null) sync();
  };
  win?.addEventListener?.('storage', onStorage);

  return () => {
    observer?.disconnect?.();
    win?.removeEventListener?.('storage', onStorage);
  };
}

export function initEnterpriseTheme(win = globalThis.window, doc = globalThis.document) {
  return applyEnterpriseTheme(resolveEnterpriseTheme(win), doc);
}

export function enterpriseAntdTheme(mode) {
  const dark = mode === 'dark';
  return {
    algorithm: dark ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
    token: dark ? {
      colorPrimary: '#3b82f6',
      colorInfo: '#60a5fa',
      colorLink: '#60a5fa',
      colorLinkHover: '#93c5fd',
      colorLinkActive: '#3b82f6',
      colorSuccess: '#4ade80',
      colorWarning: '#fbbf24',
      colorError: '#f87171',
      colorText: '#e4e4e7',
      colorTextHeading: '#fafafa',
      colorTextSecondary: '#94a3b8',
      colorTextTertiary: '#64748b',
      colorBgBase: '#0f1320',
      colorBgLayout: '#0f1320',
      colorBgContainer: '#171f30',
      colorBgElevated: '#1a2336',
      colorBorder: '#243049',
      colorBorderSecondary: '#1e2940',
      colorFillAlter: '#141c2d',
      colorFillSecondary: '#1d283e',
      colorBgMask: 'rgba(5, 8, 18, 0.68)',
      borderRadius: 10,
      borderRadiusLG: 14,
      controlHeight: 38,
      controlHeightLG: 42,
      fontFamily: FONT_FAMILY,
    } : {
      colorPrimary: '#0a59f7',
      colorInfo: '#2563eb',
      colorLink: '#2563eb',
      colorLinkHover: '#1d4ed8',
      colorLinkActive: '#1e40af',
      colorSuccess: '#16a34a',
      colorWarning: '#d97706',
      colorError: '#dc2626',
      colorText: '#27272a',
      colorTextHeading: '#18181b',
      colorTextSecondary: '#64748b',
      colorTextTertiary: '#94a3b8',
      colorBgBase: '#ffffff',
      colorBgLayout: '#f6f7fb',
      colorBgContainer: '#ffffff',
      colorBgElevated: '#ffffff',
      colorBorder: '#e2e6ef',
      colorBorderSecondary: '#eef1f7',
      colorFillAlter: '#f8f9fc',
      colorFillSecondary: '#f1f4fa',
      colorBgMask: 'rgba(15, 23, 42, 0.36)',
      borderRadius: 10,
      borderRadiusLG: 14,
      controlHeight: 38,
      controlHeightLG: 42,
      fontFamily: FONT_FAMILY,
    },
    components: {
      Table: {
        headerBorderRadius: 0,
        headerBg: 'transparent',
        borderColor: dark ? '#243049' : '#ebeef5',
        rowHoverBg: dark ? 'rgba(59, 130, 246, 0.08)' : '#f8faff',
        colorBgContainer: dark ? '#171f30' : '#ffffff',
      },
      Button: {
        borderRadius: 10,
        controlHeight: 36,
        controlHeightLG: 40,
        primaryShadow: dark
          ? '0 4px 16px rgba(10, 89, 247, 0.36)'
          : '0 4px 14px rgba(10, 89, 247, 0.24)',
        defaultBg: dark ? '#1a2336' : '#ffffff',
        defaultBorderColor: dark ? '#2b3a57' : '#dce2ee',
        defaultColor: dark ? '#e4e4e7' : '#27272a',
      },
      Select: {
        borderRadius: 10,
        optionSelectedBg: dark ? 'rgba(96, 165, 250, 0.16)' : 'rgba(10, 89, 247, 0.08)',
        optionActiveBg: dark ? 'rgba(148, 163, 184, 0.10)' : '#f4f7fc',
        selectorBg: dark ? '#141c2d' : '#ffffff',
      },
      Input: {
        borderRadius: 10,
        activeBg: dark ? '#141c2d' : '#ffffff',
        hoverBg: dark ? '#141c2d' : '#ffffff',
        colorBgContainer: dark ? '#141c2d' : '#ffffff',
      },
      Segmented: {
        borderRadius: 10,
        trackBg: dark ? '#121928' : '#eef1f8',
        itemSelectedBg: dark ? '#1f2b42' : '#ffffff',
        itemSelectedColor: dark ? '#fafafa' : '#18181b',
        itemColor: dark ? '#94a3b8' : '#52525b',
        itemHoverColor: dark ? '#e4e4e7' : '#18181b',
      },
      Modal: {
        borderRadiusLG: 16,
        contentBg: dark ? '#171f30' : '#ffffff',
        headerBg: dark ? '#171f30' : '#ffffff',
        footerBg: dark ? '#141b2b' : '#fafbfe',
        titleColor: dark ? '#fafafa' : '#18181b',
      },
      Alert: {
        borderRadiusLG: 12,
      },
      Pagination: {
        borderRadius: 8,
      },
    },
  };
}

export function useEnterpriseTheme() {
  const [mode, setMode] = useState(() => initEnterpriseTheme());
  useEffect(() => subscribeEnterpriseTheme(setMode), []);
  return mode;
}
