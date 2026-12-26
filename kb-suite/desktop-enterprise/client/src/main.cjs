'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { once } = require('node:events');
const { pathToFileURL } = require('node:url');
const { app, BrowserWindow, Menu, Tray, dialog, ipcMain, nativeImage, shell } = require('electron');
const { createDesktopPanel } = require('./desktopPanel.cjs');
const { createDesktopRuntime } = require('./desktopRuntime.cjs');
const { loadWorkspace, openHubPublish } = require('./workspaceNavigation.cjs');
const { createSidecarProxy } = require('./sidecar.cjs');
const { createLocalSwarmManager, detectLocalSwarmExe, findBundledLocalSwarm } = require('./localSwarm.cjs');
const { redeemDesktopKey, signInWithPassword } = require('./desktopLogin.cjs');
const { restoreTrust } = require('./desktopTls.cjs');
const { configureChromiumNetworking, hardenSession } = require('./networkIsolation.cjs');

configureChromiumNetworking(app.commandLine);
if (process.platform === 'win32' && app.isPackaged) {
  // Match the AppUserModelID of the shortcuts installed by electron-builder.
  app.setAppUserModelId('com.openjiuwen.workswarm.enterprise.desktop');
}

const DEFAULT_CONFIG = {
  enterpriseUrl: process.env.WORKSWARM_ENTERPRISE_URL || '',
  mode: process.env.WORKSWARM_DESKTOP_MODE || 'enterprise', // 'enterprise' | 'hybrid'
  prestartLocalAgent: true,
  localSwarmExe: process.env.WORKSWARM_LOCAL_EXE || '',
  sidecarPort: Number(process.env.WORKSWARM_SIDECAR_PORT || 18999),
};

let mainWindow = null;
let panel = null;
let tray = null;
let quitting = false;
let sidecar = null;
let sidecarPort = 0;
let sidecarStartPromise = null;
let runtime = null;
let loginInProgress = false;
let signingOut = false;
let modeChanging = false;
const loginFile = path.join(__dirname, 'login.html');
const loginUrl = pathToFileURL(loginFile).href;
const desktopPartition = 'persist:workswarm-enterprise';
let shutdownStarted = false;
let shutdownComplete = false;

function configPath() {
  return path.join(app.getPath('userData'), 'enterprise-desktop-config.json');
}

function loadConfig() {
  try {
    const raw = JSON.parse(fs.readFileSync(configPath(), 'utf-8'));
    return { ...DEFAULT_CONFIG, ...raw };
  } catch {
    return { ...DEFAULT_CONFIG };
  }
}

function saveConfig(next) {
  const merged = { ...loadConfig(), ...next };
  fs.mkdirSync(path.dirname(configPath()), { recursive: true });
  fs.writeFileSync(configPath(), JSON.stringify(merged, null, 2) + '\n', 'utf-8');
  return merged;
}

