// A stand-in Swarm task page that mounts the plugin's exports where the patched Swarm does (interfaces §3), with
// stand-in services (fakeHub.ts). Open http://127.0.0.1:5381/?agent=consume&cur=1.3.0 after `npm run dev`.
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import './host.css';
import * as plugin from '../index';
import { AGENTS, agentOf } from '../agents';
import { enter, useNow } from '../ui/motion';
import { useSessionStore } from './fakeHost/stores/sessionStore';
import { useChatStore } from './fakeHost/stores/chatStore';
import { configure, currentSegments, onSegments, startRun } from './fakeHub';

const params = new URLSearchParams(window.location.search);
configure({ current: params.get('cur') || '1.2.0' });
const startAgent = agentOf(AGENTS[(params.get('agent') || 'consume') as keyof typeof AGENTS]?.template ?? null) ?? AGENTS.jiuwen;
if (startAgent.template) {
  useSessionStore.getState().setMode('new', 'agent');
  useSessionStore.getState().setAgentSelectionIntent('new', { kind: 'select', id: startAgent.template });
}

const TASKS = [
  ['consume', '补水泵频繁启停可能是什么原因？', '1小时前'], ['model', '给安全生产本体补充动火作业规则', '昨天'],
  ['da', '一次网泄漏处置的历史案例分析', '昨天'], ['jiuwen', '换热站的管理规范有哪些内容？', '1天前'],
  ['consume', '本周哪些站的供水温度低于设定值？', '2天前'],
] as const;

function Rail() {
  const items = ['任务', '专家', '技能', '扩展', 'RSI', '设置', '更新', '知识库', '本体包', '知识求索'];
  return (
    <div className="fh-rail">
      <div className="logo" />
      {items.map((item) => <div key={item} className={`it${item === '任务' ? ' on' : ''}`}><i />{item}</div>)}
    </div>
  );
}

function TaskList({ fresh }: { fresh: { agent: keyof typeof AGENTS; title: string } | null }) {
  const icon = (key: keyof typeof AGENTS) => plugin.applicationPluginSessionIcon({ agentTemplateName: AGENTS[key].template ?? undefined });
  return (
    <aside className="fh-tlist">
      <div className="top">工作</div>
      <div className="act">＋ 新建任务</div>
      <div className="act">定时任务</div>
      <div className="lb">任务</div>
      {fresh ? <div className="row on">{icon(fresh.agent)}<span className="tt">{fresh.title}</span><span className="tm">刚刚</span></div> : null}
      {TASKS.map(([agent, title, when]) => (
        <div className="row" key={title}>{icon(agent)}<span className="tt">{title}</span><span className="tm">{when}</span></div>
      ))}
    </aside>
  );
}

function useSegments() {
  return useSyncExternalStore(onSegments, () => currentSegments().length);
}

function TextLine({ text, at }: { text: string; at: number }) {
  const now = useNow(at + 400);
  return <div className="bd" style={enter(at, now)}><p>{text}</p></div>;
}

const CardBlock = plugin.applicationPluginCodeBlocks['kb-card'];

