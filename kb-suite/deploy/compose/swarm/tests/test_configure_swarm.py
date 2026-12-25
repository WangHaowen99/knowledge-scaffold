"""configure_swarm.py: the Origin allowlist written for Swarm follows KBS_EDGE_HOSTS."""

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "configure_swarm.py"


def load():
    spec = importlib.util.spec_from_file_location("configure_swarm", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_names_only_without_edge_hosts():
    assert load().ws_origin_hosts("") == "127.0.0.1,localhost,none"


def test_edge_hosts_are_added_once_lower_case_without_brackets():
    hosts = load().ws_origin_hosts("kb.example.com 192.0.2.10 KB.example.com [2001:db8::1] localhost")
    assert hosts == "127.0.0.1,localhost,none,kb.example.com,192.0.2.10,2001:db8::1"


def test_the_allowlist_replaces_what_init_wrote(tmp_path, monkeypatch):
    module = load()
    dotenv = tmp_path / ".env"
    dotenv.write_text("API_KEY=x\nJIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none\n", encoding="utf-8")
    monkeypatch.setattr(module, "DOTENV", dotenv)
    module.set_dotenv({"JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS": module.ws_origin_hosts("kb.example.com")})
    lines = dotenv.read_text(encoding="utf-8").splitlines()
    assert lines == ["API_KEY=x", 'JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS="127.0.0.1,localhost,none,kb.example.com"']


def test_memory_warning_does_not_change_the_container_limit(tmp_path, caplog):
    module = load()
    module.warn_memory_limit(tmp_path)
    limit = tmp_path / "memory.max"
    for value in ("max", "invalid", str(2048 * 1024**2)):
        limit.write_text(value)
        module.warn_memory_limit(tmp_path)
    assert not caplog.records
    low = str(960 * 1024**2)
    limit.write_text(low)
    module.warn_memory_limit(tmp_path)
    assert "960 MiB" in caplog.text and limit.read_text() == low


def test_soft_limit_can_stall_history_even_when_hard_limit_is_high(tmp_path, caplog):
    (tmp_path / "memory.max").write_text("max")
    (tmp_path / "memory.high").write_text(str(960 * 1024**2))
    load().warn_memory_limit(tmp_path)
    assert "memory.high is 960 MiB" in caplog.text
