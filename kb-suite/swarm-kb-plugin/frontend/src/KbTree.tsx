// The left column: knowledge bases as roots; the selected one opens into its folder tree.
import { ChevronDown, ChevronRight, Folder, FolderOpen, MoreHorizontal, Plus, SlidersHorizontal } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { offers } from './backend';
import { buildTree, type FolderNode } from './folders';
import { rpc } from './rpc';
import { errorText, useToast } from './toast';
import type { FolderItem, KnowledgeBase } from './types';
import { Spinner } from './ui';

/** The folder list of a knowledge base, reloaded when its documents change; empty when the backend has no folders. */
const AVATAR_TONES = 5;

/** One of five avatar colours, the same for a knowledge base every time. */
export function avatarTone(id: string): number {
  let sum = 0;
  for (const ch of id) sum = (sum * 31 + ch.charCodeAt(0)) % 9973;
  return sum % AVATAR_TONES;
}

export function useFolders(kb: KnowledgeBase | null) {
  const notify = useToast();
  const [items, setItems] = useState<FolderItem[]>([]);
  const withFolders = offers(kb, 'folders');
  const kbId = kb?.id;
  const load = useCallback(async () => {
    if (!kbId || !withFolders) {
      setItems([]);
      return;
    }
    try {
      setItems((await rpc.call<{ items: FolderItem[] }>('folders.list', { kb_id: kbId })).items);
    } catch (err) {
      notify(errorText(err), true);
    }
  }, [kbId, withFolders, notify]);
  const s = kb?.stats;
  useEffect(() => {
    void load();
  }, [load, s?.documents, s?.completed, s?.processing, s?.failed]);
  return { items, tree: buildTree(items), reload: load, available: withFolders };
}

function FolderRow({
  node,
  depth,
  selected,
  open,
  onToggle,
  onSelect,
  menu,
  hits,
}: {
  node: FolderNode;
  depth: number;
  selected: string | null;
  open: Set<string>;
  onToggle: (path: string) => void;
  onSelect: (path: string) => void;
  menu: (node: FolderNode) => { label: string; danger?: boolean; onSelect: () => void }[];
  /** while searching: hits per folder; folders without any are dimmed */
  hits: Map<string, number> | null;
}) {
  const expanded = open.has(node.path);
  const actions = menu(node);
  const found = hits?.get(node.path) ?? 0;
  return (
    <>
      <div
        className={`tree-row ${selected === node.path && !hits ? 'tree-row-active' : ''} ${hits && !found ? 'tree-row-dim' : ''}`}
        style={{ paddingLeft: 10 + depth * 16 }}
        onClick={() => onSelect(node.path)}
        role="treeitem"
        aria-expanded={node.children.length ? expanded : undefined}
        aria-selected={selected === node.path}
      >
        <button
          className="tree-caret"
          aria-label={expanded ? '收起' : '展开'}
          style={{ visibility: node.children.length ? 'visible' : 'hidden' }}
          onClick={(e) => {
            e.stopPropagation();
            onToggle(node.path);
          }}
        >
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </button>
        {expanded ? <FolderOpen size={15} className="tree-icon" /> : <Folder size={15} className="tree-icon" />}
        <span className="tree-name" title={node.path}>
          {node.name}
        </span>
        {found ? (
          <span className="count-dot count-dot-hit" title={`${found} 条命中`}>
            {found}
          </span>
        ) : null}
        {hits ? null : <span className="tree-count num">{node.documents}</span>}
        {actions.length ? <RowMenu items={actions} /> : null}
      </div>
      {expanded
        ? node.children.map((c) => (
            <FolderRow
              key={c.path}
              node={c}
              depth={depth + 1}
              selected={selected}
              open={open}
              onToggle={onToggle}
              onSelect={onSelect}
              menu={menu}
              hits={hits}
            />
          ))
        : null}
    </>
  );
}

function RowMenu({ items }: { items: { label: string; danger?: boolean; onSelect: () => void }[] }) {
  const [shown, setShown] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!shown) return undefined;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setShown(false);
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [shown]);
  return (
    <span className={`tree-more ${shown ? 'tree-more-open' : ''}`} ref={ref} onClick={(e) => e.stopPropagation()}>
      <button className="icon-btn" aria-label="更多操作" onClick={() => setShown(!shown)}>
        <MoreHorizontal size={14} />
      </button>
      {shown ? (
        <div className="menu-list menu-list-right" role="menu">
          {items.map((item) => (
            <button
              key={item.label}
              type="button"
              role="menuitem"
              className={`menu-item ${item.danger ? 'menu-item-danger' : ''}`}
              onClick={() => {
                setShown(false);
                item.onSelect();
              }}
            >
              {item.label}
            </button>
          ))}
        </div>
      ) : null}
    </span>
  );
}