function Stream({ question, agentKey }: { question: string; agentKey: 'model' | 'consume' }) {
  useSegments();
  const ref = useRef<HTMLDivElement>(null);
  const [sentAt] = useState(Date.now());
  const now = useNow(sentAt + 1000);
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (ref.current) ref.current.scrollTop = ref.current.scrollHeight;
    }, 33);
    return () => window.clearInterval(timer);
  }, []);
  const agent = AGENTS[agentKey];
  return (
    <div className="fh-stream" ref={ref}>
      <div className="inner">
        <div className="fh-um"><div className="bb">{question}</div></div>
        {now - sentAt >= 600 ? (
          <div className="fh-am" style={enter(sentAt + 600, now)}>
            <div className="hd"><img src={agent.avatar} width={28} height={28} alt="" />{agent.name}</div>
            {currentSegments().map((segment, i) => (segment.kind === 'text'
              ? <TextLine key={i} text={segment.text} at={segment.at} />
              : <CardBlock key={i} language="kb-card" code={JSON.stringify({ card: segment.card, type: segment.type })} />))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function App() {
  const chosen = useSessionStore((s) => {
    const runtime = s.runtimes[useChatStore.getState().activeSessionId || 'new'];
    return runtime?.agentSelectionIntent.kind === 'select' ? runtime.agentSelectionIntent.id : undefined;
  });
  const [sessionId, setSessionId] = useState<string | undefined>(undefined);
  const [sent, setSent] = useState<{ question: string; agent: 'model' | 'consume' } | null>(null);
  const [draft, setDraft] = useState('');
  // the host's way to put text in the composer (the plugin's fillComposer)
  useEffect(() => {
    const onSync = (event: Event) => setDraft((event as CustomEvent<{ value: string }>).detail.value);
    window.addEventListener('chat-input-sync', onSync);
    return () => window.removeEventListener('chat-input-sync', onSync);
  }, []);
  const agent = agentOf(chosen) ?? AGENTS.jiuwen;
  const welcome = plugin.applicationPluginTaskWelcome({ agentTemplateName: chosen });
  const hide = plugin.applicationPluginTaskInputHide({ agentTemplateName: chosen });
  const ensureSession = useMemo(() => async () => {
    const id = 'sess_demo1';
    const store = useSessionStore.getState();
    const runtime = store.runtimes.new;
    if (runtime) {
      store.setMode(id, runtime.mode);
      store.setAgentSelectionIntent(id, runtime.agentSelectionIntent);
    }
    useChatStore.setState({ activeSessionId: id });
    setSessionId(id);
    return id;
  }, []);
  const send = () => {
    const question = draft.trim();
    if (!question || sent || (agent.key !== 'model' && agent.key !== 'consume')) return;
    // as the host does: the conversation is made, the composer's picks stored, then the message goes
    void ensureSession().then((id) => plugin.applicationPluginBeforeFirstMessage({ sessionId: id, agentTemplateName: chosen }));
    startRun(agent.key);
    setSent({ question, agent: agent.key });
    setDraft('');
  };
  const composer = (
    <div className="fh-composer" data-testid="chat-panel-compose">
      <plugin.applicationPluginTaskInputChips sessionId={sessionId} agentTemplateName={chosen} ensureSession={ensureSession} />
      <textarea id="cin" rows={1} value={draft} onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            send();
          }
        }}
        placeholder={sent ? (sent.agent === 'model' ? '回复建模' : '继续提问') : welcome?.placeholder ?? AGENTS.jiuwen.placeholder} />
      <div className="fh-bar">
        <span className="fh-tb icon"><svg className="fh-i" viewBox="0 0 24 24"><path d="M5 12h14"/><path d="M12 5v14"/></svg></span>
        <plugin.applicationPluginTaskInputToolbar sessionId={sessionId} agentTemplateName={chosen} ensureSession={ensureSession} />
        {hide.mode ? null : <span className="fh-tb">单Agent模式<svg className="fh-i chev" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg></span>}
        <span className="sp" />
        <span className="fh-tb"><svg className="fh-i" viewBox="0 0 24 24"><path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/></svg>qwen-plus<svg className="fh-i chev" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg></span>
        <span className={`fh-send${draft.trim() ? ' on' : ''}`} onClick={send}><svg className="fh-i" viewBox="0 0 24 24" style={{ strokeWidth: 2.2 }}><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg></span>
      </div>
    </div>
  );
  return (
    <>
      <Rail />
      <TaskList fresh={sent ? { agent: sent.agent, title: sent.question } : null} />
      {sent ? (
        <main className="fh-chat">
          <div className="ttl">{sent.question}<span className="fh-abadge"><img src={AGENTS[sent.agent].avatar} width={18} height={18} alt="" />{AGENTS[sent.agent].name}</span></div>
          <Stream question={sent.question} agentKey={sent.agent} />
          <div className="fh-rpanel" />
          <div className="fh-ccomp">{composer}</div>
          <div className="fh-foot" style={{ right: 340 }}>内容由AI生成，仅供参考</div>
        </main>
      ) : (
        <main className="fh-home">
          <div className="col" style={{ top: 120 }}><div className="fh-wh">{welcome?.title ?? `WorkSwarm ${AGENTS.jiuwen.title}`}</div></div>
          <div className="col" style={{ top: 178 }}>
            <plugin.applicationPluginTaskInputAbove sessionId={sessionId} hasHistory={false} ensureSession={ensureSession} />
          </div>
          <div className="col" style={{ top: 232 }}>
            {composer}
            <div className="fh-rec">
              <div className="lb">为你推荐</div>
              {(welcome?.suggestions ?? AGENTS.jiuwen.suggestions).map((q) => <div className="q" key={q} onClick={() => setDraft(q)}>{q}</div>)}
            </div>
          </div>
          <div className="fh-foot">内容由AI生成，仅供参考</div>
        </main>
      )}
      <plugin.applicationPluginTaskRuntime sessionId={sessionId} />
    </>
  );
}

createRoot(document.getElementById('root') as HTMLElement).render(<App />);