function resolveIcon() {
  if (app.isPackaged && process.platform === 'win32') {
    // Windows loads ICO files by path, outside the Electron archive.
    return path.join(process.resourcesPath, 'logo.ico');
  }
  const candidates = [
    path.join(__dirname, '..', 'assets', 'logo.ico'),
    path.join(__dirname, '..', 'assets', 'logo.png'),
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return undefined;
}

function entryUrl() {
  return sidecarPort ? `http://127.0.0.1:${sidecarPort}` : '';
}

async function ensureSidecarStarted(preferredPort) {
  if (sidecarPort) return sidecarPort;
  if (sidecarStartPromise) return sidecarStartPromise;
  const targetPort = preferredPort || loadConfig().sidecarPort || DEFAULT_CONFIG.sidecarPort;
  sidecarStartPromise = (async () => {
    try {
      sidecarPort = await sidecar.start(targetPort);
    } catch {
      sidecarPort = await sidecar.start(0);
    }
    return sidecarPort;
  })();
  try {
    return await sidecarStartPromise;
  } finally {
    sidecarStartPromise = null;
  }
}

async function stopSidecarListener() {
  if (sidecarStartPromise) {
    try { await sidecarStartPromise; } catch {}
  }
  sidecarPort = 0;
  if (sidecar && sidecar.server.listening) {
    await sidecar.stop();
  }
}

function chooseExecutionMode() {
  if (modeChanging || loginInProgress || signingOut || quitting || !panel || !mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
  if (panel.visible) return panel.refocus();
  const cfg = loadConfig();
  panel.choose(cfg, runtime.status);
}

async function changeExecutionMode(mode, prestartLocalAgent) {
  if (modeChanging || loginInProgress || signingOut || quitting) return;
  const previous = loadConfig();
  const switching = previous.mode !== mode;
  const next = { ...previous, mode, prestartLocalAgent };
  if (!switching && previous.prestartLocalAgent === prestartLocalAgent) return panel.hide();
  modeChanging = true;
  buildAppMenu();
  let failure = switching ? '切换失败，请检查服务连接后重试。' : '无法保存设置，请重试。';
  let navigating = false;
  try {
    if (previous.desktopProfile && switching) {
      const local = mode === 'hybrid';
      panel.loading(local ? '正在切换到本地' : '正在切换到云端',
        local ? (runtime.status === 'ready' ? '正在连接本地主 Agent' : '正在等待本地主 Agent 就绪') : '正在连接企业工作台');
      const result = await runtime.configure(next);
      if (quitting || loadConfig().desktopProfile !== previous.desktopProfile) return panel.hide();
      if (local && !result?.started) {
        failure = result?.reason || '本地主 Agent 未启动，请重试。';
        throw new Error(failure);
      }
      panel.loading('正在打开工作台', local ? '切换到本地主 Agent' : '切换到云端主 Agent', true);
      navigating = true;
      await loadWorkspace(mainWindow, entryUrl() + '/');
    } else if (previous.desktopProfile && mode === 'enterprise') {
      if (!prestartLocalAgent) panel.loading('正在关闭本地主 Agent', '企业工作台将保持打开');
      await runtime.configure(next);
    }
    if (quitting || loadConfig().desktopProfile !== previous.desktopProfile) return panel.hide();
    saveConfig({ mode, prestartLocalAgent });
    panel.hide();
  } catch {
    if (quitting || loadConfig().desktopProfile !== previous.desktopProfile) return panel.hide();
    if (previous.desktopProfile) {
      panel.loading('正在恢复原模式', '请稍候，正在重新连接工作台', true);
      try {
        const restored = await runtime.configure(previous);
        if (previous.mode === 'hybrid' && !restored?.started) throw new Error();
        if (navigating || (switching && previous.mode === 'hybrid')) {
          await loadWorkspace(mainWindow, entryUrl() + '/');
        }
      } catch {
        failure = '未能恢复原连接，请检查网络并重新打开桌面端。';
      }
    }
    panel.choose(previous, runtime.status, next, failure);
  } finally {
    modeChanging = false;
    if (!quitting) buildAppMenu();
  }
}

function executionModeItem() {
  return {
    label: '执行模式',
    enabled: !modeChanging && !loginInProgress && !signingOut,
    click: chooseExecutionMode,
  };
}

function signOutItem() {
  return {
    label: '退出登录',
    enabled: !signingOut && !modeChanging && !loginInProgress && Boolean(loadConfig().desktopProfile),
    click: () => void returnToLogin(true),
  };
}

// This path must work even when the saved enterprise server is completely offline.
async function returnToLogin(ask = false) {
  const win = mainWindow;
  if (!win || quitting || signingOut || (ask && (loginInProgress || modeChanging))) return;
  signingOut = true;
  try {
    if (ask) {
      if (win.isMinimized()) win.restore();
      win.show();
      win.focus();
      const { response } = await dialog.showMessageBox(win, {
        type: 'question', title: '退出登录', message: '退出当前账号，返回登录页？',
        detail: '这会清除本机登录状态并停止本地主 Agent。请先保存正在编辑的内容。',
        buttons: ['取消', '退出登录'], defaultId: 0, cancelId: 0,
      });
      if (response !== 1 || quitting) return;
    }
    panel.loading('正在退出登录', '正在关闭工作台和本地主 Agent', true);
    saveConfig({ desktopProfile: '', deploymentTrust: null, enterpriseUrl: '' });
    const web = win.webContents;
    for (const child of BrowserWindow.getAllWindows()) {
      if (child !== win && child.webContents.session === web.session) child.destroy();
    }
    sidecar.clearAuth();
    try {
      // The workspace redirects to /auth on logout. Finish cancelling that navigation
      // before loadFile starts listening for the next page's load events.
      if (web.isLoading()) {
        const stopped = once(web, 'did-stop-loading', { signal: AbortSignal.timeout(5000) });
        web.stop();
        await stopped;
      }
      await win.loadFile(loginFile);
      web.navigationHistory.clear();
    } finally {
      // Clear the whole desktop partition even if opening the login page fails.
      await Promise.all([runtime.reset(), stopSidecarListener(), web.session.clearStorageData({
        storages: ['cookies', 'localstorage', 'indexdb', 'serviceworkers', 'cachestorage'],
      })]);
    }
  } catch {
    if (!quitting) dialog.showErrorBox('退出登录未完成', '请从系统托盘退出桌面端，再重新打开。');
  } finally {
    signingOut = false;
    if (!quitting) {
      panel.hide();
      buildAppMenu();
    }
  }
}

function buildAppMenu() {
  const template = [
    executionModeItem(),
    {
      label: '视图',
      submenu: [
        { role: 'resetZoom', label: '重置缩放' },
        { role: 'zoomIn', label: '放大' },
        { role: 'zoomOut', label: '缩小' },
        { label: '重新加载界面', accelerator: 'CmdOrCtrl+R', click: () => { if (!panel?.visible) mainWindow?.webContents.reload(); } },
      ],
    },
    signOutItem(),
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
  updateTrayMenu();
}

function showMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed() || quitting) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function updateTrayMenu() {
  if (!tray) return;
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '显示主窗口', click: showMainWindow },
    executionModeItem(),
    signOutItem(),
    { type: 'separator' },
    { label: '退出', click: () => { quitting = true; app.quit(); } },
  ]));
}

