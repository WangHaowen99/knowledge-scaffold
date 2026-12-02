import { Button, Tag, Typography } from 'antd';
import { Fragment, useEffect, useMemo, useState } from 'react';
import { formatIdentityText, resolveBackendServiceName, traceToAnimationSteps } from '../lib/format.js';
import { ACCENTS, LIGHT, STATUS } from '../theme.js';

const { Text } = Typography;

const SVG_WIDTH = 424;

function getModeColors(mode) {
  if (mode === 'enforce') {
    return { bg: STATUS.error, text: '#ffffff', label: 'enforce' };
  }
  if (mode === 'shadow') {
    return { bg: STATUS.warning, text: '#ffffff', label: 'shadow' };
  }
  if (mode === 'off') {
    return { bg: LIGHT.text3, text: '#ffffff', label: 'off' };
  }
  return { bg: LIGHT.border, text: LIGHT.text2, label: mode || '未知' };
}

function getEdgeColor(status, active) {
  if (status === 'blocked') return STATUS.error;
  if (status === 'cached') return ACCENTS.blue.muted;
  if (status === 'inferred') return STATUS.warning;
  return active ? ACCENTS.blue.primary : STATUS.success;
}

function buildLayout(backends) {
  const list = Array.isArray(backends) && backends.length
    ? backends
    : [{ id: 'weknora', label: 'WeKnora', service_name: 'weknora-adapter', type: 'weknora', authz: true }];

  const hasWeknora = list.some((b) => b.type === 'weknora' || b.id === 'weknora');

  const nodes = {
    console: { id: 'console', x: 16, y: 18, w: 176, h: 60 },
    auth_server: { id: 'auth_server', x: 238, y: 18, w: 170, h: 60 },
    gateway: { id: 'gateway', x: 16, y: 116, w: 176, h: 72 },
    authz: { id: 'authz', x: 238, y: 116, w: 170, h: 52 },
    openfga: { id: 'openfga', x: 238, y: 192, w: 170, h: 48 },
  };

  const backendTop = 278;
  const backendGap = 12;
  const cols = list.length;
  const totalInnerW = SVG_WIDTH - 32 - backendGap * (cols - 1);
  const bw = Math.min(204, Math.max(114, Math.floor(totalInnerW / cols)));
  const rowW = bw * cols + backendGap * (cols - 1);
  const startX = Math.round((SVG_WIDTH - rowW) / 2);

  const backendNodes = list.map((b, idx) => {
    const nodeId = `backend:${b.id}`;
    const serviceName = resolveBackendServiceName(b);
    const rawLabel = (b.label || '').trim();
    const subtitle = rawLabel
      ? (rawLabel.endsWith('后端') ? rawLabel : `${rawLabel} 后端`)
      : `${b.id} 后端`;
    const node = {
      id: nodeId,
      backendId: b.id,
      serviceName,
      subtitle,
      label: rawLabel || b.id,
      type: b.type || '',
      authz: Boolean(b.authz),
      x: startX + idx * (bw + backendGap),
      y: backendTop,
      w: bw,
      h: 72,
    };
    nodes[nodeId] = node;
    return node;
  });

  let svgHeight = backendTop + 88;
  if (hasWeknora) {
    const wkAdapter = backendNodes.find((n) => n.type === 'weknora' || n.backendId === 'weknora') || backendNodes[0];
    const wkW = Math.max(156, wkAdapter.w);
    const wkX = Math.max(16, Math.min(SVG_WIDTH - wkW - 16, Math.round(wkAdapter.x + (wkAdapter.w - wkW) / 2)));
    nodes.weknora = {
      id: 'weknora',
      x: wkX,
      y: backendTop + 108,
      w: wkW,
      h: 46,
    };
    svgHeight = backendTop + 170;
  }

  return { nodes, backendNodes, hasWeknora, svgHeight };
}

function edgeEndpoints(src, dst) {
  if (!src || !dst) return null;
  if (src.id === dst.id) {
    const cx = src.x + src.w / 2;
    const cy = src.y + src.h / 2;
    return { x1: cx, y1: cy, x2: cx, y2: cy, self: true };
  }
  const scx = src.x + src.w / 2;
  const scy = src.y + src.h / 2;
  const dcx = dst.x + dst.w / 2;
  const dcy = dst.y + dst.h / 2;
  const dx = dcx - scx;
  const dy = dcy - scy;

  if (Math.abs(dx) >= Math.abs(dy)) {
    const x1 = dx >= 0 ? src.x + src.w : src.x;
    const x2 = dx >= 0 ? dst.x : dst.x + dst.w;
    return { x1, y1: scy, x2, y2: dcy, self: false };
  }
  const y1 = dy >= 0 ? src.y + src.h : src.y;
  const y2 = dy >= 0 ? dst.y : dst.y + dst.h;
  return { x1: scx, y1, x2: dcx, y2, self: false };
}

