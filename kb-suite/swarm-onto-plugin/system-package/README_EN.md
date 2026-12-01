# Ontology agents

Manages kb-suite's third-party agents under Settings › Agents, and hands the knowledge bases and package picked for a session to the native Jiuwen agent.

## Features

- "Third-party agents": the agents onto-hub registers (modeling, consumer ...), with description, version and an on/off switch.
- "Shared settings": the model, knowledge, data sources and sandbox those agents share, read from onto-hub.
- Native Jiuwen sessions can use the knowledge bases and package picked in the composer.

## How it works

- Mounting the two settings items raises `ui.ready`; the plugin reads `GET /v1/agents` and `GET /v1/shared-settings` from onto-hub and draws them with `ops.ui.render`. A switch raises `ui.change`; the plugin calls `PUT /v1/agents/{id}` and redraws.
- Before every user message `prompt.context` is raised; the plugin reads `GET /v1/sessions/{id}/context` and, when knowledge bases or a package are picked, adds a context block named `kbOntoContext`. When it cannot read them it adds nothing and the message goes out as usual.
- Calls to onto-hub carry `ONTOHUB_PLUGIN_KEY`; with Swarm's trust layer on, also a delegation token for `plugin:kb-onto`.

## Benefits

Swarm's settings page and message sending stay unchanged: the settings use the system plugin settings slot and the context uses `prompt.context`, so both kinds of agents read the same session choice.
