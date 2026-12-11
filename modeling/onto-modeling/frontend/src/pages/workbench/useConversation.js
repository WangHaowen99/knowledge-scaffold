// 对话数据：S-01 对话列表、S-05 状态快照、S-06 历史，再带 after=<最后 seq> 接 S-13 对话流
import {
  startTransition, useCallback, useEffect, useReducer, useRef, useState,
} from 'react';
import { useApp, useProject } from '../../app/context.js';
import { take } from '../../app/earlyData.js';
import {
  ackLocalUser, addLocalUser, applyEvent, applyEvents, applySnapshot, dropLocalUser, initialConversation, prependHistory,
} from '../../state/conversation.js';
import { followNewAutobuild, pickConversation } from './pluginModeModel.js';
import { pluginDevEnabled } from '../../lib/features.js';

function reducer(state, action) {
  switch (action.type) {
    case 'reset': return initialConversation();
    // loaded：历史已到，时间线据此分出「打开时已有的」（不播入场动画）和之后新出现的
    case 'history': return { ...applyEvents(initialConversation(), action.events), loaded: true };
    case 'event': return applyEvent(state, action.env);
    case 'events': return applyEvents(state, action.list);
    case 'snapshot': return applySnapshot(state, action.snap);
    case 'prepend': return prependHistory(state, action.events);
    case 'local_user': return addLocalUser(state, action.id, action.text);
    case 'local_ack': return ackLocalUser(state, action.id, action.messageId);
    case 'local_drop': return dropLocalUser(state, action.id);
    default: return state;
  }
}

// 打开时取最近 200 条持久事件（S-06），往上滚再每页 200 条往前翻
const HISTORY_FIRST = 200;
const HISTORY_PAGE = 200;

export function useConversation(preferredId, { preferAutobuild = false } = {}) {
  const { api, services, config } = useApp();
  const allowPluginDev = pluginDevEnabled(config);
  const { pid, subscribe } = useProject();
  const [list, setList] = useState(null);
  const [cid, setCid] = useState(null);
  const [state, dispatch] = useReducer(reducer, undefined, initialConversation);
  const [stream, setStream] = useState('connecting');
  const [loadError, setLoadError] = useState(null);
  const lastSeq = useRef(0);
  lastSeq.current = state.lastSeq;
  // 往前翻页：firstSeq 是已加载的最早一条
  const [older, setOlder] = useState({ hasMore: false, firstSeq: null, loading: false });
  const olderRef = useRef(older);
  olderRef.current = older;
  const cidRef = useRef(cid);
  cidRef.current = cid;
  const listRef = useRef(list);
  listRef.current = list;
  const userSelected = useRef(false);
  const chooseCid = useCallback((id) => { userSelected.current = true; setCid(id); }, []);
  useEffect(() => { userSelected.current = false; }, [pid]);

  const loadList = useCallback(async () => {
    const r = await take(`conversations:${pid}`, () => api.conversations(pid));
    setList(r);
    return r;
  }, [api, pid]);

  // 选对话：地址里指定的 > （l4-run 页）运行对话 > 引擎在线的 > 最近更新的；不指定时不进插件对话（ADR-0087）
  useEffect(() => {
    let alive = true;
    loadList().then(async (r) => {
      if (!alive) return;
      let pick = pickConversation(r.items, { preferredId, liveId: r.live?.conversation_id, preferAutobuild, pluginDevEnabled: allowPluginDev });
      // 旧项目可能只剩插件对话；关闭开发后给它一条正常建模对话。
      if (!pick && !allowPluginDev && r.items?.length) {
        pick = await api.createConversation(pid);
        if (!alive) return;
        await loadList();
      }
      if (alive) setCid(pick?.id || null);
    }).catch((e) => alive && setLoadError(e));
    return () => { alive = false; };
  }, [api, pid, loadList, preferredId, preferAutobuild, allowPluginDev]);

  useEffect(() => {
    if (!cid) return undefined;
    let alive = true;
    let stop = null;
    // 同一帧里到的事件（流式片段一秒几十个）攒成一次更新，时间线一帧只重画一次
    let pending = [];
    let frame = 0;
    const flush = () => { frame = 0; const list = pending; pending = []; if (alive && list.length) dispatch({ type: 'events', list }); };
    const onEvent = (env) => {
      pending.push(env);
      if (!frame) frame = (window.requestAnimationFrame || ((f) => setTimeout(f, 16)))(flush);
    };
    dispatch({ type: 'reset' });
    setOlder({ hasMore: false, firstSeq: null, loading: false });
    (async () => {
      try {
        const [hist, snap] = await Promise.all([api.messages(pid, cid, { limit: HISTORY_FIRST }), api.conversationState(pid, cid)]);
        if (!alive) return;
        // 历史一次画一整条时间线（Markdown 解析占大头）：放进 transition 分片渲染，不在一个长任务里卡住输入
        startTransition(() => {
          dispatch({ type: 'history', events: hist.items || [] });
          setOlder({ hasMore: !!hist.has_more, firstSeq: hist.first_seq ?? null, loading: false });
          dispatch({ type: 'snapshot', snap });
        });
        stop = services.openStream({
          kind: 'conversation',
          url: (q) => api.conversationEventsUrl(pid, cid, q),
          lastId: hist.last_seq || 0,
          onEvent,
          onResume: () => {
            api.conversationState(pid, cid).then((next) => {
              if (alive) dispatch({ type: 'snapshot', snap: next });
            }).catch(() => {});
          },
          onStatus: setStream,
        });
      } catch (e) {
        if (alive) setLoadError(e);
      }
    })();
    return () => { alive = false; stop?.(); if (frame) (window.cancelAnimationFrame || clearTimeout)(frame); };
  }, [api, services, pid, cid]);

  // 项目流里的对话列表变化（EP-21）
  useEffect(() => {
    let alive = true;
    const stop = subscribe((env) => {
      if (env.type !== 'conversation.updated' && env.type !== 'autobuild.run.updated' && env.type !== 'stream.reset') return;
      const nextId = env.data?.deleted ? null : followNewAutobuild(
        listRef.current?.items, cidRef.current, env.data?.conversation,
        { preferredId, userSelected: userSelected.current },
      );
      const previousId = cidRef.current;
      loadList().then(() => {
        if (alive && nextId && cidRef.current === previousId && !userSelected.current) setCid(nextId);
      }).catch(() => {});
    });
    return () => { alive = false; stop(); };
  }, [subscribe, loadList, preferredId]);

  const loadEarlier = useCallback(async () => {
    const cur = olderRef.current;
    if (!cid || !cur.hasMore || cur.loading || cur.firstSeq == null) return;
    setOlder({ ...cur, loading: true });
    try {
      const r = await api.messages(pid, cid, { limit: HISTORY_PAGE, before_seq: cur.firstSeq });
      if (cidRef.current !== cid) return;
      startTransition(() => dispatch({ type: 'prepend', events: r.items || [] }));
      setOlder({ hasMore: !!r.has_more, firstSeq: r.first_seq ?? cur.firstSeq, loading: false });
    } catch {
      if (cidRef.current === cid) setOlder({ ...cur, loading: false });
    }
  }, [api, pid, cid]);

  return {
    list, cid, setCid: chooseCid, state, dispatch, stream, loadError, reloadList: loadList, older, loadEarlier,
  };
}
