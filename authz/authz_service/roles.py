from pathlib import Path

import yaml
from fastapi import HTTPException

from .engine import Edge, TupleKey, object_id, subject_id


class Roles:
    def __init__(self, path: Path, *, enterprise=False):
        data = yaml.safe_load(path.read_text())
        self.permissions = data["permissions"]
        self.seed = []
        if enterprise:
            for identifier, permissions in data["enterprise_roles"].items():
                if any(not self.relation(action, "kb", "grant") for action in permissions):
                    raise ValueError("invalid enterprise KB role")
                self.seed.append((identifier, identifier, "kb", permissions, None))
            return
        for catalog in ("preset_roles", "custom_roles"):
            for identifier, role in data[catalog].items():
                source = role.get("source")
                kind = role.get("resource_type")
                permissions = sorted(set(role["permissions"]))
                for name in permissions:
                    permission = self.permissions[name]
                    if kind is not None and kind not in permission["scopes"]:
                        raise ValueError(f"permission is not allowed for {kind}: {name}")
                    if permission["category"] == "授权" and identifier != "owner" and source != "wk":
                        raise ValueError(f"seed role cannot grant permissions: {identifier}")
                self.seed.append((identifier, role["name"], kind, permissions, source))

    def relation(self, action: str, kind: str, operation: str) -> str | None:
        return self.permissions.get(action, {}).get("scopes", {}).get(kind, {}).get(operation)

    def validate_custom(self, kind: str, permissions: list[str]) -> list[str]:
        for name in permissions:
            permission = self.permissions.get(name)
            if not permission or permission["category"] == "授权" or kind not in permission["scopes"]:
                raise HTTPException(422, f"permission is not allowed for {kind}: {name}")
        return sorted(set(permissions))

    def expand(self, grant, permissions: list[str]) -> set[Edge]:
        assignment = object_id("role_assignment", grant["id"])
        target = object_id(grant["resource_type"], grant["resource_id"])
        relations = {self.relation(permission, grant["resource_type"], "grant") for permission in permissions} - {None}
        if not relations:
            return set()
        assignee = subject_id(grant["subject_type"], grant["subject_id"])
        return {Edge(TupleKey(assignee, "assignee", assignment), grant["expires_at"])} | {
            Edge(TupleKey(f"{assignment}#assignee", relation, target)) for relation in relations
        }
