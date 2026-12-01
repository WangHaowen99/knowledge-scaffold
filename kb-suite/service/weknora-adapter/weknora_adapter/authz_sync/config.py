import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigurationError(ValueError):
    pass


def enabled() -> bool:
    value = os.getenv("WEKNORA_AUTHZ_SYNC_ENABLED", "false").strip().lower()
    if value not in {"1", "true", "yes", "on", "0", "false", "no", "off"}:
        raise ConfigurationError("invalid WEKNORA_AUTHZ_SYNC_ENABLED")
    return value in {"1", "true", "yes", "on"}


def required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ConfigurationError(f"missing {name}")
    return value


def access_key() -> str:
    return os.getenv("WEKNORA_AUTHZ_ACCESS_KEY") or required("AUTHZ_ACCESS_KEY")


def interval(name: str, default: str) -> float:
    try:
        seconds = float(os.getenv(name, default))
    except ValueError:
        raise ConfigurationError(f"invalid {name}") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ConfigurationError(f"invalid {name}")
    return seconds


@dataclass(frozen=True)
class Config:
    database: dict = field(repr=False)
    url: str = field(repr=False)
    token: str = field(repr=False)
    seconds: float = 30
    compare_seconds: float = 600

    @classmethod
    def load(cls, *, compare: bool = False):
        dsn = os.getenv("WEKNORA_AUTHZ_DB_DSN")
        database = (
            {"dsn": dsn}
            if dsn
            else {
                "host": required("WEKNORA_AUTHZ_DB_HOST"),
                "database": required("WEKNORA_AUTHZ_DB_NAME"),
                "user": required("WEKNORA_AUTHZ_DB_USER"),
                "password": required("WEKNORA_AUTHZ_DB_PASSWORD"),
            }
        )
        if not dsn:
            try:
                port = int(os.getenv("WEKNORA_AUTHZ_DB_PORT", "5432"))
            except ValueError:
                raise ConfigurationError("invalid WEKNORA_AUTHZ_DB_PORT") from None
            if not 1 <= port <= 65535:
                raise ConfigurationError("invalid WEKNORA_AUTHZ_DB_PORT")
            database["port"] = port
        url = required("WEKNORA_AUTHZ_URL")
        try:
            parsed = urlsplit(url)
            _ = parsed.port
        except ValueError:
            raise ConfigurationError("invalid WEKNORA_AUTHZ_URL") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ConfigurationError("invalid WEKNORA_AUTHZ_URL")
        token = (
            access_key()
            if compare
            else required(
                "WEKNORA_AUTHZ_SOURCE_KEY",
            )
        )
        return cls(database, url, token, interval("WEKNORA_AUTHZ_SYNC_SECONDS", "30"),
                   interval("WEKNORA_AUTHZ_COMPARE_SECONDS", "600"))


def fixture_paths():
    directory = Path.home() / ".config" / "ks-authz"
    return tuple(
        Path(os.getenv(name, directory / filename))
        for name, filename in (
            ("WEKNORA_AUTHZ_FIXTURE_PATH", "weknora-fixture.json"),
            ("WEKNORA_AUTHZ_OBSERVED_PATH", "weknora-observed.json"),
        )
    )
