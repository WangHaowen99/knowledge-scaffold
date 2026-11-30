import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App.tsx';
import { Api } from './api/client.ts';
import type { Transport } from './api/transport.ts';
import { syncThemeWithHost } from './theme.ts';
import { ApiContext } from './ui/load.ts';
import './styles/kb-base.css';
import './styles/onto.css';
import './styles/swarm.css';
import './styles/onto2.css';
import './styles/film.css';
import './styles/app.css';

async function transport(): Promise<Transport> {
  const params = new URLSearchParams(window.location.search);
  if (params.get('mock') === '1') {
    // synthetic data in the contracts' shapes, loaded only in this mode
    const { MockBackend } = await import('./mock/server.ts');
    const mock = new MockBackend();
    mock.applyScene(params.get('scene'));
    return mock;
  }
  const { PluginTransport } = await import('./api/plugin.ts');
  return new PluginTransport();
}

syncThemeWithHost();
transport().then((t) => {
  createRoot(document.getElementById('root') as HTMLElement).render(
    <StrictMode>
      <ApiContext.Provider value={new Api(t)}>
        <App />
      </ApiContext.Provider>
    </StrictMode>,
  );
});