function ensureTray() {
  if (tray) return;
  const iconPath = resolveIcon();
  const img = iconPath ? nativeImage.createFromPath(iconPath) : nativeImage.createEmpty();
  tray = new Tray(img);
  tray.setToolTip('WorkSwarm Enterprise Desktop');
  updateTrayMenu();
  tray.on('double-click', showMainWindow);
}

async function createMainWindow() {
  let cfg = loadConfig();
  try {
    restoreTrust(cfg.enterpriseUrl, cfg.deploymentTrust);
  } catch {
    cfg = saveConfig({ desktopProfile: '', deploymentTrust: null });
  }
  const bundledAgent = findBundledLocalSwarm();
  sidecar = createSidecarProxy({
    enterpriseUrl: cfg.enterpriseUrl,
    deploymentTrust: cfg.deploymentTrust,
    mode: cfg.mode,
    builtinSkillsDir: bundledAgent ? path.join(path.dirname(bundledAgent), '_internal', 'jiuwenswarm',
      'resources', 'agent', 'workspace', 'skills') : undefined,
    onAuthenticated: () => runtime?.authenticated(),
    restartWorkspace: () => runtime.restartWorkspace(),
    onWorkspaceReady: () => runtime.authenticated(),
    onWorkspaceRestartFailed: (result) => {
      if (quitting || signingOut || modeChanging) return;
      const current = loadConfig();
      if (!current.desktopProfile || current.mode !== 'hybrid') return;
      void changeExecutionMode('enterprise', current.prestartLocalAgent !== false).finally(() => {
        if (!quitting && !signingOut) {
          dialog.showErrorBox('本地主 Agent 切换失败', result?.reason || '已切回云端主 Agent。');
        }
      });
    },
    onAccountCleared: () => { void runtime?.reset(); },
  });
  runtime = createDesktopRuntime({
    sidecar,
    get sidecarPort() { return sidecarPort; },
    createManager: (profile) => createLocalSwarmManager({
      dataDir: path.join(app.getPath('userData'), 'local-agents', profile),
    }),
    onStatus: (status) => panel?.setRuntimeStatus(status),
  });
  // The portable launcher finds this window even when the current task changes its page title.
  const portableTitle = process.platform === 'win32' && process.env.PORTABLE_EXECUTABLE_FILE
    ? process.env.WORKSWARM_PORTABLE_WINDOW_TITLE : undefined;
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    title: portableTitle || 'WorkSwarm Enterprise',
    icon: resolveIcon(),
    backgroundColor: '#f5f7f9',
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'mainPreload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: false,
      spellcheck: false,
      partition: desktopPartition,
    },
  });

  if (portableTitle) {
    mainWindow.on('page-title-updated', (event) => event.preventDefault());
    const WM_APP = 0x8000;
    mainWindow.hookWindowMessage(WM_APP + 1, () => setImmediate(showMainWindow));
  }

  // Keep external links opening in the system browser, same-origin links inside Electron
  const restrictNavigation = (web) => {
    web.setWindowOpenHandler(({ url }) => {
      const origin = entryUrl();
      if (origin && url === origin + '/hub-sso/publish') {
        void openHubPublish(web, origin, shell.openExternal, {
          requestTicket: () => sidecar?.requestHubPublishTicket(),
        }).catch(() => {
          if (!web.isDestroyed() && !quitting && !signingOut) {
            dialog.showErrorBox('无法打开企业广场', '请检查企业广场地址和系统默认浏览器设置后重试。');
          }
        });
        return { action: 'deny' };
      }
      if (origin && url.startsWith(origin + '/')) {
        return {
          action: 'allow',
          overrideBrowserWindowOptions: {
            icon: resolveIcon(),
            webPreferences: {
              preload: path.join(__dirname, 'mainPreload.cjs'),
              contextIsolation: true,
              nodeIntegration: false,
              sandbox: true,
              devTools: false,
              spellcheck: false,
              partition: desktopPartition,
            },
          },
        };
      }
      if (/^https?:\/\//i.test(url)) {
        void shell.openExternal(url);
      }
      return { action: 'deny' };
    });
    web.on('will-navigate', (event, url) => {
      const origin = entryUrl();
      if (origin && url === origin + '/__sidecar/return-to-login') {
        event.preventDefault();
        void returnToLogin(true);
        return;
      }
      if ((!origin || !url.startsWith(origin + '/')) && url !== loginUrl) event.preventDefault();
    });
    web.on('did-create-window', (child) => {
      restrictNavigation(child.webContents);
    });
  };
  restrictNavigation(mainWindow.webContents);
  const onNavigation = (_event, url) => {
    const origin = entryUrl();
    if (!origin || !url.startsWith(origin + '/auth') || !/^\/auth(?:\/|$)/.test(new URL(url).pathname)) return;
    void returnToLogin();
  };
  mainWindow.webContents.on('did-navigate', onNavigation);
  mainWindow.webContents.on('did-navigate-in-page', onNavigation);

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
    mainWindow.focus();
  });

  mainWindow.on('close', (event) => {
    if (!quitting && process.platform === 'win32') {
      event.preventDefault();
      mainWindow.hide();
    }
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  panel = await createDesktopPanel(mainWindow, (mode, prestart) => void changeExecutionMode(mode, prestart));
  buildAppMenu();
  ensureTray();

  if (!cfg.desktopProfile) {
    await mainWindow.loadFile(loginFile);
    return;
  }
  // A returning user may wait for the local runtime before the first navigation.
  mainWindow.show();
  try {
    await openWorkspace(cfg, { allowOffline: true });
  } catch (error) {
    if (!quitting && !signingOut && loadConfig().desktopProfile) throw error;
  } finally {
    if (!signingOut) panel.hide();
  }
}

async function openWorkspace(cfg, navigation) {
  panel.loading(cfg.mode === 'hybrid' ? '正在启动本地主 Agent' : '正在连接企业工作台',
    cfg.mode === 'hybrid' ? '首次启动可能需要一点时间' : '正在准备云端工作空间', true);
  if (quitting) return;
  await ensureSidecarStarted(cfg.sidecarPort);
  if (quitting) return;
  const result = await runtime.configure(cfg);
  if (quitting || loadConfig().desktopProfile !== cfg.desktopProfile) return;
  if (cfg.mode === 'hybrid' && !result?.started) {
    await runtime.configure(saveConfig({ mode: 'enterprise' }));
    buildAppMenu();
    dialog.showErrorBox('本地主 Agent 未启动', result?.reason || '当前使用云端主 Agent。');
  }
  panel.loading('正在打开工作台', '正在加载任务和企业服务', true);
  await loadWorkspace(mainWindow, entryUrl() + '/', navigation);
}

function isTrustedDesktopFrame(event) {
  const url = event.senderFrame?.url || '';
  if (url === loginUrl) return isDesktopLoginPage(event);
  const origin = entryUrl();
  return Boolean(origin && url.startsWith(origin + '/') && event.sender?.session === mainWindow?.webContents.session);
}

ipcMain.handle('ent:get-state', (event) => {
  if (!isTrustedDesktopFrame(event)) return null;
  const cfg = loadConfig();
  return {
    config: cfg,
    sidecarPort,
    hasBundledLocalSwarm: Boolean(findBundledLocalSwarm()),
    detectedLocalExe: detectLocalSwarmExe(cfg.localSwarmExe),
    status: sidecar ? sidecar.getStatus() : null,
  };
});

function isDesktopLoginPage(event) {
  const web = mainWindow?.webContents;
  return Boolean(web && event.sender === web && event.senderFrame === web.mainFrame && event.senderFrame.url === loginUrl);
}

async function loginToWorkspace(event, authenticate) {
  const web = mainWindow?.webContents;
  if (!isDesktopLoginPage(event) || loginInProgress || signingOut || modeChanging || panel.visible) {
    return { error: '请在桌面登录页重试。' };
  }
  loginInProgress = true;
  buildAppMenu();
  let bootstrapping = false;
  try {
    panel.loading('正在验证身份', '正在连接企业身份中心');
    const { origin, bundle, trust = null } = await authenticate();
    panel.loading('验证成功', '正在准备你的工作空间', true);
    bootstrapping = true;
    await ensureSidecarStarted();
    const localOrigin = entryUrl();
    await web.session.clearStorageData({ origin: localOrigin, storages: ['cookies', 'localstorage', 'indexdb'] });
    const desktopProfile = createHash('sha256').update(origin + '\0' + bundle.user_id).digest('hex');
    const cfg = saveConfig({ enterpriseUrl: origin, desktopProfile, deploymentTrust: trust });
    sidecar.setConfig({ enterpriseUrl: origin, mode: cfg.mode, deploymentTrust: trust });
    sidecar.setAuth(bundle.access_token, { user_id: bundle.user_id });
    await web.session.cookies.set({
      url: localOrigin, name: 'openjiuwen_user_access_token', value: bundle.access_token, sameSite: 'lax',
    });
    await mainWindow.loadURL(localOrigin + '/__sidecar/login-bootstrap');
    await web.executeJavaScript(`localStorage.setItem("openjiuwen_access_token", ${JSON.stringify(bundle.access_token)});
      localStorage.setItem("openjiuwen_refresh_token", ${JSON.stringify(bundle.refresh_token)});`);
    await openWorkspace(cfg);
    return { ok: true };
  } catch (error) {
    if (bootstrapping && !signingOut) {
      await returnToLogin();
      dialog.showErrorBox('工作台打开失败', '请检查网络连接后重新登录。');
      return { error: '工作台打开失败。' };
    }
    return { error: error.message || '登录未完成，请重试。' };
  } finally {
    loginInProgress = false;
    if (!signingOut) panel.hide();
    if (!quitting) buildAppMenu();
  }
}

async function confirmHttpLogin(origin) {
  const { response } = await dialog.showMessageBox(mainWindow, {
    type: 'warning', title: 'HTTP 连接未加密', message: '是否通过 HTTP 登录？',
    detail: origin + '\n登录凭据和工作内容将以明文传输。请仅在可信网络中继续，公网请使用 HTTPS。',
    buttons: ['取消', '继续登录'], defaultId: 0, cancelId: 0,
  });
  return response === 1;
}

ipcMain.handle('ent:get-login-server', (event) => isDesktopLoginPage(event) ? loadConfig().enterpriseUrl : '');
ipcMain.handle('ent:login-with-key', (event, key) =>
  loginToWorkspace(event, () => redeemDesktopKey(key, undefined, confirmHttpLogin)));
ipcMain.handle('ent:login-with-password', (event, credentials) =>
  loginToWorkspace(event, () => signInWithPassword(credentials, undefined, confirmHttpLogin)));

ipcMain.handle('ent:select-project-directory', async (event) => {
  if (!isTrustedDesktopFrame(event)) return null;
  const res = await dialog.showOpenDialog(mainWindow || undefined, {
    title: '选择本地项目目录',
    properties: ['openDirectory', 'createDirectory'],
  });
  return res.canceled ? null : (res.filePaths[0] || null);
});

ipcMain.handle('ent:select-local-file', async (event, opts = {}) => {
  if (!isTrustedDesktopFrame(event)) return null;
  const res = await dialog.showOpenDialog(mainWindow || undefined, {
    title: opts?.title || '选择本地文件',
    defaultPath: opts?.initialPath || undefined,
    properties: ['openFile'],
  });
  return res.canceled ? null : (res.filePaths[0] || null);
});

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('session-created', (ses) => {
    hardenSession(ses, () => sidecarPort);
  });

  app.on('second-instance', showMainWindow);

  app.whenReady().then(() => createMainWindow()).catch((err) => {
    console.error('[enterprise-desktop] startup failed:', err);
    dialog.showErrorBox('启动失败', String(err?.message || err));
    app.quit();
  });

  app.on('before-quit', (event) => {
    if (shutdownComplete) return;
    event.preventDefault();
    if (shutdownStarted) return;
    quitting = true;
    shutdownStarted = true;
    if (sidecar && sidecar.server.listening) void sidecar.stop();
    void Promise.resolve(runtime?.reset()).finally(() => {
      shutdownComplete = true;
      app.quit();
    });
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin' && quitting) {
      app.quit();
    }
  });
}
