"""Fail-closed membership checks against the read-only Identity directory."""

import asyncio

import httpx


class MembershipUnavailable(Exception):
    pass


class MembershipVerifier:
    def __init__(self, client: httpx.AsyncClient, base_url: str, key: str):
        self.client = client
        self.url = f"{base_url.rstrip('/')}/v1/internal/knowledge/members"
        self.key = key

    async def active(self, group_id: str, user_id: str) -> bool:
        return await self.all_active(group_id, [user_id])

    async def all_active(self, group_id: str, user_ids: list[str]) -> bool:
        for start in range(0, len(user_ids), 128):
            if not await self._batch(group_id, user_ids[start:start + 128]):
                return False
        return True

    async def _batch(self, group_id: str, user_ids: list[str]) -> bool:
        return await self.active_ids(group_id, user_ids) == set(user_ids)

    async def active_ids(self, group_id: str, user_ids: list[str]) -> set[str]:
        result = set()
        for start in range(0, len(user_ids), 128):
            batch = user_ids[start:start + 128]
            result.update(await self._active_batch(group_id, batch))
        return result

    async def _active_batch(self, group_id: str, user_ids: list[str]) -> set[str]:
        try:
            async with asyncio.timeout(5):
                response = await self.client.post(
                    self.url,
                    headers={"Authorization": f"Bearer {self.key}"},
                    json={"group_id": group_id, "user_ids": user_ids},
                )
                response.raise_for_status()
                body = response.json()
            if not isinstance(body, dict) or not isinstance(body.get("users"), list):
                raise ValueError("invalid Identity membership response")
            users = body["users"]
            active = set()
            for member in users:
                if (not isinstance(member, dict) or not isinstance(member.get("user_id"), str)
                        or not isinstance(member.get("status"), str)):
                    raise ValueError("invalid Identity membership entry")
                if member["status"] == "active":
                    active.add(member["user_id"])
            if len(users) != len({m["user_id"] for m in users}) or not active.issubset(user_ids):
                return set()
            return active
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            raise MembershipUnavailable("Identity membership verification unavailable") from None
