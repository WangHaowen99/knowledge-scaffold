import time
from collections import Counter
from datetime import datetime, timezone

from common import (
    AGENTS,
    KEYS,
    LIBRARIES,
    OBSERVED,
    USERS,
    API,
    FixtureError,
    exclusive,
    fixture_for,
    one,
    private_read,
    private_write,
    rows,
    summary,
)


VISIBLE = "查看"
SEARCH = "检索"
DENIED = "拒绝"
UNKNOWN = "未验证"
DENIALS = (401, 403, 404)
LIST = "GET /knowledge-bases"
SHARED = "GET /shared-knowledge-bases"
DETAIL = "GET /knowledge-bases/:id"
HYBRID = "POST /knowledge-bases/:id/hybrid-search"
AGENT_LIST = "GET /shared-agents"
SCOPED_LIST = f"{LIST}?agent_id&agent_source_tenant_id"
SCOPED_DETAIL = f"{DETAIL}?agent_id&agent_source_tenant_id"
SCOPED_HYBRID = f"{HYBRID}?agent_id&agent_source_tenant_id"
SEARCH_BODY = {"query_text": "synthetic fixture query", "disable_vector_match": True, "match_count": 1}
PERMISSIONS = ("viewer", "editor", "admin", "owner", "contributor")


def ok(status):
    return 200 <= status < 300


def field(row, name):
    value = row.get(name)
    return value if isinstance(value, str) and value in PERMISSIONS else None


