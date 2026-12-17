import hashlib
import hmac

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import CAPABILITIES, NAME, Caller, Source, read_secret

bearer = HTTPBearer(auto_error=False)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


class KeyRing:
    def __init__(self, keys: str, sources: dict[str, Source], *, enterprise=False):
        self.entries = []
        names, secrets = set(), set()
        for entry in filter(None, (item.strip() for item in keys.split(";"))):
            caller_part, _, spec = entry.partition("=")
            name, _, source = caller_part.partition("@")
            env_name, _, raw_caps = spec.partition(":")
            caps = frozenset(part.strip() for part in raw_caps.split(",") if part.strip())
            invalid_name = not NAME.fullmatch(name) or name in names
            invalid_caps = not caps or bool(caps - CAPABILITIES)
            if invalid_name or invalid_caps:
                raise ValueError("invalid or duplicate caller configuration")
            if enterprise:
                if source:
                    # The personal Compose keyring also declares source sync clients.
                    continue
                if caps not in ({"access"}, {"admin"}):
                    raise ValueError("enterprise callers need a dedicated access or admin credential")
            if source and source != "platform" and source not in sources:
                raise ValueError("unknown caller source")
            if source in sources and env_name != sources[source].token_env:
                raise ValueError("caller credential environment does not match its source")
            key = digest(read_secret(env_name))
            if key in secrets:
                raise ValueError("caller credentials must be distinct")
            self.entries.append((key, Caller(name, caps, source or None)))
            names.add(name)
            secrets.add(key)
        if enterprise and {cap for _, caller in self.entries for cap in caller.capabilities} != {"access", "admin"}:
            raise ValueError("enterprise keyring requires separate access and admin credentials")

    def authenticate(self, token: str) -> Caller:
        presented = digest(token)
        for key, caller in self.entries:
            if hmac.compare_digest(key, presented):
                return caller
        raise HTTPException(401, "invalid bearer token", headers={"WWW-Authenticate": "Bearer"})


def require(capability: str):
    async def dependency(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if credentials is None:
            raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        caller = request.app.state.keys.authenticate(credentials.credentials)
        if capability not in caller.capabilities:
            raise HTTPException(403, "caller lacks the required capability")
        if request.app.state.enterprise and (caller.source is not None or caller.capabilities != {capability}):
            raise HTTPException(403, "enterprise calls require a dedicated service credential")
        return caller

    return dependency


async def service(request: Request):
    return request.app.state.sync


async def pdp(request: Request):
    return request.app.state.pdp


async def journal(request: Request):
    return request.app.state.logs


async def inspector(request: Request):
    return request.app.state.inspector
