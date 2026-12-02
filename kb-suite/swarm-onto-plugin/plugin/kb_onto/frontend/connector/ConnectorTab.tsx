// 扩展 › 连接器广场 › 「数据源」: the manager app's connector pages (AI-assisted form, test, save) in a frame.
import { useEffect, useRef, useState } from 'react';
import { ASSET_BASE } from '../hostAdapter';

export const CONNECTOR_PAGE = `${ASSET_BASE}manager/index.html`;
const DEFAULT_ROUTE = '#/connectors/new';
const ROUTE_EVENT = 'kb-onto:connector-route';

let pendingRoute: string | null = null;

/** Open the tab at a connector route (`#/connectors/new?…`, `#/connectors/<id>`); a mounted tab follows at once. */
export function requestConnectorRoute(hash: string): void {
  pendingRoute = hash;
  window.dispatchEvent(new CustomEvent(ROUTE_EVENT));
}

function takeRoute(): string {
  const route = pendingRoute || DEFAULT_ROUTE;
  pendingRoute = null;
  return route;
}

export function ConnectorTab() {
  const [route] = useState(takeRoute);
  const frame = useRef<HTMLIFrameElement>(null);
  useEffect(() => {
    const follow = () => {
      const next = takeRoute();
      try {
        if (frame.current?.contentWindow) frame.current.contentWindow.location.hash = next;
      } catch {
        // the frame is ours and same-origin; nothing to do if it is gone
      }
    };
    window.addEventListener(ROUTE_EVENT, follow);
    return () => window.removeEventListener(ROUTE_EVENT, follow);
  }, []);
  return <iframe ref={frame} className="kbo-frame" src={`${CONNECTOR_PAGE}${route}`} title="数据源" />;
}