function truncateText(text, maxLen) {
  if (!text) return '';
  return text.length > maxLen ? `${text.slice(0, maxLen - 1)}…` : text;
}

export default function ArchitectureDiagram({
  identity,
  gatewayMode,
  backends,
  selectedBackendId,
  trace,
  traceVersion,
}) {
  const layout = useMemo(() => buildLayout(backends), [backends]);
  const animation = useMemo(() => traceToAnimationSteps(trace, backends), [trace, backends]);

  const [playKey, setPlayKey] = useState(0);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [dotProgress, setDotProgress] = useState(0);
  const [playing, setPlaying] = useState(false);

  useEffect(() => {
    setPlayKey((k) => k + 1);
  }, [traceVersion]);

  useEffect(() => {
    const steps = animation.steps;
    if (!steps.length) {
      setActiveIndex(-1);
      setDotProgress(0);
      setPlaying(false);
      return undefined;
    }

    let rafId = 0;
    let cancelled = false;
    const startTs = performance.now();
    const totalMs = animation.totalDurationMs || 1200;
    const stepMs = steps[0].durationMs || 400;
    setPlaying(true);

    const tick = (now) => {
      if (cancelled) return;
      const elapsed = now - startTs;
      if (elapsed >= totalMs) {
        setActiveIndex(steps.length - 1);
        setDotProgress(1);
        setPlaying(false);
        return;
      }
      const idx = Math.min(steps.length - 1, Math.floor(elapsed / stepMs));
      const local = (elapsed - idx * stepMs) / stepMs;
      setActiveIndex(idx);
      setDotProgress(Math.max(0, Math.min(1, local)));
      rafId = requestAnimationFrame(tick);
    };

    rafId = requestAnimationFrame(tick);
    return () => {
      cancelled = true;
      cancelAnimationFrame(rafId);
    };
  }, [animation, playKey]);

  const completedSteps = useMemo(() => {
    if (activeIndex < 0) return [];
    return animation.steps.slice(0, activeIndex + 1);
  }, [animation.steps, activeIndex]);

  const currentStep = activeIndex >= 0 ? animation.steps[activeIndex] : null;
  const blockedFinished = !playing && animation.blocked && animation.steps.length > 0;
  const blockedNodeId = blockedFinished
    ? (animation.blockedAt || animation.steps[animation.steps.length - 1]?.to)
    : null;

  const activeEdgeStateMap = useMemo(() => {
    const map = new Map();
    for (const s of completedSteps) {
      if (s.from === s.to) continue;
      map.set(`${s.from}->${s.to}`, s);
    }
    return map;
  }, [completedSteps]);

  const reachedNodes = useMemo(() => {
    const set = new Set();
    for (const s of completedSteps) {
      set.add(s.from);
      set.add(s.to);
    }
    return set;
  }, [completedSteps]);

  const baseEdges = useMemo(() => {
    const edges = [
      { from: 'console', to: 'auth_server', dashed: false },
      { from: 'console', to: 'gateway', dashed: false },
      { from: 'gateway', to: 'auth_server', dashed: true },
      { from: 'gateway', to: 'authz', dashed: false },
      { from: 'authz', to: 'openfga', dashed: false },
    ];
    for (const bn of layout.backendNodes) {
      edges.push({ from: 'gateway', to: bn.id, dashed: false });
      if (layout.hasWeknora && (bn.type === 'weknora' || bn.backendId === 'weknora')) {
        edges.push({ from: bn.id, to: 'weknora', dashed: false });
      }
    }
    return edges;
  }, [layout]);

  const modeStyle = getModeColors(gatewayMode);
  const identityLabel = identity ? formatIdentityText(identity) : '加载中';
  const identityIsUser = identity?.mode === 'user' && Boolean(identity?.username);

  const highlightBackendId = trace?.backend_id || selectedBackendId || null;

  const renderNodeStroke = (nodeId, defaultBorder = LIGHT.border) => {
    if (blockedNodeId === nodeId) return STATUS.error;
    if (currentStep && (currentStep.to === nodeId || currentStep.from === nodeId)) {
      return currentStep.status === 'blocked' ? STATUS.error : ACCENTS.blue.primary;
    }
    if (reachedNodes.has(nodeId)) return STATUS.success;
    return defaultBorder;
  };

  const renderNodeFill = (nodeId, defaultFill = LIGHT.card) => {
    if (blockedNodeId === nodeId) return '#fef2f2';
    if (currentStep && currentStep.to === nodeId) {
      return currentStep.status === 'blocked' ? '#fef2f2' : ACCENTS.blue.soft;
    }
    return defaultFill;
  };

  const movingDot = useMemo(() => {
    if (!playing || !currentStep) return null;
    const src = layout.nodes[currentStep.from];
    const dst = layout.nodes[currentStep.to];
    const pts = edgeEndpoints(src, dst);
    if (!pts || pts.self) return null;
    const cx = pts.x1 + (pts.x2 - pts.x1) * dotProgress;
    const cy = pts.y1 + (pts.y2 - pts.y1) * dotProgress;
    const color = getEdgeColor(currentStep.status, true);
    return { cx, cy, color };
  }, [playing, currentStep, layout.nodes, dotProgress]);

  return (
    <div className="arch-panel-inner">
      <div className="arch-svg-wrap">
        <svg
          viewBox={`0 0 ${SVG_WIDTH} ${layout.svgHeight}`}
          className="arch-svg"
          role="img"
          aria-label="权限调用链动态架构图"
        >
          <defs>
            <marker id="arrow-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill={LIGHT.border} />
            </marker>
            <marker id="arrow-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill={ACCENTS.blue.primary} />
            </marker>
            <marker id="arrow-ok" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill={STATUS.success} />
            </marker>
            <marker id="arrow-blocked" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill={STATUS.error} />
            </marker>
            <marker id="arrow-warning" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill={STATUS.warning} />
            </marker>
          </defs>

          {/* Base & active edges */}
          {baseEdges.map((edge) => {
            const src = layout.nodes[edge.from];
            const dst = layout.nodes[edge.to];
            const pts = edgeEndpoints(src, dst);
            if (!pts) return null;
            const key = `${edge.from}->${edge.to}`;
            const hit = activeEdgeStateMap.get(key);
            const isCurrent = Boolean(currentStep && currentStep.from === edge.from && currentStep.to === edge.to);

            let stroke = LIGHT.border;
            let strokeWidth = 1.5;
            let markerEnd = 'url(#arrow-muted)';
            let opacity = 0.85;

            if (edge.to.startsWith('backend:') && highlightBackendId) {
              const bid = edge.to.slice('backend:'.length);
              if (bid !== highlightBackendId && !hit) {
                opacity = 0.35;
              }
            }

            if (hit) {
              stroke = getEdgeColor(hit.status, isCurrent);
              strokeWidth = isCurrent ? 2.6 : 2;
              opacity = 1;
              if (hit.status === 'blocked') markerEnd = 'url(#arrow-blocked)';
              else if (hit.status === 'inferred') markerEnd = 'url(#arrow-warning)';
              else markerEnd = isCurrent ? 'url(#arrow-active)' : 'url(#arrow-ok)';
            }

            return (
              <line
                key={key}
                x1={pts.x1}
                y1={pts.y1}
                x2={pts.x2}
                y2={pts.y2}
                stroke={stroke}
                strokeWidth={strokeWidth}
                strokeDasharray={edge.dashed || hit?.dashed ? '5 4' : undefined}
                opacity={opacity}
                markerEnd={markerEnd}
              />
            );
          })}

          {/* Console node */}
          {(() => {
            const n = layout.nodes.console;
            const isFlash = currentStep?.to === 'console';
            return (
              <g className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('console')}
                  stroke={renderNodeStroke('console', ACCENTS.blue.muted)}
                  strokeWidth={1.8}
                />
                <text x={n.x + 10} y={n.y + 22} fontSize="12.5" fontWeight="600" fill={LIGHT.text}>
                  验收页（调用方）
                </text>
                <rect
                  x={n.x + 10}
                  y={n.y + 30}
                  width={n.w - 20}
                  height={20}
                  rx={4}
                  fill={identityIsUser ? ACCENTS.blue.soft : '#fff7ed'}
                />
                <text
                  x={n.x + 16}
                  y={n.y + 44}
                  fontSize="11"
                  fontWeight="600"
                  fill={identityIsUser ? ACCENTS.blue.strong : STATUS.warning}
                >
                  {truncateText(identityLabel, 18)}
                </text>
              </g>
            );
          })()}

          {/* auth-server node */}
          {(() => {
            const n = layout.nodes.auth_server;
            const isFlash = currentStep?.to === 'auth_server';
            return (
              <g className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('auth_server')}
                  stroke={renderNodeStroke('auth_server')}
                  strokeWidth={1.6}
                />
                <text x={n.x + 12} y={n.y + 25} fontSize="12.5" fontWeight="600" fill={LIGHT.text}>
                  auth-server
                </text>
                <text x={n.x + 12} y={n.y + 44} fontSize="11" fill={LIGHT.text3}>
                  登录签发 / JWKS 公钥
                </text>
              </g>
            );
          })()}

          {/* kb-gateway node */}
          {(() => {
            const n = layout.nodes.gateway;
            const isFlash = currentStep?.to === 'gateway';
            return (
              <g className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('gateway')}
                  stroke={renderNodeStroke('gateway', ACCENTS.blue.primary)}
                  strokeWidth={2}
                />
                <text x={n.x + 10} y={n.y + 22} fontSize="13" fontWeight="700" fill={LIGHT.text}>
                  kb-gateway
                </text>
                <rect
                  x={n.x + 10}
                  y={n.y + 30}
                  width={68}
                  height={19}
                  rx={4}
                  fill={modeStyle.bg}
                />
                <text
                  x={n.x + 44}
                  y={n.y + 43}
                  textAnchor="middle"
                  fontSize="11"
                  fontWeight="600"
                  fill={modeStyle.text}
                >
                  {modeStyle.label}
                </text>
                <text x={n.x + 10} y={n.y + 63} fontSize="10.5" fill={LIGHT.text3}>
                  统一入口与鉴权拦截
                </text>
              </g>
            );
          })()}

          {/* authz node */}
          {(() => {
            const n = layout.nodes.authz;
            const isFlash = currentStep?.to === 'authz';
            return (
              <g className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('authz')}
                  stroke={renderNodeStroke('authz')}
                  strokeWidth={1.6}
                />
                <text x={n.x + 12} y={n.y + 22} fontSize="12.5" fontWeight="600" fill={LIGHT.text}>
                  权限服务
                </text>
                <text x={n.x + 12} y={n.y + 40} fontSize="11" fill={LIGHT.text3}>
                  判定与访问记录
                </text>
              </g>
            );
          })()}

          {/* OpenFGA node */}
          {(() => {
            const n = layout.nodes.openfga;
            const isFlash = currentStep?.to === 'openfga';
            return (
              <g className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('openfga')}
                  stroke={renderNodeStroke('openfga')}
                  strokeWidth={1.6}
                />
                <text x={n.x + 12} y={n.y + 21} fontSize="12.5" fontWeight="600" fill={LIGHT.text}>
                  OpenFGA
                </text>
                <text x={n.x + 12} y={n.y + 38} fontSize="11" fill={LIGHT.text3}>
                  关系图谱引擎
                </text>
              </g>
            );
          })()}

          {/* Backend adapter nodes */}
          {layout.backendNodes.map((n) => {
            const isSelected = Boolean(highlightBackendId && highlightBackendId === n.backendId);
            const isDimmed = Boolean(highlightBackendId && highlightBackendId !== n.backendId && !reachedNodes.has(n.id));
            const isFlash = currentStep?.to === n.id;
            const defaultStroke = isSelected ? ACCENTS.blue.primary : LIGHT.border;
            const defaultFill = isSelected ? ACCENTS.blue.soft : LIGHT.card;
            return (
              <g key={n.id} opacity={isDimmed ? 0.42 : 1} className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill(n.id, defaultFill)}
                  stroke={renderNodeStroke(n.id, defaultStroke)}
                  strokeWidth={isSelected ? 2 : 1.5}
                />
                <text x={n.x + 10} y={n.y + 20} fontSize="12" fontWeight="600" fill={LIGHT.text}>
                  {truncateText(n.serviceName, 19)}
                </text>
                <text x={n.x + 10} y={n.y + 35} fontSize="10.5" fill={LIGHT.text3}>
                  {truncateText(n.subtitle, 18)}
                </text>
                {n.authz ? (
                  <>
                    <rect
                      x={n.x + 10}
                      y={n.y + 44}
                      width={72}
                      height={18}
                      rx={4}
                      fill={ACCENTS.blue.soft}
                      stroke={ACCENTS.blue.muted}
                      strokeWidth={0.8}
                    />
                    <text x={n.x + 46} y={n.y + 56.5} textAnchor="middle" fontSize="10.5" fontWeight="600" fill={ACCENTS.blue.strong}>
                      按用户鉴权
                    </text>
                  </>
                ) : (
                  <text x={n.x + 10} y={n.y + 56} fontSize="10.5" fill={LIGHT.text3}>
                    不按用户鉴权
                  </text>
                )}
              </g>
            );
          })}

          {/* WeKnora downstream node */}
          {layout.hasWeknora && layout.nodes.weknora ? (() => {
            const n = layout.nodes.weknora;
            const wkAdapter = layout.backendNodes.find((b) => b.type === 'weknora' || b.backendId === 'weknora');
            const isDimmed = Boolean(
              highlightBackendId && wkAdapter && highlightBackendId !== wkAdapter.backendId && !reachedNodes.has('weknora'),
            );
            const isFlash = currentStep?.to === 'weknora';
            return (
              <g opacity={isDimmed ? 0.42 : 1} className={isFlash ? 'arch-node-flash' : undefined}>
                <rect
                  x={n.x}
                  y={n.y}
                  width={n.w}
                  height={n.h}
                  rx={8}
                  fill={renderNodeFill('weknora', LIGHT.subtle)}
                  stroke={renderNodeStroke('weknora')}
                  strokeWidth={1.6}
                />
                <text x={n.x + n.w / 2} y={n.y + 20} textAnchor="middle" fontSize="12.5" fontWeight="600" fill={LIGHT.text}>
                  WeKnora
                </text>
                <text x={n.x + n.w / 2} y={n.y + 36} textAnchor="middle" fontSize="10.5" fill={LIGHT.text3}>
                  知识库上游服务
                </text>
              </g>
            );
          })() : null}

          {/* Animated moving dot */}
          {movingDot ? (
            <g>
              <circle cx={movingDot.cx} cy={movingDot.cy} r={7.5} fill={movingDot.color} opacity={0.22} />
              <circle cx={movingDot.cx} cy={movingDot.cy} r={4.5} fill={movingDot.color} />
            </g>
          ) : null}
        </svg>
      </div>

      <div className="arch-steps-header">
        <div className="arch-steps-title">
          <Text strong>
            {animation.actionTitle ? `最近调用：${animation.actionTitle}` : '最近调用链路'}
          </Text>
          {animation.blocked ? (
            <Tag
              style={{
                marginInlineEnd: 0,
                color: '#ffffff',
                backgroundColor: STATUS.error,
                borderColor: STATUS.error,
              }}
            >
              已拦截
            </Tag>
          ) : animation.steps.length ? (
            <Tag
              style={{
                marginInlineEnd: 0,
                color: '#ffffff',
                backgroundColor: STATUS.success,
                borderColor: STATUS.success,
              }}
            >
              已完成
            </Tag>
          ) : null}
        </div>
        <Button
          size="small"
          disabled={!animation.steps.length}
          onClick={() => setPlayKey((k) => k + 1)}
        >
          重播
        </Button>
      </div>

      {animation.note ? (
        <div className="arch-trace-note">
          <Text type="secondary">{animation.note}</Text>
        </div>
      ) : null}

      {animation.steps.length ? (
        <ol className="arch-step-list">
          {animation.steps.map((step, idx) => {
            const isCurrent = idx === activeIndex && playing;
            const isDone = idx <= activeIndex;
            const isBlocked = step.status === 'blocked';
            const prevTitle = idx > 0 ? animation.steps[idx - 1].requestTitle : '';
            const showGroupHeader = Boolean(step.requestTitle && step.requestTitle !== prevTitle);
            const cls = [
              'arch-step-item',
              isCurrent ? 'is-current' : '',
              isDone ? 'is-done' : 'is-pending',
              isBlocked ? 'is-blocked' : '',
            ].filter(Boolean).join(' ');
            return (
              <Fragment key={`${step.step}-${idx}`}>
                {showGroupHeader ? (
                  <li className="arch-step-group-header">{step.requestTitle}</li>
                ) : null}
                <li className={cls}>
                  <span>{step.text}</span>
                </li>
              </Fragment>
            );
          })}
        </ol>
      ) : (
        <div className="arch-empty-note">
          <Text type="secondary">
            在右侧切换身份、查看后端、读取或检索知识库后，这里会自动回放真实请求路径与权限判定步骤。
          </Text>
        </div>
      )}
    </div>
  );
}
