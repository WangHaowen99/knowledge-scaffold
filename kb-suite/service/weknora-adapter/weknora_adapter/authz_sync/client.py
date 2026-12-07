import httpx

from .config import Config

SNAPSHOT_PATHS = {
    "resources": "/resources/v1/sources/wk/snapshot",
    "identity": "/identity/v1/sources/wk/snapshot",
    "grants": "/admin/v1/sources/wk/grants",
}


class ClientError(Exception):
    pass


class Client:
    def __init__(self, config: Config):
        self.http = httpx.AsyncClient(
            base_url=config.url, headers={"Authorization": f"Bearer {config.token}"}, timeout=60, trust_env=False
        )

    async def aclose(self):
        await self.http.aclose()

    async def request(self, method, path, payload):
        try:
            response = await self.http.request(method, path, json=payload)
        except httpx.HTTPError as exc:
            raise ClientError(f"{method} {path}: {type(exc).__name__}") from None
        if not response.is_success:
            raise ClientError(f"{method} {path}: HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise ClientError(f"{method} {path}: invalid JSON") from None

    async def replace(self, name, payload):
        result = await self.request("PUT", SNAPSHOT_PATHS[name], payload)
        fields = ("added", "updated", "deleted")
        if not isinstance(result, dict) or any(
            type(result.get(field)) is not int or result[field] < 0 for field in fields
        ):
            raise ClientError(f"invalid {name} snapshot delta")
        return {field: result[field] for field in fields}

    async def evaluate(self, entries, *, context=None):
        body = {"evaluations": entries}
        if context is not None:
            body["context"] = context
        result = await self.request("POST", "/access/v1/evaluations", body)
        decisions = result.get("evaluations") if isinstance(result, dict) else None
        if (
            not isinstance(decisions, list)
            or len(decisions) != len(entries)
            or any(not isinstance(row, dict) or not isinstance(row.get("decision"), bool) for row in decisions)
        ):
            raise ClientError("invalid evaluation result")
        return [row["decision"] for row in decisions]
