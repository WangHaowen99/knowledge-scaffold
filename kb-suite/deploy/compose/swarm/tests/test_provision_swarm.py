"""provision_swarm.py: the image's system plugin package replaces the copy an earlier image installed."""

import asyncio
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "provision_swarm.py"


def load():
    spec = importlib.util.spec_from_file_location("provision_swarm", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSwarm:
    def __init__(self, module, *, installed_differs: bool) -> None:
        self.module = module
        self.installed_differs = installed_differs
        self.calls: list[tuple[str, dict]] = []

    async def call(self, method: str, params: dict | None = None, timeout_s: float = 120) -> dict:
        self.calls.append((method, params or {}))
        if method == "extensions.v2.install" and self.installed_differs:
            self.installed_differs = False
            raise self.module.RpcFailed("extensions.v2.install: EXTENSION_PACKAGE_EXISTS standalone "
                                        "kb-onto-settings@0.1.0 is already installed with different content")
        return {"reports": [{"package_id": "kb-onto-settings", "status": "success"}]}


def package(tmp_path: Path) -> Path:
    archive = tmp_path / "kb-onto-settings-0.1.0.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps({"package": {"id": "kb-onto-settings", "version": "0.1.0"}}))
    return archive


@pytest.mark.parametrize("installed_differs", [True, False])
def test_the_images_package_is_the_one_installed(tmp_path, installed_differs):
    module = load()
    archive = package(tmp_path)
    module.EXTENSION_PKGS = tmp_path
    swarm = FakeSwarm(module, installed_differs=installed_differs)
    asyncio.run(module.install_system_packages(swarm))
    expected = [("extensions.v2.install", {"paths": [str(archive)]})]
    if installed_differs:
        expected = [expected[0], ("extensions.v2.uninstall", {"package_id": "kb-onto-settings"}), expected[0]]
    assert swarm.calls == expected


def test_other_install_errors_still_fail(tmp_path):
    module = load()
    package(tmp_path)
    module.EXTENSION_PKGS = tmp_path

    class Broken(FakeSwarm):
        async def call(self, method, params=None, timeout_s=120):
            raise self.module.RpcFailed("extensions.v2.install: INVALID_PACKAGE bad manifest")

    with pytest.raises(module.RpcFailed):
        asyncio.run(module.install_system_packages(Broken(module, installed_differs=False)))
