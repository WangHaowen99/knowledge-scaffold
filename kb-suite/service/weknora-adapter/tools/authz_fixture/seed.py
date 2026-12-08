import argparse
import secrets
import time
from collections import Counter

from common import (
    AGENTS,
    FIXTURE,
    KEYS,
    LIBRARIES,
    OBSERVED,
    OWNERS,
    USERS,
    API,
    FixtureError,
    emit,
    exclusive,
    fixture_for,
    one,
    private_read,
    private_write,
    rows,
    summary,
)


def name(logical):
    return f"authzfx-{logical.lower().replace('_', '-')}"


class Seed:
    def __init__(self, api, state):
        self.api = api
        self.state = state
        self.changes = Counter()
        self.sessions = {}

    def save(self):
        private_write(FIXTURE, self.state)

    def write(self, category, method, path, **kwargs):
        result = self.api.require(method, path, **kwargs)
        self.changes[category] += 1
        return result

    def account(self, logical):
        accounts = self.state["users"]
        if logical not in accounts:
            accounts[logical] = {
                "email": f"{name(logical)}@example.com",
                "password": "Aa1!" + secrets.token_urlsafe(20),
            }
            self.save()
        account = accounts[logical]
        body = {"email": account["email"], "password": account["password"]}
        status, login = self.api.call("POST", "/auth/login", data=body)
        if status == 401 and not account.get("id"):
            self.write("账号", "POST", "/auth/register", data={**body, "username": name(logical)})
            login = self.api.login(account)
        if not login.get("success") or not login.get("token"):
            raise FixtureError(f"{logical} 无法登录，停止写入")
        user = login["user"]
        if user["username"] != name(logical) or account.get("id", user["id"]) != user["id"]:
            raise FixtureError(f"{logical} 的登录身份与合成账号不一致")
        account.update(id=user["id"], home=user.get("tenant_id"))
        self.sessions[logical] = login
        self.save()

    def auth(self, logical, space=None):
        auth = {"token": self.sessions[logical]["token"]}
        if space is not None:
            auth["tenant"] = self.state["spaces"][space]
        return auth

    def owner(self, space):
        return self.auth(OWNERS[space], space)

    def workspace(self, space, owner):
        auth = self.auth(owner)
        label = name(space)
        saved = self.state["spaces"].get(space)
        memberships = self.sessions[owner].get("memberships") or []
        prior = one(memberships, "tenant_name", label)
        if prior:
            ident = prior["tenant_id"]
        elif saved:
            raise FixtureError(f"工作空间 {space} 的合成名称或成员关系已改变")
        elif self.state["users"][owner]["home"]:
            home = self.state["users"][owner]["home"]
            current = self.api.require("GET", "/tenants/current", **auth, tenant=home)
            if current["name"] != f"{name(owner)}'s Workspace":
                raise FixtureError(f"工作空间 {space} 的初始个人空间名称不符合预期")
            self.write("空间命名", "PATCH", "/tenants/current", **auth, tenant=home, data={"name": label})
            ident = home
        else:
            ident = self.write("工作空间", "POST", "/tenants", **auth, data={"name": label})["id"]
        if saved is not None and ident != saved:
            raise FixtureError(f"工作空间 {space} 的标识已改变")
        self.state["spaces"][space] = ident
        self.save()

    def member(self, logical, space, role, allow_change=False):
        path = f"/tenants/{self.state['spaces'][space]}/members"
        account = self.state["users"][logical]
        auth = self.owner(space)
        result = self.api.require("GET", path, **auth)
        existing = one(result["members"], "user_id", account["id"])
        if not existing:
            self.write("工作空间成员", "POST", path, **auth, data={"email": account["email"], "role": role})
        elif existing.get("status") != "active":
            raise FixtureError(f"{logical} 在 {space} 中的状态异常")
        elif existing["role"] != role and allow_change:
            self.write("角色调整", "PUT", f"{path}/{account['id']}", **auth, data={"role": role})
        elif existing["role"] != role:
            raise FixtureError(f"{logical} 在 {space} 中的角色与场景不符")

    def invite(self):
        account = self.state["users"]["u_invited"]
        auth = self.owner("L")
        base = f"/tenants/{self.state['spaces']['L']}"
        result = self.api.require("GET", f"{base}/members", **auth)
        member = one(result["members"], "user_id", account["id"])
        if member and member["status"] != "invited":
            raise FixtureError("受邀者已有成员权限，无法构建待接受邀请场景")
        if member:
            self.state["invitation"] = {"kind": "invited_member"}
        else:
            path = f"{base}/invitations"
            result = self.api.require("GET", path, **auth)
            invitation = one(result["invitations"], "invitee_user_id", account["id"])
            if invitation is None:
                invitation = self.write(
                    "待接受邀请", "POST", path, **auth, data={"email": account["email"], "role": "viewer"}
                )
            if invitation.get("status") != "pending" or invitation.get("role") != "viewer":
                raise FixtureError("公开 API 未产生待接受邀请，请核对自动接受邀请配置")
            self.state["invitation"] = {"kind": "pending_invitation", "id": invitation["id"]}
        self.save()

    def library(self, logical, creator):
        space = USERS[creator][0]
        auth = self.auth(creator, space)
        row = one(self.api.require("GET", "/knowledge-bases", **auth), "name", name(logical))
        saved = self.state["libraries"].get(logical)
        if saved is not None and (row is None or row["id"] != saved):
            raise FixtureError(f"库 {logical} 与本地状态不符")
        if row is None:
            row = self.write("知识库", "POST", "/knowledge-bases", **auth, data={"name": name(logical)})
        if row.get("creator_id") != self.state["users"][creator]["id"]:
            raise FixtureError(f"库 {logical} 的创建者与场景不符")
        self.state["libraries"][logical] = row["id"]
        self.save()

    def organization(self, logical):
        auth = self.owner("F")
        value = self.api.require("GET", "/organizations", **auth)
        row = one(value["organizations"], "name", name(logical))
        if row is None:
            row = self.write("共享空间", "POST", "/organizations", **auth, data={"name": name(logical)})
        if row.get("owner_tenant_id") != self.state["spaces"]["F"]:
            raise FixtureError(f"共享空间 {logical} 的归属不符")
        self.state["organizations"][logical] = row["id"]
        self.save()

    def org_members(self, org):
        path = f"/organizations/{self.state['organizations'][org]}"
        return path, rows(self.api.require("GET", f"{path}/members", **self.owner("F"))["members"])

    def org_member(self, org, space, role):
        path, members = self.org_members(org)
        ident = self.state["spaces"][space]
        member = one(members, "tenant_id", ident)
        if member is None:
            self.write(
                "共享空间成员", "POST", f"{path}/invite", **self.owner("F"), data={"tenant_id": ident, "role": role}
            )
        elif member["role"] != role:
            raise FixtureError(f"空间 {space} 在共享空间 {org} 中的角色与场景不符")

    def share(self, path, org, space, permission, category):
        auth = self.owner(space)
        org_id = self.state["organizations"][org]
        share = one(self.api.require("GET", path, **auth)["shares"], "organization_id", org_id)
        if share is None:
            share = self.write(
                category, "POST", path, **auth, data={"organization_id": org_id, "permission": permission}
            )
        self.state["shares"][f"{path.split('/')[1]}:{org}:{path.split('/')[2]}"] = share["id"]
        return share.get("permission")

    def lapsed(self):
        path, members = self.org_members("H")
        member = one(members, "tenant_id", self.state["spaces"]["L"])
        status = self.state.get("lapsed")
        if status == "left":
            if member:
                raise FixtureError("L 已重新进入 H，停止写入")
            return
        if status != "shared" or member:
            self.org_member("H", "L", "editor")
            self.share(f"/knowledge-bases/{self.state['libraries']['l_lapsed']}/shares", "H", "L", "viewer", "库共享")
            self.state["lapsed"] = "shared"
            self.save()
            self.write("退出共享空间", "POST", f"{path}/leave", **self.owner("L"))
        if one(self.org_members("H")[1], "tenant_id", self.state["spaces"]["L"]):
            raise FixtureError("未确认 L 已退出 H")
        self.state["lapsed"] = "left"
        self.save()

    def agent(self, logical):
        auth = self.owner("F")
        mode, libraries = AGENTS[logical]
        label = name("chat-model")
        model = one(self.api.require("GET", "/models", **auth), "name", label)
        if model is None:
            model = self.write(
                "合成模型",
                "POST",
                "/models",
                **auth,
                data={
                    "name": label,
                    "type": "KnowledgeQA",
                    "source": "remote",
                    "parameters": {
                        "base_url": "https://example.com/v1",
                        "provider": "generic",
                        "api_key": "your-api-key-here",
                    },
                },
            )
        self.state["model"] = model["id"]
        row = one(self.api.require("GET", "/agents", **auth), "name", name(logical))
        if row is None:
            row = self.write(
                "智能体",
                "POST",
                "/agents",
                **auth,
                data={
                    "name": name(logical),
                    "config": {
                        "agent_mode": "quick-answer",
                        "allowed_tools": [],
                        "model_id": model["id"],
                        "kb_selection_mode": mode,
                        "knowledge_bases": [self.state["libraries"][key] for key in libraries],
                    },
                },
            )
        if row["config"]["kb_selection_mode"] != mode:
            raise FixtureError(f"智能体 {logical} 的库选择模式与场景不符")
        self.state["agents"][logical] = row["id"]
        self.save()

    def hide_selected(self):
        ident = self.state["agents"]["aselected"]
        auth = self.owner("S")
        shares = rows(self.api.require("GET", "/shared-agents", **auth))
        selected = next((item for item in shares if item["agent"]["id"] == ident), None)
        if selected is None:
            raise FixtureError("S 的共享智能体列表缺少 selected")
        if not selected.get("disabled_by_me"):
            self.write(
                "隐藏共享智能体", "POST", "/shared-agents/disabled", **auth, data={"agent_id": ident, "disabled": True}
            )

    def key(self, logical):
        auth = self.owner("S")
        path = f"/tenants/{self.state['spaces']['S']}/api-keys"
        saved = self.state["keys"].get(logical)
        if saved and saved.get("unavailable"):
            saved = None
        active = rows(self.api.require("GET", path, **auth))
        label = name(logical)
        row = one(active, "id", saved["id"]) if saved else one(active, "name", label)
        scope = {"retrieve": "s_demo", "no-expiry": "s_demo"}.get(logical)
        if saved:
            if logical != "revoked" and (row is None or row["name"] != saved.get("name", label)):
                raise FixtureError(f"密钥 {logical} 与本地状态不符，无法找回原始值")
        else:
            if logical == "retrieve" and row is not None:
                label = name("retrieve-s-demo")
                row = one(active, "name", label)
            if row is not None:
                raise FixtureError(f"密钥 {logical} 已存在，接口无法返回原始值")
            expires = {"full": int(time.time()) + 86400, "expired": int(time.time()) + 60}.get(logical)
            body = {"name": label, "full_access": logical in ("full", "revoked")}
            if not body["full_access"]:
                body["capabilities"] = ["retrieve", "ingest"] if logical == "expired" else ["retrieve"]
            if scope:
                body["knowledge_base_ids"] = [self.state["libraries"][scope]]
            if expires is not None:
                body["expires_at_unix"] = expires
            status, payload = self.api.call("POST", path, **auth, data=body)
            if status != 201 or payload.get("success") is not True:
                raise FixtureError(f"创建密钥 {logical}：HTTP {status}，{summary(status, payload)}")
            row = payload["data"]
            saved = {"id": row["id"], "name": label, "value": row["token"], "expires": expires}
            self.state["keys"][logical] = saved
            self.changes["密钥"] += 1
            self.save()
        if logical == "retrieve":
            bad_retrieve = (
                row.get("full_access") is not False
                or row.get("capabilities") != ["retrieve"]
                or row.get("knowledge_base_ids") != [self.state["libraries"][scope]]
            )
            if bad_retrieve:
                raise FixtureError("retrieve 密钥的能力或库范围与场景不符")
        if logical == "revoked" and not saved.get("revoked"):
            if row is not None:
                if row["id"] != saved["id"]:
                    raise FixtureError("待吊销密钥与本地状态不符")
                self.write("吊销密钥", "DELETE", f"{path}/{saved['id']}", **auth)
            saved["revoked"] = True
            self.save()

    def reset_baseline(self):
        ident = self.state["agents"]["aall"]
        path = f"/agents/{ident}/shares"
        auth = self.owner("F")
        share_key = f"agents:G:{ident}"
        share = one(
            self.api.require("GET", path, **auth)["shares"], "organization_id", self.state["organizations"]["G"]
        )
        if share is not None:
            if share["id"] != self.state["shares"].get(share_key):
                raise FixtureError("all 共享与本地合成记录不符，停止切换阶段")
            self.write("撤销 all 共享", "DELETE", f"{path}/{share['id']}", **auth)
        self.state["shares"].pop(share_key, None)
        self.state.pop("all_permission", None)
        self.state["phase"] = "baseline"

    def run(self, include_all, reset_baseline):
        if include_all and self.state["phase"] == "baseline":
            try:
                captured = private_read(OBSERVED)
            except FileNotFoundError:
                captured = {}
            if "baseline" not in captured.get("phases", {}):
                raise FixtureError("启用 all 智能体共享前需先采集 baseline")
        if self.api.require("GET", "/auth/config").get("registration_mode") != "self_serve" and not self.state["users"]:
            raise FixtureError("公开注册已关闭，需要管理员允许自助注册")
        for user in (*USERS, "bootstrap"):
            self.account(user)
        for space, owner in OWNERS.items():
            self.workspace(space, owner)
        for user, (space, role) in USERS.items():
            if role not in ("invited", "owner"):
                if user == "u_li" and "l_lapsed" not in self.state["libraries"]:
                    continue
                self.member(user, space, role, allow_change=(user == "u_li"))
        self.invite()
        for logical, creator in LIBRARIES.items():
            if logical == "l_lapsed" and logical not in self.state["libraries"]:
                self.member(creator, "L", "contributor", allow_change=True)
            self.library(logical, creator)
        self.member("u_li", "L", "viewer", allow_change=True)
        for org in ("G", "H"):
            self.organization(org)
        for org, space, role in (("G", "L", "editor"), ("G", "S", "viewer"), ("H", "S", "editor")):
            self.org_member(org, space, role)
        for logical, org, permission in (
            ("f_shared", "G", "editor"),
            ("f_shared", "H", "viewer"),
            ("f_admin", "H", "admin"),
        ):
            self.share(f"/knowledge-bases/{self.state['libraries'][logical]}/shares", org, "F", permission, "库共享")
        self.lapsed()
        for agent in AGENTS:
            self.agent(agent)
        ident = self.state["agents"]["aselected"]
        self.share(f"/agents/{ident}/shares", "G", "F", "viewer", "智能体共享")
        self.hide_selected()
        for logical in KEYS:
            self.key(logical)
        if reset_baseline:
            self.reset_baseline()
        if include_all:
            ident = self.state["agents"]["aall"]
            self.state["all_permission"] = self.share(f"/agents/{ident}/shares", "G", "F", "admin", "智能体共享")
            self.state["phase"] = "all"
        self.save()


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--share-all", action="store_true", help="基线采集后启用 all 智能体共享")
    group.add_argument("--baseline", action="store_true", help="撤销本工具创建的 all 共享，恢复基线")
    args = parser.parse_args()
    try:
        with exclusive():
            api = API()
            try:
                state = fixture_for(api)
            except FileNotFoundError:
                state = {
                    "origin": api.origin,
                    "phase": "baseline",
                    **{
                        key: {} for key in ("users", "spaces", "libraries", "organizations", "agents", "shares", "keys")
                    },
                }
            seed = Seed(api, state)
            try:
                seed.run(args.share_all, args.baseline)
            finally:
                changes = "，".join(f"{key} {value}" for key, value in seed.changes.items()) or "无"
                emit(f"阶段 {state['phase']}，API 变更 {sum(seed.changes.values())}（{changes}）")
    except FixtureError as error:
        raise SystemExit(str(error)) from None
    except (OSError, KeyError, TypeError, ValueError):
        raise SystemExit("建数失败：本地状态或 API 响应结构异常") from None


if __name__ == "__main__":
    main()
