'use strict';

const desktop = window.workswarmEnterpriseDesktop;
const keyForm = document.querySelector('#key-form');
const passwordForm = document.querySelector('#password-form');
const keyMethod = document.querySelector('#key-method');
const passwordMethod = document.querySelector('#password-method');
const keyInput = document.querySelector('#desktop-key');
const keyFileInput = document.querySelector('#desktop-key-file');
const keyDropzone = document.querySelector('#key-dropzone');
const filePrimaryText = document.querySelector('#file-primary-text');
const fileSecondaryText = document.querySelector('#file-secondary-text');
const fileClearBtn = document.querySelector('#file-clear-btn');
const serverInput = document.querySelector('#enterprise-url');
const usernameInput = document.querySelector('#username');
const passwordInput = document.querySelector('#password');
const status = document.querySelector('#status');
let busy = false;
let droppedFile = null;

function formatBytes(size) {
  if (size < 1024) return `${size} B`;
  return `${(size / 1024).toFixed(1)} KB`;
}

function selectedFile() {
  return droppedFile || keyFileInput.files[0] || null;
}

function syncFileDisplay() {
  const file = selectedFile();
  if (file) {
    keyDropzone.classList.add('has-file');
    filePrimaryText.textContent = file.name;
    fileSecondaryText.textContent = `已选择密钥文件 · ${formatBytes(file.size)}`;
    fileClearBtn.hidden = false;
  } else {
    keyDropzone.classList.remove('has-file');
    filePrimaryText.textContent = '点击选择或拖拽 .pem 文件到此处';
    fileSecondaryText.textContent = '支持从 JiuwenSwarm Manager 下载的桌面密钥文件';
    fileClearBtn.hidden = true;
  }
}

function clearSelectedFile() {
  droppedFile = null;
  keyFileInput.value = '';
  syncFileDisplay();
}

function showLoginMethod(useKey) {
  if (busy) return;
  keyForm.hidden = !useKey;
  passwordForm.hidden = useKey;
  keyMethod.setAttribute('aria-pressed', String(useKey));
  passwordMethod.setAttribute('aria-pressed', String(!useKey));
  status.textContent = '';
  if (useKey) {
    passwordInput.value = '';
    keyInput.focus();
  } else {
    keyInput.value = '';
    clearSelectedFile();
    (serverInput.value ? usernameInput : serverInput).focus();
  }
}

keyMethod.addEventListener('click', () => showLoginMethod(true));
passwordMethod.addEventListener('click', () => showLoginMethod(false));

keyDropzone.addEventListener('click', (event) => {
  if (busy || event.target === fileClearBtn) return;
  keyFileInput.click();
});
keyDropzone.addEventListener('keydown', (event) => {
  if (busy) return;
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    keyFileInput.click();
  }
});
keyDropzone.addEventListener('dragover', (event) => {
  event.preventDefault();
  if (!busy) keyDropzone.classList.add('is-dragover');
});
keyDropzone.addEventListener('dragleave', () => {
  keyDropzone.classList.remove('is-dragover');
});
keyDropzone.addEventListener('drop', (event) => {
  event.preventDefault();
  keyDropzone.classList.remove('is-dragover');
  if (busy) return;
  const file = event.dataTransfer?.files?.[0];
  if (!file) return;
  droppedFile = file;
  keyFileInput.value = '';
  keyInput.value = '';
  status.textContent = '';
  syncFileDisplay();
});

fileClearBtn.addEventListener('click', (event) => {
  event.stopPropagation();
  if (busy) return;
  clearSelectedFile();
  status.textContent = '';
});

keyFileInput.addEventListener('change', () => {
  droppedFile = null;
  if (keyFileInput.files.length) keyInput.value = '';
  status.textContent = '';
  syncFileDisplay();
});
keyInput.addEventListener('input', () => {
  if (keyInput.value.trim()) clearSelectedFile();
  status.textContent = '';
});

desktop.getLoginServer().then((server) => {
  if (!serverInput.value && server) serverInput.value = server;
}).catch(() => {});

async function submitLogin(form, authenticate) {
  if (busy) return;
  busy = true;
  const button = form.querySelector('button[type="submit"]');
  const labelNode = button.querySelector('.btn-label') || button;
  const label = labelNode.textContent;
  keyMethod.disabled = true;
  passwordMethod.disabled = true;
  button.disabled = true;
  button.classList.add('is-loading');
  status.textContent = '';
  labelNode.textContent = '正在登录…';
  try {
    const result = await authenticate();
    if (result?.error) status.textContent = result.error;
    else {
      keyInput.value = '';
      clearSelectedFile();
      passwordInput.value = '';
    }
  } catch {
    status.textContent = '登录未完成，请重试。';
  } finally {
    busy = false;
    keyMethod.disabled = false;
    passwordMethod.disabled = false;
    button.disabled = false;
    button.classList.remove('is-loading');
    labelNode.textContent = label;
  }
}

async function loginWithDesktopKey() {
  const file = selectedFile();
  if (!file) {
    if (!keyInput.value.trim()) return { error: '请选择 .pem 文件或粘贴桌面登录密钥。' };
    return desktop.loginWithKey(keyInput.value);
  }
  if (!/\.pem$/i.test(file.name) || !file.size || file.size > 16 * 1024) {
    return { error: '请选择有效的桌面密钥 .pem 文件。' };
  }
  let content;
  try {
    content = await file.text();
  } catch {
    return { error: '无法读取桌面密钥文件，请重新选择。' };
  }
  return desktop.loginWithKey(content);
}

keyForm.addEventListener('submit', (event) => {
  event.preventDefault();
  void submitLogin(keyForm, loginWithDesktopKey);
});
passwordForm.addEventListener('submit', (event) => {
  event.preventDefault();
  void submitLogin(passwordForm, () => desktop.loginWithPassword({
    enterpriseUrl: serverInput.value, username: usernameInput.value, password: passwordInput.value,
  }));
});
