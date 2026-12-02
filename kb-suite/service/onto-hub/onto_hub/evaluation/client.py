"""The evaluation service's HTTP API (knowledge-scaffold ``eval-service``, prefix ``/evaluation/api``).

Every call carries the user's auth-server token; the service checks it with auth-server on each request and
keeps its records private to that user. Errors come back as ``{code, message, phase, retryable}``; their
messages are written for users and are passed on, the service's own code kept as ``upstream_code``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urljoin

import httpx
from onto_kit.errors import ApiError

# the service keeps its pages and API under /evaluation; ONTOHUB_EVAL_URL is its origin
API_PREFIX = "/evaluation/api/"
# largest response read: a full case with its answer, or a suggestions file (256 KiB at the service)
MAX_RESPONSE = 4 * 1024 * 1024
STATUS_CODES = {401: "auth_required", 403: "forbidden", 404: "not_found", 409: "conflict", 413: "bad_request",
                422: "bad_request"}


def segment(value: str) -> str:
    return quote(str(value), safe="")


class EvalServiceClient:
    def __init__(self, base_url: str, *, timeout_s: float = 30.0, prepare_timeout_s: float = 180.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.prepare_timeout_s = prepare_timeout_s
        self._client = httpx.AsyncClient(base_url=urljoin(self.base_url, API_PREFIX), timeout=timeout_s,
                                         trust_env=False, transport=transport, follow_redirects=False)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _send(self, method: str, path: str, token: str, **kwargs: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
        try:
            resp = await self._client.request(method, path.lstrip("/"), headers=headers, **kwargs)
        except httpx.TimeoutException as exc:
            raise ApiError("unavailable", "评测服务响应超时") from exc
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "评测服务不可达") from exc
        if len(resp.content) > MAX_RESPONSE:
            raise ApiError("unavailable", "评测服务的响应超过上限")
        if resp.status_code >= 400:
            raise self._error(resp)
        return resp

    @staticmethod
    def _error(resp: httpx.Response) -> ApiError:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        code = STATUS_CODES.get(resp.status_code, "unavailable")
        message = str(body.get("message") or f"评测服务返回 HTTP {resp.status_code}")[:500]
        return ApiError(code, f"评测服务：{message}", upstream_code=str(body.get("code") or ""),
                        upstream_status=resp.status_code)

    async def _json(self, method: str, path: str, token: str, **kwargs: Any) -> Any:
        resp = await self._send(method, path, token, **kwargs)
        try:
            return resp.json() if resp.content else {}
        except ValueError as exc:
            raise ApiError("unavailable", "评测服务的响应不是 JSON") from exc

    # ---- question sets ----

    async def create_eval_set(self, token: str, *, name: str, cases: list[dict]) -> dict:
        return await self._json("POST", "eval-sets", token, json={"name": name, "cases": cases})

    async def get_eval_set(self, token: str, set_id: str) -> dict:
        return await self._json("GET", f"eval-sets/{segment(set_id)}", token)

    async def update_eval_set(self, token: str, set_id: str, *, revision: int, name: str, cases: list[dict]) -> dict:
        return await self._json("PUT", f"eval-sets/{segment(set_id)}", token,
                                json={"name": name, "cases": cases, "revision": revision})

    # ---- data sources ----

    async def create_data_source(self, token: str, body: dict) -> dict:
        return await self._json("POST", "data-sources", token, json=body)

    async def get_data_source(self, token: str, source_id: str) -> dict:
        return await self._json("GET", f"data-sources/{segment(source_id)}", token)

    async def update_data_source(self, token: str, source_id: str, body: dict) -> dict:
        return await self._json("PUT", f"data-sources/{segment(source_id)}", token, json=body)

    # ---- runs ----

    async def prepare(self, token: str, *, request_id: str, package_ref: dict, data_source_id: str) -> dict:
        return await self._json("POST", "package-preparations", token, timeout=self.prepare_timeout_s,
                                json={"request_id": request_id, "package_ref": package_ref,
                                      "data_source_id": data_source_id})

    async def start_run(self, token: str, body: dict) -> dict:
        return await self._json("POST", "runs", token, json=body)

    async def get_run(self, token: str, run_id: str) -> dict:
        return await self._json("GET", f"runs/{segment(run_id)}", token)

    async def case(self, token: str, run_id: str, index: int) -> dict:
        return await self._json("GET", f"runs/{segment(run_id)}/results/{int(index)}/answer", token)

    async def credentials(self, token: str, run_id: str) -> dict:
        """Hand a fresh login to a run: a running one keeps going with it, one waiting for a login resumes.

        The service's ``POST /runs/{id}/credentials`` takes no body; the login is the bearer token (and an
        optional ``X-Refresh-Token``, which auth-server does not issue for federated users)."""
        return await self._json("POST", f"runs/{segment(run_id)}/credentials", token)

    async def artifact(self, token: str, run_id: str, name: str) -> str:
        resp = await self._send("GET", f"runs/{segment(run_id)}/artifacts/{segment(name)}", token)
        return resp.text

    async def regenerate(self, token: str, run_id: str) -> dict:
        return await self._json("POST", f"runs/{segment(run_id)}/artifacts/regenerate", token)
