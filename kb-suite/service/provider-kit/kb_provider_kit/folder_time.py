# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Normalize document upload timestamps before comparing folder minima."""

from datetime import datetime, timezone


def upload_time(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return None


def include_upload_time(folder: dict, timestamp: str | None) -> None:
    if timestamp is not None and ("first_uploaded_at" not in folder or timestamp < folder["first_uploaded_at"]):
        folder["first_uploaded_at"] = timestamp
