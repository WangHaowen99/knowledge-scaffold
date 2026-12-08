# onto-harness

openJiuwen HarnessProtocol 1.0 providers for kb-suite's ontology agents. Swarm runs them as third-party experts in the main conversation (expert packages in `swarm-onto-plugin/experts`); they only translate between the harness protocol and onto-hub runs (contract `contracts/ontology-agent/v1`). The agents themselves run behind onto-hub.

| provider (entry point) | wheel | onto-hub `agent` |
|---|---|---|
| `kb-modeling` | `kb-modeling-harness` | `modeling` |
| `kb-consumer` | `kb-consumer-harness` | `consumer` |

One code base (`onto_harness/`), two wheels: `packaging/kb-modeling` and `packaging/kb-consumer` each declare exactly one entry point, because a Swarm custom agent has one. Build one by copying `onto_harness/` next to its `pyproject.toml` (`Dockerfile.dev` does this) and `pip install --no-deps` it. The `pyproject.toml` at the root is for development and tests only.

## A turn

1. With Swarm's trust layer on, the host puts `SWARM_TRUST_TICKET` in the start context's `env`; the provider exchanges it at `POST <SWARM_TRUST_URL>/trust/v1/token` for `aud=onto-hub`, `actor=agent:<provider>`, `scope=onto:read onto:write data:read kb:read ks:act`, `session=<Swarm session>`. Refused: the turn fails (`TRUST_REFUSED`), no run is created. Trust off: no token.
2. `POST /v1/runs` `{session_id: <Swarm session>, agent, message: {text, message_id}, turn, instructions?}`. `text` is what the user typed (the `content` of the JSON envelope Swarm sends). `instructions` is the start context's system prompt (the expert's persona prompt sections), cut to 8000 characters.
3. `GET /v1/runs/{id}/events` (SSE). When the stream drops before `finished`, it reopens with `?after=<last seq>` (up to `reconnect_max_attempts`, with a fresh token).

| run event | to the host | Swarm shows it as |
|---|---|---|
| `output.delta` | answer text delta (`kb-card` code blocks stay in the text) | the reply; the plugin renders the cards |
| `todo` | `todo` item, whole list; the result (or 等你确认) follows the title | right panel 进度 |
| `reference` | `reference` item, whole list | right panel 参考信息 |
| `artifact` | the linked package version downloaded into the session's working directory, then a `file` item | right panel 产物 (`chat.file`) |
| `usage` | usage delta | — |
| `finished` | the turn's result (`completed` / `failed` / `cancelled`) | — |
| others (`state` …) | `ProviderEvent("onto-hub", …)` | — |

`todo` / `reference` / `file` items reach Swarm through the agent-core patches in `deploy/compose/swarm/patches/agent-core/` and the Swarm patch `0006-external-harness-panel.patch`.

RSI evaluation: when the start context's `metadata` has an `rsi` key (a case Swarm's RSI starts), the provider first writes `metadata.session_context` (`{package: {id, version, mode: "locked"}, kbs?, connectors?}`) to `PUT /v1/sessions/{host_session_id}/context` with `agent` set, then creates the run as usual; the candidate prompt arrives as the system prompt and goes out as `instructions`.

Steering (text added while a run goes on) is `POST /v1/runs/{id}/steer`; interrupting is `POST /v1/runs/{id}/cancel`. A run must not go on where nobody sees it: the provider also cancels it when the turn ends without the run's `finished` (the stream stayed lost after the reconnects) and when the harness stops while it is still going.

Artifacts: only links on onto-hub's own origin are fetched (the request carries the service key), at most `max_file_bytes` (64 MB), written under a temporary name and renamed. Without a working directory, or when the download fails, the turn goes on without the file.

## Configuration

The expert manifest's `runtime.config` is normally `{}`; everything comes from the environment, first the `env` the host hands over, then the process.

| variable | |
|---|---|
| `ONTOHUB_URL` | onto-hub base URL (required) |
| `ONTOHUB_AGENT_KEY` | onto-hub service key with `read,write` (required; the variable name can be changed with config `agent_key_env`) |
| `SWARM_TRUST_URL` | Swarm's web port inside its container, default `http://127.0.0.1:$FRONTEND_PORT` |

Config keys (all optional): `hub_url`, `agent_key_env`, `trust_url`, `connect_timeout_s`, `read_idle_timeout_s`, `reconnect_max_attempts`, `reconnect_backoff_s`, `abort_wait_s`, `max_instructions_chars`, `max_file_bytes`, `cwd`. Unknown keys are rejected. `model_config` returns `{}`: the model is set in onto-hub's shared settings.

## Tests

```bash
cd kb-suite/harness/onto-harness && python -m pytest -q tests
```

The tests need openjiuwen (the version Swarm pins) and httpx; `tests/fake_hub.py` is a fake onto-hub. It also runs as a server for a manual check against a running Swarm: `python tests/fake_hub.py --port 8790`, then point `ONTOHUB_URL` at it; `GET /_records` shows what the provider sent.

## 部署要点

- Swarm 镜像（`Dockerfile.dev`）把两个 provider pip 装进去；构建要多两个上下文：`--build-context onto-harness=kb-suite/harness/onto-harness`、`--build-context swarm-onto-plugin=kb-suite/swarm-onto-plugin`。
- swarm 容器的环境变量：`ONTOHUB_URL`、`ONTOHUB_AGENT_KEY`（provider 用）、`ONTOHUB_PLUGIN_KEY`（系统插件包和插件后端用）、`JIUWENSWARM_EXTERNAL_HARNESS_PROVIDERS=kb-modeling,kb-consumer,deepanalyze`（没有它三个专家装不上）。可信层打开时 `SWARM_TRUST_URL` 默认即可。
