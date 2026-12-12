import { rpc } from './rpc';
import type { KnowledgeBase } from './types';

export const ADJUSTED_NOTICE = '已保存；服务端调整了部分设置（如不合法的值恢复为默认），页面已显示保存后的值';

/**
 * Save, then read the knowledge base back: the server may replace what it does not accept
 * (e.g. an empty separator list becomes its defaults), and the page must show what was kept.
 */
export async function saveKb(kbId: string, params: Record<string, unknown>): Promise<KnowledgeBase | null> {
  const updated = await rpc.call<KnowledgeBase | null>('kbs.update', { kb_id: kbId, ...params });
  try {
    return await rpc.call<KnowledgeBase>('kbs.get', { kb_id: kbId });
  } catch {
    return updated;
  }
}

/** The settings page's left column: sections under their group headings. */
export function SettingsNav<K extends string>({
  items,
  value,
  onChange,
}: {
  items: { key: K; label: string; group: string }[];
  value: K;
  onChange: (key: K) => void;
}) {
  const groups = Array.from(new Set(items.map((n) => n.group)));
  return (
    <nav className="settings-nav">
      {groups.map((g) => (
        <div key={g}>
          <div className="settings-nav-group">{g}</div>
          {items
            .filter((n) => n.group === g)
            .map((n) => (
              <button key={n.key} className={`settings-nav-item ${value === n.key ? 'settings-nav-active' : ''}`} onClick={() => onChange(n.key)}>
                {n.label}
              </button>
            ))}
        </div>
      ))}
    </nav>
  );
}
