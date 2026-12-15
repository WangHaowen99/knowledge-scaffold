"""Seed a new, isolated enterprise deployment via the native administration APIs."""

import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener


IDENTITY = "http://identity:8770/v1"
MANAGER = "http://manager:8765/api/v1"
GROUP = "workswarm"
INSTANCE = "/instances/workswarm"


class Admin:
    def __init__(self):
        self.client = build_opener(ProxyHandler({}))
        self.headers = {}

    def call(self, path, body=None, *, identity=False):
        form = path.startswith("/auth/token")
        url = (IDENTITY if identity else MANAGER) + path
        headers = dict(self.headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
            data = (urlencode(body) if form else json.dumps(body)).encode()
        request = Request(url, data=data, headers=headers)
        with self.client.open(request, timeout=25) as response:
            result = json.load(response)
        if not identity and result.get("code") not in (None, 0, 200, "success"):
            raise ValueError(f"Manager rejected {path}")
        return result.get("data", result)

    def login(self, password):
        deadline = time.monotonic() + 120
        while True:
            try:
                reply = self.call("/auth/token?surface=manager", {"username": "admin", "password": password}, identity=True)
                self.headers["Authorization"] = "Bearer " + reply["access_token"]
                self.call("/instances/")
                return
            except HTTPError as exc:
                if exc.code < 500 or time.monotonic() >= deadline:
                    raise
            except URLError:
                if time.monotonic() >= deadline:
                    raise

            time.sleep(2)

    def ensure(self, path, body, key="template_name", *, identity=False):
        result = self.call(path, identity=identity)
        items = result if isinstance(result, list) else result.get("items", [])
        for item in items:
            if item.get(key) == body[key]:
                return item
        return self.call(path, body, identity=identity)


def templates(admin, model):
    model_id = admin.ensure("/model-templates", {
        "template_name": "WorkSwarm 默认模型", "model_type": ["default"],
        "api_base": model["base"], "api_key": model["key"], "model_id": model["name"],
        "model_provider": "OpenAI", "enabled": True, "verify_ssl": True,
    })["template_id"]
    agent = admin.ensure("/agent-templates/", {
        "template_name": "WorkSwarm 通用助手", "template_ref": {"default_model": [model_id]},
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


def install(admin, model):
    admin.login(model["password"])
    admin.ensure("/orgs/", {"group_id": GROUP, "display_name": "WorkSwarm"}, "group_id", identity=True)
    admin.call(f"/orgs/{GROUP}/members", {"user_ids": ["admin", "user1"]}, identity=True)
    agent, runtime = templates(admin, model)
    admin.ensure("/instances/", {
        "cluster_id": "workswarm", "cluster_name": "WorkSwarm", "gateway_host": "http://gateway:19000",
        "runtime_host": "http://runtime-disabled:8080", "namespace": "default",
    }, "cluster_id")
    if model["phase"] == "grant":
        grant_resources(admin, agent, runtime)


def grant_resources(admin, agent, runtime):
    for kind, field, ids in (("users", "user_ids", ["admin", "user1"]), ("orgs", "group_ids", [GROUP])):
        path = f"{INSTANCE}/{kind}"
        existing = admin.call(path)[field]
        missing = [item for item in ids if item not in existing]
        if missing:
            admin.call(path, {"ids": missing})
    for kind, ref in (("service", runtime), ("agent", agent)):
        admin.ensure(f"{INSTANCE}/{kind}-resources", {
            "ref_template_id": ref, "resource_id": f"compose-{kind}", "resource_name": f"WorkSwarm {kind}",
            "match_exprs": [['user_id in ("user1", "admin")']],
        }, "resource_id")


if __name__ == "__main__":
    try:
        install(Admin(), json.load(sys.stdin))
    except HTTPError as error:
        sys.exit(f"Enterprise initialization: {error.url.split('?')[0]} returned HTTP {error.code}")
    except (KeyError, ValueError, URLError) as error:
        sys.exit(f"Enterprise initialization failed: {type(error).__name__}")
