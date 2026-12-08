# deepanalyze-harness

openJiuwen HarnessProtocol 1.0 provider for a remote DeepAnalyze-Java (DA) engine. Deployment, configuration and the 知识求索 page: `deploy/compose/README.md`.

## Items

Besides `tool` and `step`, the provider emits three item types. Their `data` already has the shape of the JiuwenSwarm event that shows them, so an io_adapter only has to copy fields. The DA events they come from are still forwarded as `ProviderEvent("deepanalyze", ...)` (the 知识求索 page reads those).

| item_type | item_id | kind | DA source |
|---|---|---|---|
| `todo` | `{taskId}:todo` | UPDATED, whole list each time | `todo_update` |
| `subagent` | `{taskId}:sub:{subagent_id}` | STARTED → UPDATED (activity) → COMPLETED | `workflow_event` (workflow runs and delegated tasks) |
| `file` | `{tool item id}:file` | COMPLETED | `tool_result` of `push_file` |

### io_adapter mapping (upstream drafts)

`_project_item` in agent-core's `openjiuwen/harness_providers/io_adapter.py` keeps only `tool` today. The upstream drafts project the other three:

| item | OutputSchema `type` | `payload` | Swarm event |
|---|---|---|---|
| `todo` | `todo.updated` | `{"todos": [...]}` | `todo.updated` |
| `subagent` without `activity` | `subagent_updated` | `{"subagent_updated": {..., "parent_session_id": S}}` | `chat.subtask_update` |
| `subagent` with `activity` | `subagent_activity` | `{"subagent_activity": {..., "parent_session_id": S}}` | `chat.subagent_activity` |
| `file` (COMPLETED) | `file.delivered` | `{path, name, size, mime_type, item_id}` | `chat.file`, built by Swarm |

- `S` is `HarnessContext.host_session_id`, which the adapter already has; it overrides whatever the provider sent. The activity form needs it too (`SubagentActivity.to_dict()` has no such key).
- A file is not sent as `chat.file` directly: Swarm's single-agent parser has no branch for it and the team stream would show a card without a link. Swarm checks the path again (inside the harness workspace, a regular file), reads size and type itself and calls `build_file_download_info` (`user_id` by keyword: the fourth positional parameter is `expires_in`).
- Item data is rebuilt from known keys; text is cut at 2000 characters, a todo list at 200 entries; a file path must resolve inside the start context's `cwd`.
- Known limits: todos and files from an external harness do not survive a page reload in Swarm's native chat; token usage is not projected.

### Field shapes

**todo** has the same shape as Swarm's `format_todos_for_frontend`:

```json
{"todos": [{"id": "t1", "content": "收集数据", "activeForm": "收集数据", "status": "pending"}]}
```

- `status` is one of `pending`, `in_progress`, `completed` or `cancelled`.
- DA renders the list as text lines (`⬜ [id] 内容 (pending)`), which the provider parses. A list of objects is accepted too.
- DA leaves cancelled items out, so `cancelled` never comes from DA today.
- DA has no `activeForm`, so it is filled with `content`.

**subagent**, roster form (STARTED, COMPLETED), has the keys of agent-core's `build_subagent_updated_payload` except `parent_session_id`. One subagent per workflow member:

