from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import unquote

import httpx


class EngineError(Exception):
    pass


def encode_id(value: str) -> str:
    return value.replace("%", "%25").replace(":", "%3A")


def decode_id(value: str) -> str:
    return unquote(value)


def object_id(kind: str, identifier: str) -> str:
    return f"{kind}:{encode_id(identifier)}"


def subject_id(kind: str, identifier: str) -> str:
    suffix = "#member" if kind == "group" else ""
    return object_id(kind, identifier) + suffix


def timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, order=True)
class TupleKey:
    user: str
    relation: str
    object: str

    def payload(self) -> dict:
        return {"user": self.user, "relation": self.relation, "object": self.object}


@dataclass(frozen=True)
class Edge:
    key: TupleKey
    expires_at: datetime | None = None

    def payload(self) -> dict:
        value = self.key.payload()
        if self.expires_at is not None:
            value["condition"] = {"name": "not_expired", "context": {"expires_at": timestamp(self.expires_at)}}
        return value


class Engine:
    def __init__(self, client: httpx.AsyncClient, *, consistent_lists=False):
        self.client = client
        self.consistent_lists = consistent_lists
        self.store_id = ""
        self.model_id = ""

    async def request(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            response = await self.client.request(method, path, json=body)
            response.raise_for_status()
            data = response.json() if response.content else {}
            if not isinstance(data, dict):
                raise ValueError("invalid response type")
        except httpx.HTTPStatusError as exc:
            raise EngineError(f"OpenFGA {path.rsplit('/', 1)[-1]} returned HTTP {exc.response.status_code}") from None
        except (httpx.HTTPError, ValueError):
            raise EngineError(f"OpenFGA {path.rsplit('/', 1)[-1]} unavailable or returned invalid JSON") from None
        return data

    async def health(self) -> None:
        await self.request("GET", "/healthz")

    async def initialize(self, previous, model: dict, model_hash: str) -> tuple[str, str]:
        if previous:
            self.store_id = previous["store_id"]
            self.model_id = previous["model_id"]
            await self.request("GET", f"/stores/{self.store_id}")
            if previous["model_hash"] == model_hash:
                await self.request("GET", f"/stores/{self.store_id}/authorization-models/{self.model_id}")
                return self.store_id, self.model_id
        else:
            created = await self.request("POST", "/stores", {"name": "authorization"})
            self.store_id = created["id"]
        written = await self.request("POST", f"/stores/{self.store_id}/authorization-models", model)
        self.model_id = written["authorization_model_id"]
        return self.store_id, self.model_id

    async def scoped(self, operation: str, body: dict, model_id: str | None = None) -> dict:
        return await self.request(
            "POST",
            f"/stores/{self.store_id}/{operation}",
            {
                **body,
                "authorization_model_id": model_id or self.model_id,
            },
        )

    async def write(self, deletes: list[dict], writes: list[dict], model_id: str) -> None:
        for field, items, option in (("deletes", deletes, "on_missing"), ("writes", writes, "on_duplicate")):
            for offset in range(0, len(items), 100):
                await self.scoped(
                    "write", {field: {"tuple_keys": items[offset : offset + 100], option: "ignore"}}, model_id
                )

    async def check(self, key: TupleKey, current_time: str, model_id: str) -> bool:
        response = await self.scoped(
            "check",
            {
                "tuple_key": key.payload(),
                "consistency": "HIGHER_CONSISTENCY",
                "context": {"current_time": current_time},
            },
            model_id,
        )
        if not isinstance(response.get("allowed"), bool):
            raise EngineError("OpenFGA returned an invalid Check result")
        return response["allowed"]

    async def batch_check(self, keys: list[TupleKey], current_time: str, model_id: str) -> list[bool]:
        results = []
        for offset in range(0, len(keys), 50):
            checks = [
                {"correlation_id": str(index), "tuple_key": key.payload(), "context": {"current_time": current_time}}
                for index, key in enumerate(keys[offset : offset + 50])
            ]
            response = await self.scoped(
                "batch-check", {"checks": checks, "consistency": "HIGHER_CONSISTENCY"}, model_id
            )
            by_id = response.get("result", {})
            if not isinstance(by_id, dict):
                raise EngineError("OpenFGA returned an invalid BatchCheck result")
            for check in checks:
                result = by_id.get(check["correlation_id"])
                if not isinstance(result, dict) or "error" in result or not isinstance(result.get("allowed"), bool):
                    raise EngineError("OpenFGA returned an error or an invalid BatchCheck result")
                results.append(result["allowed"])
        return results

    async def list_objects(self, user: str, kind: str, relation: str, current_time: str, model_id: str) -> set[str]:
        response = await self.scoped(
            "list-objects",
            {
                "user": user,
                "type": kind,
                "relation": relation,
                **({"consistency": "HIGHER_CONSISTENCY"} if self.consistent_lists else {}),
                "context": {"current_time": current_time},
            },
            model_id,
        )
        objects = response.get("objects")
        if not isinstance(objects, list) or any(
            not isinstance(item, str) or not item.startswith(f"{kind}:") for item in objects
        ):
            raise EngineError("OpenFGA returned an invalid ListObjects result")
        return {decode_id(item.split(":", 1)[1]) for item in objects}
