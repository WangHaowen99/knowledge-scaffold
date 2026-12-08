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
