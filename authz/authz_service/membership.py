"""Fail-closed membership checks against the read-only Identity directory."""

import asyncio
from collections import defaultdict

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .schemas import NO_GROUP, Identifier


class MembershipUnavailable(Exception):
    pass


class DirectoryEntry(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    group_id: Identifier
    user_id: Identifier


class DirectoryPage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    offset: int = Field(ge=0)
    scanned: int = Field(ge=0, le=256)
    total: int = Field(ge=0)
    members: list[DirectoryEntry] = Field(max_length=256)


class OrganizationPage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    offset: int = Field(ge=0)
    scanned: int = Field(ge=0, le=256)
    total: int = Field(ge=0)
    groups: list[Identifier] = Field(max_length=256)


class MembershipVerifier:
    def __init__(self, client: httpx.AsyncClient, base_url: str, key: str):
        self.client = client
        self.base_url = f"{base_url.rstrip('/')}/v1/internal/knowledge"
        self.key = key

    async def directory(self) -> dict[str, set[str]]:
        """Finish and validate the complete scan before changing any organization."""
        members = defaultdict(set)
        offset, total = 0, None
        try:
            while True:
                response = await self.client.post(
                    f"{self.base_url}/directory", headers={"Authorization": f"Bearer {self.key}"},
                    json={"offset": offset},
                )
                response.raise_for_status()
                page = DirectoryPage.model_validate_json(response.content)
                if total is None:
                    total = page.total
                unexpected_page = page.total != total or page.offset != offset
                invalid_counts = len(page.members) > page.scanned or offset + page.scanned > total
                no_progress = page.scanned == 0 and offset < total
                if unexpected_page or invalid_counts or no_progress:
                    raise ValueError("inconsistent directory page")
                for entry in page.members:
                    if entry.group_id == NO_GROUP or entry.user_id in members[entry.group_id]:
                        raise ValueError("invalid organization membership")
                    members[entry.group_id].add(entry.user_id)
                offset += page.scanned
                if offset == total:
                    return dict(members)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            raise MembershipUnavailable("Identity directory unavailable") from None

    async def organizations(self) -> set[str]:
        groups: set[str] = set()
        offset, total = 0, None
        try:
            while True:
                response = await self.client.post(
                    f"{self.base_url}/organizations", headers={"Authorization": f"Bearer {self.key}"},
                    json={"offset": offset},
                )
                response.raise_for_status()
                page = OrganizationPage.model_validate_json(response.content)
                if total is None:
                    total = page.total
                invalid_page = page.total != total or page.offset != offset or len(page.groups) > page.scanned
                stalled = not page.scanned and offset < total
                if invalid_page or offset + page.scanned > total or stalled:
                    raise ValueError("inconsistent organization directory")
                for group in page.groups:
                    if group == NO_GROUP or group in groups:
                        raise ValueError("unexpected organization")
                    groups.add(group)
                offset += page.scanned
                if offset == total:
                    return groups
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            raise MembershipUnavailable("Identity directory unavailable") from None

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
                    f"{self.base_url}/members",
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