export interface TreeProps {
  kbs: KnowledgeBase[] | null;
  selectedKb: string | null;
  folder: string | null;
  tree: FolderNode[];
  manyBackends: boolean;
  connected: boolean;
  unavailable: { id: string; label: string; error: string | null }[];
  onSelectKb: (id: string) => void;
  onSelectFolder: (path: string) => void;
  onCreate: () => void;
  onMineru: () => void;
  folderMenu: (node: FolderNode) => { label: string; danger?: boolean; onSelect: () => void }[];
  /** folders to open, e.g. the parents of the selected one */
  reveal: string[];
  /** while searching the selected knowledge base: its hits by folder and in all */
  hits: { counts: Map<string, number>; total: number } | null;
}

export default function KbTree(props: TreeProps) {
  const { kbs, selectedKb, folder, tree, manyBackends, connected, unavailable } = props;
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [foldersHidden, setFoldersHidden] = useState(false);
  const revealKey = props.reveal.join('|');
  useEffect(() => {
    if (!revealKey) return;
    setFoldersHidden(false);
    setOpen((cur) => new Set([...cur, ...revealKey.split('|')]));
  }, [revealKey]);
  const treeRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setFoldersHidden(false);
    setOpen(new Set());
    treeRef.current?.querySelector('.tree-kb-open')?.scrollIntoView({ block: 'nearest' });
  }, [selectedKb]);
  const toggle = (path: string) =>
    setOpen((cur) => {
      const next = new Set(cur);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  return (
    <aside className="sidebar">
      <div className="sidebar-head">
        <span className="sidebar-title">知识库</span>
        <span className="sidebar-actions">
          <button className="icon-btn sidebar-icon" title="MinerU 解析（对所有知识后端生效）" aria-label="MinerU 解析" onClick={props.onMineru}>
            <SlidersHorizontal size={16} />
          </button>
          <button className="icon-btn sidebar-icon" title="新建知识库" aria-label="新建知识库" onClick={props.onCreate}>
            <Plus size={17} />
          </button>
        </span>
      </div>
      <div className="tree" role="tree" ref={treeRef}>
        {kbs === null ? (
          <div className="empty">
            <Spinner />
          </div>
        ) : kbs.length === 0 ? (
          <div className="empty-hint muted" style={{ padding: 12 }}>
            还没有知识库
          </div>
        ) : (
          kbs.map((item) => {
            const active = item.id === selectedKb;
            const s = item.stats;
            const expanded = active && !foldersHidden;
            return (
              <div
                key={item.id}
                className={`tree-kb ${active ? 'tree-kb-open' : ''}`}
              >
                <div
                  className={`tree-kb-row ${active && !folder && !props.hits ? 'tree-row-active' : ''}`}
                  onClick={() => props.onSelectKb(item.id)}
                  role="treeitem"
                  aria-expanded={expanded}
                  aria-selected={active && !folder}
                >
                  <button
                    className="tree-caret"
                    aria-label={expanded ? '收起' : '展开'}
                    onClick={(e) => {
                      // the selected knowledge base folds its folders away and back; another one is selected (and opens)
                      if (!active) return;
                      e.stopPropagation();
                      setFoldersHidden((hidden) => !hidden);
                    }}
                  >
                    {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                  </button>
                  <span className={`kb-avatar kb-avatar-${avatarTone(item.id)}`} aria-hidden>
                    {Array.from(item.name.trim())[0] ?? '·'}
                  </span>
                  <span className="tree-kb-text">
                    <span className="tree-kb-name" title={item.name}>
                      {item.name}
                    </span>
                    <span className="tree-kb-meta">
                      <span>
                        {s.documents.toLocaleString()} 文档{s.chunks !== undefined ? ` · ${s.chunks.toLocaleString()} 分块` : ''}
                      </span>
                      {manyBackends && item.backend ? <span className="kb-backend-tag">{item.backend.label}</span> : null}
                    </span>
                  </span>
                </div>
                {expanded && tree.length ? (
                  <div className="tree-folders" role="group">
                    {tree.map((node) => (
                      <FolderRow
                        key={node.path}
                        node={node}
                        depth={1}
                        selected={folder}
                        open={open}
                        onToggle={toggle}
                        onSelect={props.onSelectFolder}
                        menu={props.folderMenu}
                        hits={active ? props.hits?.counts ?? null : null}
                      />
                    ))}
                  </div>
                ) : null}
              </div>
            );
          })
        )}
      </div>
      {unavailable.length ? (
        <div className="sidebar-warn" title={unavailable.map((u) => `${u.label}：${u.error ?? ''}`).join('\n')}>
          {unavailable.map((u) => u.label).join('、')} 暂不可用，其上的知识库未列出
        </div>
      ) : null}
      {connected ? null : (
        <div className="sidebar-foot" title="插件后端连接状态">
          <span className="dot dot-off" />
          正在连接…
        </div>
      )}
    </aside>
  );
}
