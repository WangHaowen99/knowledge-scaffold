'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { createHash } = require('node:crypto');
const yaml = require('js-yaml');

const prepare = promisify(execFile);
const PRIMARY_MODEL_ID = 'mdl_default_primary';
const MODEL_NAME = 'enterprise-default';
const DESKTOP_MODEL_ID = /^mdl_desktop_[0-9a-f]{64}$/;

// 0.2.10 sends model_name and alias but no template ID in models.list.
// Use the same stable identifier as the desktop Web proxy, independent of order.
function desktopChoices(models) {
  return models.filter((model) => model.model_name).map((model) => ({
    ...model,
    model_id: 'mdl_desktop_' + createHash('sha256')
      .update(model.model_name.trim() + '\0' + (model.alias || '')).digest('hex'),
  }));
}

function isDesktopModelId(id) {
  return typeof id === 'string' && DESKTOP_MODEL_ID.test(id);
}

// Cloud expert sessions (e.g. DeepAnalyze) run on the central enterprise server,
// which validates model_selection against native model_id/template_id/model_name.
// Never leak the synthetic desktop proxy ID to cloud RPCs.
function restoreCloudModelParams(params, choiceMap) {
  const selection = params.model_selection;
  if (!selection || selection.type !== 'model' || !isDesktopModelId(selection.id)) {
    return { ok: true, params };
  }
  const entry = choiceMap.get(selection.id);
  if (!entry) return { ok: false, params };
  const next = { ...params };
  if (entry.remoteModelId) {
    next.model_selection = { ...selection, id: entry.remoteModelId };
  } else {
    delete next.model_selection;
    if (!next.model_name) next.model_name = entry.modelName;
  }
  return { ok: true, params: next };
}

function proxyClient(modelName) {
  return {
    api_base: '${WORKSWARM_ENTERPRISE_API_BASE}',
    api_key: '${WORKSWARM_ENTERPRISE_API_KEY}',
    model_name: modelName,
    client_provider: 'OpenAI',
    endpoint_profile: 'openai',
  };
}

// Register only managed proxy entries. Never copy a remote endpoint or key.
async function registerChoice(local, id) {
  const reply = await local('models.upsert', { model: {
    model_id: id, is_default: false, model_client_config: proxyClient(id),
  } });
  if (!reply.ok || reply.payload?.success === false) throw new Error('Model unavailable');
}

function configurePrimary(config, original) {
  const current = yaml.load(config);
  const factory = yaml.load(original);
  const template = factory.models.defaults.find((item) => item.model_id === PRIMARY_MODEL_ID);
  if (!template) throw new Error('Unsupported bundled Agent model configuration');
  const primary = {
    ...template,
    model_client_config: {
      ...template.model_client_config,
      ...proxyClient(MODEL_NAME),
    },
  };
  current.models ??= {};
  const previous = current.models.defaults;
  // Saved sessions can reference a non-default model after the next launch.
  // Rebuild those proxies from IDs only. Web rechecks membership on every call.
  const saved = (Array.isArray(previous) ? previous : [])
    .filter((model) => /^mdl_desktop_[0-9a-f]{64}$/.test(model?.model_id))
    .map(({ model_id }) => ({ model_id, is_default: false, model_client_config: proxyClient(model_id) }));
  const models = [primary, ...saved];
  const needsModelUpdate = JSON.stringify(previous) !== JSON.stringify(models) || Boolean(current.models.default);
  const needsOfflineUpdate = current.updater?.enabled !== false ||
    current.context_engine?.tokenizer_offline !== true;
  if (!needsModelUpdate && !needsOfflineUpdate) return config;
  if (needsModelUpdate) {
    if (!current.desktop_previous_models && (previous || current.models.default)) {
      current.desktop_previous_models = { defaults: previous, default: current.models.default };
    }
    current.models.defaults = models;
    delete current.models.default;
  }
  current.updater = { ...(current.updater || {}), enabled: false };
  current.context_engine = { ...(current.context_engine || {}), tokenizer_offline: true };
  return yaml.dump(current, { lineWidth: -1, noRefs: true });
}

async function prepareEnterpriseModel({ executable, dataDir, env, sidecarPort, modelSecret, signal }) {
  const cwd = path.dirname(executable);
  const resources = path.join(cwd, '_internal', 'jiuwenswarm', 'resources');
  const profile = path.join(dataDir, 'config');
  await prepare(executable, ['--desktop-prepare-runtime-workspace'], { cwd, env, windowsHide: true, timeout: 45000, signal });
  const configPath = path.join(profile, 'config.yaml');
  const read = (file) => fs.readFileSync(file, 'utf8');
  const config = read(configPath);
  const updated = configurePrimary(config, read(path.join(resources, 'config.yaml')));
  if (updated !== config) {
    const temp = configPath + '.desktop-' + process.pid;
    try {
      fs.writeFileSync(temp, updated, { flag: 'wx', mode: 0o600 });
      fs.renameSync(temp, configPath);
    } finally {
      fs.rmSync(temp, { force: true });
    }
  }
  return {
    JIUWENSWARM_RUNTIME_WORKSPACE_READY: '1',
    WORKSWARM_ENTERPRISE_API_BASE: 'http://127.0.0.1:' + sidecarPort + '/desktop/v1',
    WORKSWARM_ENTERPRISE_API_KEY: modelSecret,
  };
}

module.exports = {
  configurePrimary, prepareEnterpriseModel, desktopChoices, registerChoice,
  isDesktopModelId, restoreCloudModelParams, PRIMARY_MODEL_ID,
};