| field | value |
|---|---|
| `subagent_id`, `sub_session_id` | `da-{workflowId}-{agentId}`; characters other than `[A-Za-z0-9_-]` become `_` |
| `subagent_type` | the run's `mode` from `workflow_start` (`council`, `pipeline`, ...); `deepanalyze` if the start was not seen |
| `display_name` / `role` / `task_description` | `agentId` / `role` / `task` of `workflow_agent_start` |
| `status` | `running`, then `closed` (agent-core's own sub-agents end a turn as `idle` with `turn_outcome`; Swarm renders both) |
| `turn_outcome` = `closed_reason` | `completed`, `failed` or `cancelled`: from `workflow_agent_complete.status`; for members still open, from `workflow_complete.status` |
| `error` | `{"code": "DA_MEMBER_FAILED", "message": ...}` when failed, else null |
| `created_at`, `updated_at`, `closed_at` | ms since epoch, taken when the event arrives |
| `revision` | +1 on every roster event |
| `lifecycle`, `can_send_input`, `needs_resume` | `live` → `closed`, false, false (a member runs once and takes no input) |

**subagent**, activity form (UPDATED), is `{"subagent_id": ..., "activity": {...}}`. `activity` has the keys of agent-core's `SubagentActivity.to_dict()` except `parent_session_id`:

| DA member event | `kind` | `summary` | other fields |
|---|---|---|---|
| `workflow_agent_tool_call` | `tool_call` | `tool({...args})` | `tool_name`, and `tool_call_id` (DA's `callId`, else `{subagent_id}-{seq}`) |
| `workflow_agent_tool_result` | `tool_result` | the output | `tool_name`, `ok` (false when status is error or failed), and `tool_call_id` matched by DA's `seq` |
| `workflow_agent_chunk` | `thinking` | the text | |

- Every activity also has `task_id` (equal to `subagent_id`), `seq` (counts 1, 2, ... per member and is assigned by the provider), `at_ms` and `phase_id` = 0.
- `summary` is at most 2000 characters.

When a delegated run continues into the next turn, DA replays `workflow_start` and every member's start. A replayed start of a finished member is ignored. A member that is still open gets STARTED again in the new turn, with the same `created_at`.

**file**: `{"path", "name", "size", "mime_type", "title"}`, one `chat.file` entry.

- The provider fetches `downloadUrl` from DA (`GET /api/sessions/{sessionId}/output/{fileName}`, served by DA patch `0004`) into the working directory and points `path` there.
  - The working directory is the start context's `cwd`, else the `cwd` provider config key.
  - Only URLs on the engine's own origin are fetched, because the client carries the engine secret.
  - Nothing is overwritten. A taken name becomes `name (1).ext`; a file with the same bytes is reused.
  - Files over `max_file_bytes` (default 100 MB) are not fetched.
- `mime_type` comes from DA's `mimeType`, else from the response, else from the extension.
- Fail soft: with no working directory, a 404 (a DA image without patch `0004`), another origin, a network error or an oversize file, the provider logs a warning and emits no `file` item. The `tool` item and the turn are unaffected.

## Which knowledge bases a turn searches

In order: `kb_ids` in the turn's metadata; knowledge bases picked under the composer for this Swarm session; `kb_ids` from the start context or config; every knowledge base in the catalog. A folder pick narrows to its knowledge base only. Picks are read before each turn from kb-gateway at `GET /v1/sessions/<host session id>/knowledge-context`, using `kb_catalog_key_env` (default `KBS_MCP_KEY`) and a delegation token for `audience=kb-gateway`, `scope=kb:read`, scoped to the host session. `kb_gateway_url` comes from explicit config or `DA_KB_GATEWAY_URL` (the compatible Loop Forest provider uses `LF_KB_GATEWAY_URL`), otherwise from the catalog URL without `/v1/kbs`.

If no gateway URL is available or the context returns 404, older sessions can read the legacy onto-hub context with `hub_url` / `hub_key_env`. A saved empty selection returns 200 and never revives the legacy choice. A context read failure keeps the remaining source precedence; ontology agent execution and package state are unchanged.

## Who a turn runs for (Swarm trust)

DA-java sends its own service key and its session id on knowledge-tool calls; it cannot forward a user's token. With Swarm's trust mode on (contract `contracts/swarm-trust/v1`), the provider ties each turn to a user before DA runs (`trust.py`):

1. It asks Swarm (`POST <trust_url>/trust/v1/token`) for a delegation token: `audience=kb-gateway`, `actor=agent:<card name>`, `scope=kb:read`, `session=<DA session id>`. It presents `trust_principal` (the principal token a plugin host such as 知识求索 passes) or the ticket an openJiuwen team puts in the member's `env` as `SWARM_TRUST_TICKET`. The ticket is read from that mapping only, never from the process environment.
2. Without a `kb_ids` scope, the catalog (`kb_catalog_url`) is read with that token, so "every knowledge base" is every one the user may read.
3. It binds DA's session id at kb-gateway (`PUT /v1/trust/sessions/<id>`, with the `kb_catalog_key_env` key and the token), both as `<tenant>:<prefix><host id>` and without the tenant part. kb-gateway then answers that session's tool calls for this user only.

| Key | Default | |
|---|---|---|
| `trust_principal` | — | principal token from a plugin host; not shown in `repr` |
| `trust_ticket` | `env["SWARM_TRUST_TICKET"]` | a team member's ticket; not shown in `repr` |
| `trust_url` | `env["SWARM_TRUST_URL"]`, `$SWARM_TRUST_URL`, `http://127.0.0.1:$FRONTEND_PORT` | Swarm's web port inside its container |
| `kb_gateway_url` | engine `KB_GATEWAY_URL` variable, then `kb_catalog_url` without `/v1/kbs` | session binding and independent composer picks |

Without a principal or ticket nothing of this happens. A Swarm without the token endpoint (404) also leaves the turn as before. Any other refusal by Swarm or the gateway fails the turn with `TRUST_REFUSED` before DA runs.

## Tests

In the Swarm image, which has openjiuwen installed:

```bash
docker run --rm --entrypoint sh -v "$PWD/harness/da-harness:/src:ro" -e PYTHONPATH=/src kb-suite/swarm:dev -c \
  "pip install -q pytest pytest-asyncio && cd /tmp && python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto /src/tests"
```

`e2e/run_contract.sh` runs agent-core's harness contract suite against a live DA.
