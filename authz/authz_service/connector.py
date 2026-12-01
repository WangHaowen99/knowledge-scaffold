from pydantic import BaseModel

from .config import Caller
from .schemas import PlatformUser, Unqualified

connector_caller = Caller("authserver-connector", frozenset({"identity"}), "platform")


class Account(BaseModel):
    username: Unqualified
    email: str | None = None
    active: bool | None = None
    enabled: bool | None = None


class Page(BaseModel):
    users: list[Account]
    page: int | None = None
    has_next: bool = False


class ConnectorError(Exception):
    pass


async def fetch_users(client, token):
    users = {}
    page_number = 1
    while True:
        response = await client.get(
            "/admin/users", headers={"X-Admin-Token": token}, params={"page": page_number, "page_size": 100}
        )
        response.raise_for_status()
        try:
            page = Page.model_validate(response.json())
            if (
                page.page is not None
                and page.page != page_number
                or page.has_next
                and (page.page is None or not page.users)
            ):
                raise ConnectorError("invalid account pagination")
            for user in page.users:
                if user.username in users:
                    raise ConnectorError("duplicate account in connector response")
                active = user.active if user.active is not None else user.enabled
                users[user.username] = PlatformUser(email=user.email, active=True if active is None else active)
        except ValueError:
            raise ConnectorError("invalid account response") from None
        if not page.has_next:
            return users
        page_number += 1
