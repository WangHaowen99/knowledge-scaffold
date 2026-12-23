# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""企业版“我的”列表：Hub 安装资源的新版本提醒与已下线标记，查询失败时不标记。"""

import asyncio

import pytest

from jiuwenswarm.server.runtime.marketplace import install_status
from jiuwenswarm.server.runtime.marketplace.hub_client import HubNotFoundError


class Item:
    def __init__(self, version):
        self.public_latest_version = version


class Port:
    base_url = "https://hub.example.org"

    def __init__(self, catalog, failing=()):
        self.catalog, self.failing, self.calls = catalog, set(failing), []

    async def get_plugin(self, asset_id, *, plugin_type):
        self.calls.append(asset_id)
        if asset_id in self.failing:
            raise OSError("unreachable")
        if asset_id not in self.catalog:
            raise HubNotFoundError(asset_id)
        return Item(self.catalog[asset_id])


def card(asset_id, installed="1.0.0", source="hub"):
    return {"id": asset_id, "source": source, "installedVersion": installed}


def test_marks_updates_removed_assets_and_skips_local_or_unreachable():
    port = Port({"newer": "1.2.0", "same": "1.0.0"}, failing={"down"})
    cards = [card("newer"), card("same"), card("gone"), card("down"), card("mine", source="local")]
    asyncio.run(install_status.annotate_installed("plugin", cards, port=port))
    newer, same, gone, down, mine = cards
    assert newer == {**card("newer"), "catalogStatus": "available", "latestVersion": "1.2.0", "updateAvailable": True}
    assert same["updateAvailable"] is False and same["catalogStatus"] == "available"
    assert gone["catalogStatus"] == "removed" and gone["updateAvailable"] is False
    assert "catalogStatus" not in down and "catalogStatus" not in mine
    assert "mine" not in port.calls


def test_refresh_reflects_new_version_and_removal_immediately():
    port = Port({"expert": "1.0.0"})

    def refresh():
        item = card("expert")
        asyncio.run(install_status.annotate_installed("agent_template", [item], port=port))
        return item

    assert refresh()["updateAvailable"] is False
    port.catalog["expert"] = "1.2.0"
    updated = refresh()
    assert updated["latestVersion"] == "1.2.0" and updated["updateAvailable"] is True
    del port.catalog["expert"]
    removed = refresh()
    assert removed["catalogStatus"] == "removed" and removed["updateAvailable"] is False


@pytest.mark.parametrize("latest,installed,expected", [
    ("1.10.0", "1.9.0", True), ("1.0.0", "1.0.1", False), ("", "1.0.0", False), ("2.0", "2.0", False),
])
def test_version_comparison(latest, installed, expected):
    assert install_status.is_newer(latest, installed) is expected
