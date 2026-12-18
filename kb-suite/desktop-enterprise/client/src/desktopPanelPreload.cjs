'use strict';

const { ipcRenderer } = require('electron');

window.addEventListener('DOMContentLoaded', () => {
  const dialog = document.querySelector('#mode');
  const radios = [...dialog.querySelectorAll('input[type="radio"]')];
  const prestart = dialog.querySelector('#prestart');
  const status = dialog.querySelector('#runtime-status');
  const confirm = document.querySelector('#apply');
  const error = document.querySelector('#error');
  const loading = document.querySelector('#loading');
  let current;
  let pending = false;

  const selected = () => radios.find((radio) => radio.checked)?.value;
  function cancel() {
    if (!pending && dialog.open) ipcRenderer.send('ent:panel-action', 'cancel');
  }
  function updateChoice() {
    const switching = selected() !== current.mode;
    confirm.disabled = pending || (!switching && prestart.checked === current.prestart);
    confirm.textContent = switching ? '确认切换' : '保存设置';
    document.querySelector('#notice').textContent = !current.signedIn ? '所选模式将在登录后生效。'
      : switching ? '切换会重新加载工作台，请先保存当前编辑。' : '';
    error.hidden = true;
  }
  function showStatus(state) {
    const text = {
      starting: '本地主 Agent 正在后台启动…',
      ready: '本地主 Agent 已就绪',
      failed: '预启动失败，切换到本地时将重试。',
    }[state];
    status.hidden = !text || !current?.signedIn;
    status.classList.toggle('failed', state === 'failed');
    status.textContent = text || '';
  }
  ipcRenderer.on('ent:runtime-status', (_event, state) => showStatus(state));
  dialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    cancel();
  });
  dialog.querySelectorAll('[data-cancel]').forEach((button) => button.addEventListener('click', cancel));
  dialog.addEventListener('change', updateChoice);
  confirm.addEventListener('click', () => {
    if (pending || confirm.disabled) return;
    pending = true;
    confirm.disabled = true;
    ipcRenderer.send('ent:panel-action', selected(), prestart.checked);
  });
  ipcRenderer.on('ent:panel', (_event, view) => {
    document.body.classList.toggle('solid', view.solid === true);
    loading.hidden = view.kind !== 'loading';
    if (view.kind === 'mode') {
      current = view;
      pending = false;
      prestart.checked = view.retryPrestart ?? view.prestart;
      for (const radio of radios) {
        radio.checked = radio.value === (view.retry || current.mode);
        radio.closest('label').querySelector('small').hidden = radio.value !== current.mode;
      }
      updateChoice();
      showStatus(view.status);
      error.hidden = !view.error;
      error.textContent = view.error || '';
      if (!dialog.open) dialog.showModal();
      radios.find((radio) => radio.checked)?.focus();
    } else {
      if (dialog.open) dialog.close();
      document.querySelector('#stage').textContent = view.title || '';
      document.querySelector('#detail').textContent = view.detail || '';
    }
  });
});
