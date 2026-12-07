// 复制自 kb-suite/service/authz-console/frontend/src/theme.js（与 modeling/onto-modeling/frontend/src/theme.js 取值一致）。
// 同一份常量两路出口：antd ConfigProvider theme + CSS 变量（供非 antd 区域使用）。

export const ACCENTS = {
  blue: { primary: '#256fd0', hover: '#195cad', strong: '#103f78', muted: '#83b3ec', soft: '#e8f1fd' },
};

export const STATUS = { success: '#16845b', warning: '#b77909', error: '#c53d4b' };

export const LIGHT = {
  page: '#f3f5f8', card: '#ffffff', subtle: '#f7f8fa',
  text: '#111827', text2: '#4b5563', text3: '#6f7785',
  border: '#dde2e9', border2: '#ebedf1',
};

export const FONT_SANS =
  'system-ui, -apple-system, "PingFang SC", "Segoe UI", sans-serif';

export function antdTokens() {
  const a = ACCENTS.blue;
  const s = LIGHT;
  return {
    colorPrimary: a.primary,
    colorSuccess: STATUS.success,
    colorWarning: STATUS.warning,
    colorError: STATUS.error,
    colorBgLayout: s.page,
    colorBgContainer: s.card,
    colorText: s.text,
    colorTextSecondary: s.text2,
    colorTextTertiary: s.text3,
    colorBorder: s.border,
    colorBorderSecondary: s.border2,
    borderRadius: 8,
    fontFamily: FONT_SANS,
  };
}

export function applyCssVars() {
  const a = ACCENTS.blue;
  const s = LIGHT;
  const vars = {
    '--color-primary': a.primary,
    '--color-primary-hover': a.hover,
    '--color-primary-strong': a.strong,
    '--color-primary-soft': a.soft,
    '--surface-page': s.page,
    '--surface-card': s.card,
    '--surface-subtle': s.subtle,
    '--text-primary': s.text,
    '--text-secondary': s.text2,
    '--text-tertiary': s.text3,
    '--border-default': s.border,
    '--border-subtle': s.border2,
    '--status-success': STATUS.success,
    '--status-warning': STATUS.warning,
    '--status-error': STATUS.error,
  };
  for (const [key, value] of Object.entries(vars)) {
    document.documentElement.style.setProperty(key, value);
  }
}