class Collector:
    def __init__(self, api, fixture):
        self.api = api
        self.fixture = fixture
        self.records = []
        self.contexts = {}
        self.search_status = Counter()

    def record(self, subject, space, library, endpoint, status, verdict, *, agent=None, row=None, payload=None):
        row = row or {}
        self.records.append(
            {
                "subject": subject,
                "workspace": space,
                "library": library,
                "agent": agent,
                "endpoint": endpoint,
                "status": status,
                "permission": field(row, "permission"),
                "my_permission": field(row, "my_permission"),
                "decision": verdict,
                "disabled_by_me": row.get("disabled_by_me") if agent else None,
                "error": summary(status, payload or {}),
            }
        )

    def index_list(self, subject, space, auth, path, endpoint, *, agent=None, query=None):
        status, payload = self.api.call("GET", path, **auth, query=query)
        by_id = {}
        if ok(status):
            if payload.get("success") is not True or "data" not in payload:
                raise FixtureError(f"{endpoint} 返回了非预期响应")
            for entry in rows(payload["data"]):
                kb = entry.get("knowledge_base", entry)
                if kb.get("id") in self.fixture["libraries"].values():
                    previous = by_id.get(kb["id"])
                    if previous is None or self.permission_rank(entry) > self.permission_rank(previous):
                        by_id[kb["id"]] = entry
        for logical, ident in self.fixture["libraries"].items():
            row = by_id.get(ident)
            verdict = VISIBLE if row is not None else DENIED if ok(status) or status in DENIALS else UNKNOWN
            self.record(subject, space, logical, endpoint, status, verdict, agent=agent, row=row, payload=payload)
        return set(by_id)

    @staticmethod
    def permission_rank(row):
        value = field(row, "my_permission") or field(row, "permission")
        return PERMISSIONS.index(value) + 1 if value in PERMISSIONS else 0

    def probe(self, subject, space, auth, logical, *, agent=None, query=None, search=False):
        path = f"/knowledge-bases/{self.fixture['libraries'][logical]}"
        status, payload = self.api.call("GET", path, **auth, query=query)
        body = payload.get("data") if ok(status) and payload.get("success") is True else None
        if isinstance(body, dict) and body.get("id") != self.fixture["libraries"][logical]:
            raise FixtureError("库详情标识与探测对象不符")
        view = VISIBLE if isinstance(body, dict) else DENIED if status in DENIALS else UNKNOWN
        self.record(
            subject,
            space,
            logical,
            SCOPED_DETAIL if agent else DETAIL,
            status,
            view,
            agent=agent,
            row=body,
            payload=payload,
        )
        if search:
            status, payload = self.api.call("POST", f"{path}/hybrid-search", **auth, data=SEARCH_BODY, query=query)
            self.search_status[status] += 1
            verdict = DENIED if status in DENIALS else SEARCH
            self.record(
                subject,
                space,
                logical,
                SCOPED_HYBRID if agent else HYBRID,
                status,
                verdict,
                agent=agent,
                payload=payload,
            )

    def probe_libraries(self, subject, space, auth):
        self.index_list(subject, space, auth, "/knowledge-bases", LIST)
        self.index_list(subject, space, auth, "/shared-knowledge-bases", SHARED)
        for logical in LIBRARIES:
            self.probe(subject, space, auth, logical, search=True)

    def user_contexts(self, logical, session):
        expected, role = USERS[logical]
        spaces = self.fixture["spaces"]
        expected_id = spaces[expected]
        membership = session.get("memberships") or []
        target = one(membership, "tenant_id", expected_id)
        if role == "invited":
            if target:
                raise FixtureError("受邀者具备 active 成员资格")
        elif target is None or target.get("role") != role:
            raise FixtureError(f"{logical} 的活动角色与场景不符")
        active = []
        labels = {ident: space for space, ident in spaces.items()}
        for member in membership:
            ident = member["tenant_id"]
            label = labels.get(ident)
            if label is None:
                if ident != self.fixture["users"][logical]["home"] or not member["tenant_name"].startswith("authzfx-"):
                    raise FixtureError("检测到场景外工作空间，停止采集")
                label = f"personal:{logical}"
            active.append((label, ident))
        if role == "invited":
            active.append((expected, expected_id))
        return active

    def shared_agents(self, subject, space, auth):
        status, payload = self.api.call("GET", "/shared-agents", **auth)
        if ok(status) and (payload.get("success") is not True or "data" not in payload):
            raise FixtureError("共享智能体列表结构异常")
        shares = rows(payload.get("data")) if ok(status) else []
        for agent, ident in self.fixture["agents"].items():
            matches = [row for row in shares if row.get("agent", {}).get("id") == ident]
            row = next(iter(matches), None)
            verdict = VISIBLE if row else DENIED if ok(status) or status in DENIALS else UNKNOWN
            self.record(subject, space, None, AGENT_LIST, status, verdict, agent=agent, row=row, payload=payload)
            query = {"agent_id": ident, "agent_source_tenant_id": self.fixture["spaces"]["F"]}
            self.index_list(subject, space, auth, "/knowledge-bases", SCOPED_LIST, agent=agent, query=query)
            if row:
                mode, libraries = AGENTS[agent]
                allowed = libraries if mode == "selected" else tuple(key for key in LIBRARIES if key.startswith("f_"))
                for logical in allowed:
                    self.probe(subject, space, auth, logical, agent=agent, query=query, search=True)

    def validate_expiry(self):
        expired = self.fixture["keys"]["expired"]
        delay = expired["expires"] - time.time() + 1
        if delay > 0:
            if delay > 61:
                raise FixtureError("短期密钥的到期时间超过预期")
            print("等待短期密钥过期", flush=True)
            while time.time() <= expired["expires"]:
                time.sleep(min(5, max(0.1, expired["expires"] - time.time() + 0.1)))
        tenant = self.fixture["spaces"]["S"]
        controls = {}
        for logical in KEYS:
            key = self.fixture["keys"][logical].get("value")
            if not key:
                raise FixtureError(f"密钥 {logical} 缺少本地凭据，请运行 seed.py")
            status, _ = self.api.call("GET", "/knowledge-bases", tenant=tenant, key=key)
            expected = 401 if logical in ("expired", "revoked") else 200
            if status != expected:
                raise FixtureError(f"密钥 {logical} 的认证预检返回了非预期状态 HTTP {status}")
            controls[logical] = status
        return controls

    def run(self):
        controls = self.validate_expiry()
        for logical in USERS:
            session = self.api.login(self.fixture["users"][logical])
            if session["user"]["id"] != self.fixture["users"][logical]["id"]:
                raise FixtureError(f"采集时 {logical} 的登录身份与场景不符")
            contexts = self.user_contexts(logical, session)
            self.contexts[logical] = [label for label, _ in contexts]
            for label, ident in contexts:
                auth = {"token": session["token"], "tenant": ident}
                self.probe_libraries(logical, label, auth)
                self.shared_agents(logical, label, auth)

        for logical in KEYS:
            subject = f"key-demo-{logical}"
            key = self.fixture["keys"][logical]
            self.contexts[subject] = ["S"]
            self.probe_libraries(subject, "S", {"key": key["value"], "tenant": self.fixture["spaces"]["S"]})
        return {
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "contexts": self.contexts,
            "records": self.records,
            "credential_controls": controls,
            "search_status": dict(sorted(self.search_status.items())),
        }


def main():
    try:
        with exclusive():
            api = API()
            fixture = fixture_for(api)
            collector = Collector(api, fixture)
            phase = fixture["phase"]
            try:
                document = private_read(OBSERVED)
            except FileNotFoundError:
                document = {"phases": {}}
            document["phases"][phase] = collector.run()
            private_write(OBSERVED, document)
            counts = sum(len(collector.contexts[user]) for user in USERS)
            print(
                f"阶段 {phase}，用户上下文 {counts}，记录 {len(collector.records)}，"
                f"检索 HTTP {dict(sorted(collector.search_status.items()))}"
            )
    except FixtureError as error:
        raise SystemExit(str(error)) from None
    except (OSError, KeyError, TypeError, ValueError):
        raise SystemExit("采集失败：本地状态或 API 响应结构异常") from None


if __name__ == "__main__":
    main()
