// kb-onto, the bundled part (Swarm compiles jiuwenswarm/extensions/*/frontend/index.tsx into its web bundle).
// What each export plugs into is in the plan's interfaces §3; the left-hand 本体包 page is the iframe app
// declared by the backend (extension.py).
import './styles.css';
import { KbCardBlock } from './cards/KbCard';
import { ConnectorTab } from './connector/ConnectorTab';
import { deploymentBeforeFirstMessage, DeploymentChips, DeploymentToolbar } from './composer/deployment';
import { hideFor } from './composer/Toolbar';
import { CONNECTOR_TAB_KEY } from './navigate';
import { PluginRuntime } from './runtime';
import { sessionIcon, Switcher, welcomeFor } from './switcher/Switcher';
export { AgentSettings as applicationPluginAgentSettings } from './AgentSettings';

export const applicationPluginId = 'kb-onto';

/** between the welcome title and the composer: the agent switcher */
export const applicationPluginTaskInputAbove = Switcher;

/** left of the composer toolbar: 知识库 (every agent), 本体包 (modeling, consumer) and their pickers */
export const applicationPluginTaskInputToolbar = DeploymentToolbar;

/** above the input inside the composer: the chosen items (rendered in the toolbar when Swarm has no such outlet) */
export const applicationPluginTaskInputChips = DeploymentChips;

export const applicationPluginTaskInputHide = hideFor;

/** picks made before the conversation existed are stored as it is created, before its first message */
export const applicationPluginBeforeFirstMessage = deploymentBeforeFirstMessage;

export const applicationPluginTaskWelcome = welcomeFor;

/** ```kb-card blocks in the agents' answers */
export const applicationPluginCodeBlocks = { 'kb-card': KbCardBlock };

export const applicationPluginConnectorTabs = [{ key: CONNECTOR_TAB_KEY, label: '数据源', Component: ConnectorTab }];

export const applicationPluginSessionIcon = sessionIcon;

/** always mounted: the evidence drawer and page switches asked by the plugin's frames */
export const applicationPluginTaskRuntime = PluginRuntime;
