# Ontology agents

Manages kb-suite's third-party agents under Settings › Agents, and hands the knowledge bases and package picked for a session to the native Jiuwen agent.

## Features

- The bundled application plugin renders three agent rows and four shared settings rows. Standalone DeepAnalyze remains configurable without onto-hub.
- Model names and versions come from local configuration and packages; knowledge counts come from kb-gateway. Ontology and data services are queried only when enabled. Unavailable sources do not replace the entire interface with an error.
- Agent switches use the host expert lifecycle and persist at instance scope. Provisioning respects disabled switches; enabling restores the image's package if necessary.
- The model row manages Swarm's default model. Standalone engine models remain deployment settings, and the sandbox row reports its deployment state.
- Native Jiuwen sessions can use the knowledge bases and package picked in the composer.

## How it works

- Since 0.1.1 this system package no longer registers settings UI. The bundled plugin uses `plugin.kb_onto.settings` and `plugin.kb_onto.agent_toggle` instead.
- Before every user message `prompt.context` is raised. Native knowledge selections come from kb-gateway at `GET /v1/sessions/{id}/knowledge-context`; modeling and consumer contexts retain onto-hub's original context, packages and version locks. Native legacy sessions fall back to onto-hub only when the independent context does not exist. A saved empty selection stays empty. The resulting context block remains `kbOntoContext`.
- Calls to onto-hub carry `ONTOHUB_PLUGIN_KEY`; with Swarm's trust layer on, also a delegation token for `plugin:kb-onto`.

## Benefits

Settings use the host application plugin outlet; this system package retains `prompt.context`. Native knowledge selections work without onto-hub, using `KBONTO_KBGW_URL` (fallback `KB_SERVICE_URL`) and `KBONTO_KBGW_KEY` (fallback `KBS_MCP_KEY`). Delegation uses the host session, `kb-gateway` audience and `kb:read` scope. Read failures leave ordinary messages usable.
