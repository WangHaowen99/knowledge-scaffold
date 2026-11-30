import { useCallback, useEffect, useState } from 'react';
import { parseRoute, type Route } from './logic/route.ts';
import { ConnectorPage } from './pages/ConnectorPage.tsx';
import { PackagePage } from './pages/PackagePage.tsx';
import { ToastHost } from './ui/common.tsx';

export type Go = (hash: string, opts?: { replace?: boolean }) => void;

export function App() {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash));

  useEffect(() => {
    const onHash = () => setRoute(parseRoute(window.location.hash));
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // in-page moves (tab, version, selection) replace the entry so Back leaves the page state sane
  const go: Go = useCallback((hash, opts) => {
    if (opts?.replace) {
      window.history.replaceState(null, '', hash);
      setRoute(parseRoute(hash));
    } else {
      window.location.hash = hash;
    }
  }, []);

  return (
    <>
      {route.page === 'connector' ? <ConnectorPage route={route} /> : <PackagePage route={route} go={go} />}
      <ToastHost />
    </>
  );
}
