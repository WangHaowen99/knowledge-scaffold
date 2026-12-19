"""Seed a new, isolated enterprise deployment via the native administration APIs."""

import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


# Each phase runs via compose exec in the container serving that API.
IDENTITY = "http://127.0.0.1:8770/v1/"
MANAGER = "http://127.0.0.1:8765/api/v1/"
GROUP = "workswarm"
INSTANCE = "/instances/workswarm"
AGENT_TEMPLATE = "WorkSwarm 通用助手"
# skills.example.org is the managed SkillHub edge's alias on its private link network.
HUB_HOST = "skills.example.org"
SKILL_SOURCE_ID = "corp-skills"
SKILL_SOURCE = {
    "template_name": "企业技能广场", "description": "内置私有技能广场", "kind": "skill", "enabled": True,
    "source_entry": {
        "source_id": SKILL_SOURCE_ID, "provider_type": "swarmskillhub", "enabled": True,
        "endpoint_ref": f"https://{HUB_HOST}",
        "capabilities": ["search", "check_updates", "get_artifact"],
        "download_policy": {"allowed_hosts": [HUB_HOST]},
        "options": {"display_name": "企业技能广场"},
    },
}
# Reusing the built-in Hub source ID replaces the public connector catalog instead of listing both.
CONNECTOR_SOURCE_ID = "openjiuwen-hub"
CONNECTOR_SOURCE = {
    "template_name": "企业连接器广场", "description": "内置私有技能广场的连接器目录", "kind": "connector",
    "enabled": True,
    "source_entry": {
        "source_id": CONNECTOR_SOURCE_ID, "provider_type": "openjiuwen-hub", "enabled": True, "priority": 100,
        "endpoint_ref": f"https://{HUB_HOST}",
        "capabilities": ["search", "get_detail", "get_artifact", "check_updates"],
        "download_policy": {"allowed_hosts": [HUB_HOST]},
        "options": {"display_name": "企业连接器广场"},
    },
}
HUB_SOURCES = {"skill": SKILL_SOURCE, "connector": CONNECTOR_SOURCE}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Admin:
    def __init__(self, base):
        self.base = base
        self.client = build_opener(ProxyHandler({}), NoRedirect())
        self.headers = {}

    def call(self, path, body=None, method=None):
        form = path.startswith("/auth/token")
        url = urljoin(self.base, path.lstrip("/"))
        if not url.startswith(self.base):
            raise ValueError("Unexpected administration endpoint")
        headers = dict(self.headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
            data = (urlencode(body) if form else json.dumps(body)).encode()
        request = Request(url, data=data, headers=headers, method=method)
        with self.client.open(request, timeout=25) as response:
            result = json.load(response)
        if self.base == MANAGER and result.get("code") not in (None, 0, 200, "success"):
            raise ValueError(f"Manager rejected {path}")
        return result.get("data", result)

    def wait_for(self, path, body=None):
        deadline = time.monotonic() + 120
        while True:
            try:
                return self.call(path, body)
            except HTTPError as exc:
                if exc.code < 500 or time.monotonic() >= deadline:
                    raise
            except URLError:
                if time.monotonic() >= deadline:
                    raise

            time.sleep(2)

    def ensure(self, path, body, key="template_name"):
        result = self.call(path)
        items = result if isinstance(result, list) else result.get("items", [])
        for item in items:
            if item.get(key) == body[key]:
                return item
        return self.call(path, body)


def templates(admin, model):
    model_id = admin.ensure("/model-templates", {
        "template_name": "WorkSwarm 默认模型", "model_type": ["default"],
        "api_base": model["base"], "api_key": model["key"], "model_id": model["name"],
        "model_provider": "OpenAI", "enabled": True, "verify_ssl": True,
    })["template_id"]
    agent = admin.ensure("/agent-templates/", {
        "template_name": AGENT_TEMPLATE, "template_ref": {"default_model": [model_id]},
    })["template_id"]
    admin.ensure("/container-templates", {
        "template_name": "Compose AgentServer", "container_id": "compose-agentserver", "name": "agent",
        "image": model["image"], "ports": [{"name": "sse", "containerPort": 8766},
                                          {"name": "http", "containerPort": 8766}],
        "command": ["jiuwenswarm-agentserver"],
    })
    runtime = admin.ensure("/service-config-templates", {
        "template_name": "WorkSwarm Compose", "description": "单实例直连",
        "main_container_id": "compose-agentserver", "sse_path": "/sse",
    })["template_id"]
    admin.ensure("/agent-definitions/", {
        "agent_name": "WorkSwarm 企业助手", "agent_config_template_id": agent, "runtime_template_id": runtime,
    }, "agent_name")
    return agent, runtime


def initialize_identity(password, group=GROUP, local_user=True):
    admin = Admin(IDENTITY)
    reply = admin.wait_for("/auth/token?surface=manager", {"username": "admin", "password": password})
    token = reply.get("access_token")
    if not token:
        raise ValueError("Identity did not return an access token")
    admin.headers["Authorization"] = "Bearer " + token
    admin.ensure("/orgs/", {"group_id": group, "display_name": "WorkSwarm"}, "group_id")
    admin.call(f"/orgs/{group}/members", {"user_ids": ["admin", "user1"] if local_user else ["admin"]})
    return token


def install(model):
    admin = Admin(MANAGER)
    admin.headers["Authorization"] = "Bearer " + model["access_token"]
    admin.wait_for("/instances/")
    agent, runtime = templates(admin, model)
    admin.ensure("/instances/", {
        "cluster_id": "workswarm", "cluster_name": "WorkSwarm", "gateway_host": model["gateway"],
        "runtime_host": "https://runtime-disabled.invalid", "namespace": "default",
    }, "cluster_id")
    if model["phase"] == "grant":
        grant_resources(admin, agent, runtime, model.get("organization_id", GROUP), model.get("local_user", True))


def grant_resources(admin, agent, runtime, group=GROUP, local_user=True):
    grants = [("orgs", "group_ids", [group])]
    if local_user:
        grants.insert(0, ("users", "user_ids", ["admin", "user1"]))
    for kind, field, ids in grants:
        path = f"{INSTANCE}/{kind}"
        existing = admin.call(path)[field]
        missing = [item for item in ids if item not in existing]
        if missing:
            admin.call(path, {"ids": missing})
    for kind, ref in (("service", runtime), ("agent", agent)):
        rules = [f'group_id in ({json.dumps(group)})']
        if local_user:
            rules.insert(0, 'user_id in ("user1", "admin")')
        admin.ensure(f"{INSTANCE}/{kind}-resources", {
            "ref_template_id": ref, "resource_id": f"compose-{kind}", "resource_name": f"WorkSwarm {kind}",
            "match_exprs": [rules],
        }, "resource_id")


def items_of(result):
    return result if isinstance(result, list) else result.get("items", [])


def managed_source(admin, template):
    kind, source_id = template["kind"], template["source_entry"]["source_id"]
    query = urlencode({"kind": kind, "search": source_id, "page_size": 200})
    for item in items_of(admin.call(f"/source-config-templates?{query}")):
        same_kind = item.get("kind", kind) == kind
        if same_kind and (item.get("source_entry") or {}).get("source_id") == source_id:
            return item
    return admin.call("/source-config-templates", template)


def connect_hub_sources(admin, kinds=tuple(HUB_SOURCES)):
    """Bind the managed SkillHub catalogs to the default assistant, keeping other references."""
    admin.wait_for("/instances/")
    query = urlencode({"search": AGENT_TEMPLATE, "page_size": 200})
    agents = [item for item in items_of(admin.call(f"/agent-templates/?{query}"))
              if item.get("template_name") == AGENT_TEMPLATE]
    if not agents:
        raise ValueError("Default agent template is missing")
    sources = [managed_source(admin, HUB_SOURCES[kind])["template_id"] for kind in kinds]
    path = f"/agent-templates/{agents[0]['template_id']}"
    refs = dict(admin.call(path).get("template_ref") or {})
    selected = list(refs.get("source_config") or [])
    missing = [source for source in sources if source not in selected]
    if missing:
        refs["source_config"] = [*selected, *missing]
        admin.call(path, {"template_ref": refs}, method="PATCH")


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        if payload.get("phase") == "identity":
            # Private pipe captured by the launcher, never the user's terminal.
            token = initialize_identity(payload["password"], payload.get("organization_id", GROUP),
                                        payload.get("local_user", True))
            json.dump(token, sys.stdout)
        elif payload.get("phase") == "sources":
            manager = Admin(MANAGER)
            manager.headers["Authorization"] = "Bearer " + payload["access_token"]
            connect_hub_sources(manager, payload["kinds"])
        else:
            install(payload)
    except HTTPError as error:
        sys.exit(f"Enterprise initialization: {error.url.split('?')[0]} returned HTTP {error.code}")
    except (KeyError, ValueError, URLError) as error:
        sys.exit(f"Enterprise initialization failed: {type(error).__name__}")
