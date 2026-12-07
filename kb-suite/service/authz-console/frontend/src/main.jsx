import { ConfigProvider, theme as antdTheme, unstableSetRender } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';
import { antdTokens, applyCssVars } from './theme.js';
import './styles.css';

// antd v5 静态方法（Modal.confirm / message.*）在 React 19 下需通过 createRoot 挂载，
// 否则静态弹窗与提示不会渲染。
unstableSetRender((node, container) => {
  container._reactRoot ||= createRoot(container);
  const root = container._reactRoot;
  root.render(node);
  return async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
    root.unmount();
  };
});

const reducedMotionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');

function Root() {
  const [reducedMotion, setReducedMotion] = useState(reducedMotionQuery.matches);

  useEffect(() => {
    applyCssVars();
  }, []);

  useEffect(() => {
    const onChange = (event) => setReducedMotion(event.matches);
    reducedMotionQuery.addEventListener('change', onChange);
    return () => reducedMotionQuery.removeEventListener('change', onChange);
  }, []);

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: { ...antdTokens(), motion: !reducedMotion },
        algorithm: antdTheme.defaultAlgorithm,
      }}
    >
      <App />
    </ConfigProvider>
  );
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
