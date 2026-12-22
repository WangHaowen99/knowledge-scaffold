"""Desktop HTTPS deployment with synthetic addresses and disposable certificate state."""
from ipaddress import IPv4Address, IPv6Address
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlunsplit

import pytest

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "swarm/enterprise"), *sys.path]):
    import desktop_tls


def documentation_host(number):
    """Generate a synthetic host within RFC 5737 TEST-NET-1 without network access."""
    return IPv4Address(f"192.0.2.{number}")


def endpoint(value, mode="auto"):
    return desktop_tls.endpoint({"IDENTITY_DESKTOP_SERVER_ORIGIN": value, "ENTERPRISE_TLS_MODE": mode})


@pytest.mark.parametrize("authority", [
    "localhost", "127.0.0.1", "0.0.0.0:5299", "user@example.com", "[::]",
    "[::1]", "0.0.0.0", "service.example.net:0", "service.example.net:65536", "service.example.net:",
    "service.example.net%1",
])
@pytest.mark.parametrize("scheme", ["http", "https"])
def test_invalid_remote_authority(authority, scheme):
    with pytest.raises(ValueError):
        endpoint(urlunsplit((scheme, authority, "", "", "")))


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("host_id", [1, 254])
@pytest.mark.parametrize("category", ["ipv4_mapped", "multicast", "link_local"])
def test_reject_non_routable_ipv6_origins(scheme, host_id, category):
    if category == "ipv4_mapped":
        address = IPv6Address(f"::ffff:{documentation_host(host_id)}")
    elif category == "multicast":
        address = IPv6Address(f"ff02::{host_id:x}")
    else:
        address = IPv6Address(f"fe80::{host_id:x}")
    origin = urlunsplit((scheme, f"[{address}]", "", "", ""))
    with pytest.raises(ValueError, match="reachable IP"):
        endpoint(origin)


@pytest.mark.parametrize("origin", [
    urlunsplit(("ftp", "service.example.net", "", "", "")),
    urlunsplit(("http", "service.example.net", "/path", "", "")),
    "https://service.example.net/home", "https://service.example.net?arg=1", "https://service.example.net#fragment",
])
def test_invalid_remote_origin(origin):
    with pytest.raises(ValueError):
        endpoint(origin)


def test_same_ca_survives_redeployment_and_address_change():
    with TemporaryDirectory() as tmp:
        state = Path(tmp) / "deployment"
        original_host = documentation_host(10)
        updated_host = documentation_host(11)
        target = endpoint(f"https://{original_host}:8443/")
        path = Path(desktop_tls.prepare(state, target, port=8080))
        first = json.loads(path.read_text())["services"]
        env = first["identity"]["environment"]
        assert env["IDENTITY_DESKTOP_SERVER_ORIGIN"] == f"https://{original_host}:8443"
        assert first["desktop-https"]["ports"] == [{"published": "8443", "target": 443}]
        assert all("issuer" not in m["source"] and m["read_only"] for m in first["desktop-https"]["volumes"])
        assert "user-web:8080" in (state / "gateway/nginx.conf").read_text()
        before = (state / "gateway/server.crt").read_bytes()
        desktop_tls.prepare(state, target, port=8080)
        assert before == (state / "gateway/server.crt").read_bytes()
        desktop_tls.prepare(state, endpoint(f"https://{updated_host}"), port=8080)
        updated = json.loads(path.read_text())["services"]["identity"]["environment"]
        assert env["IDENTITY_DESKTOP_CA_DER"] == updated["IDENTITY_DESKTOP_CA_DER"]
        assert before != (state / "gateway/server.crt").read_bytes()
        desktop_tls.openssl("verify", "-CAfile", state / "issuer/ca.crt", "-verify_ip", str(updated_host),
                            state / "gateway/server.crt")
        (state / "issuer/ca.key").unlink()
        with pytest.raises(ValueError, match="Incomplete"):
            desktop_tls.prepare(state, target)


def test_existing_gateway_uses_its_own_certificate():
    with TemporaryDirectory() as tmp:
        state = Path(tmp) / "deployment"
        target = endpoint("https://service.example.net:443", "gateway")
        assert target.origin == "https://service.example.net"
        path = Path(desktop_tls.prepare(state, target))
        services = json.loads(path.read_text())["services"]
        assert "desktop-https" not in services
        assert not (state / "issuer").exists()
        assert services["identity"]["environment"]["IDENTITY_DESKTOP_CA_DER"] == ""


def test_no_origin_uses_the_web_port_without_advertising_the_certificate_name(tmp_path):
    config = {"ENT_WEB_PORT": "5299", "ENT_WEB_BIND": "127.0.0.1"}
    target = desktop_tls.endpoint(config, default_port=15199)
    assert target.auto_tls and target.origin == "" and target.port == 5299
    services = json.loads(Path(desktop_tls.prepare(tmp_path, target, published=15199)).read_text())["services"]
    assert services["identity"]["environment"]["IDENTITY_DESKTOP_HTTPS_PORT"] == "5299"
    desktop_tls.openssl("verify", "-CAfile", tmp_path / "issuer/ca.crt", "-verify_hostname",
                        desktop_tls.DESKTOP_TLS_NAME, tmp_path / "gateway/server.crt")
    assert desktop_tls.endpoint({"ENTERPRISE_TLS_MODE": "gateway"}, default_port=15199) is None


def test_change_only_web_port_updates_listener_and_signed_origin(tmp_path):
    state = tmp_path / "deployment"
    settings = {"IDENTITY_DESKTOP_SERVER_ORIGIN": "https://service.example.net:5299", "ENT_WEB_BIND": "0.0.0.0"}
    for port in ("5299", "5399"):
        target = desktop_tls.endpoint({**settings, "ENT_WEB_PORT": port})
        path = Path(desktop_tls.prepare(state, target, published=5299))
        services = json.loads(path.read_text())["services"]
        assert services["desktop-https"]["ports"] == [
            {"published": port, "target": 8443, "host_ip": "0.0.0.0"}]
        assert services["user-web"]["environment"]["WEB_TLS_VERIFY"] == "false"
        env = services["identity"]["environment"]
        assert env["IDENTITY_DESKTOP_SERVER_ORIGIN"] == f"https://service.example.net:{port}"
        assert env["IDENTITY_DESKTOP_CA_DER"]
        assert len(desktop_tls.compose_files(path)) == 4
    gateway = desktop_tls.endpoint({**settings, "ENT_WEB_PORT": "5399", "ENTERPRISE_TLS_MODE": "gateway"})
    assert gateway.port == 5299
    desktop_tls.prepare(state, gateway)
    assert desktop_tls.compose_files(path) == ["-f", str(path)]


@pytest.mark.parametrize("value", ["0", "-1", "65536", "some-port"])
def test_invalid_web_port(value):
    with pytest.raises(ValueError, match="ENT_WEB_PORT"):
        desktop_tls.endpoint({"IDENTITY_DESKTOP_SERVER_ORIGIN": "https://service.example.net", "ENT_WEB_PORT": value})


def test_http_only_requires_no_ca_or_proxy(tmp_path):
    default = urlunsplit(("http", "service.example.net:80", "/", "", ""))
    assert endpoint(default).origin == urlunsplit(("http", "service.example.net", "", "", ""))
    origin = urlunsplit(("http", str(documentation_host(10)), "", "", ""))
    target = desktop_tls.endpoint({"IDENTITY_DESKTOP_SERVER_ORIGIN": origin, "ENT_WEB_PORT": "5299"})
    path = Path(desktop_tls.prepare(tmp_path, target, published=5299))
    services = json.loads(path.read_text())["services"]
    assert set(services) == {"identity"}
    assert not (tmp_path / "issuer").exists()
    assert services["identity"]["environment"] == {
        "IDENTITY_DESKTOP_SERVER_ORIGIN": f"{origin}:5299", "IDENTITY_DESKTOP_CA_DER": ""}
    assert len(desktop_tls.compose_files(path)) == 2
    desktop_tls.prepare(tmp_path, target, published=8080)
    assert len(desktop_tls.compose_files(path)) == 4


def test_separate_https_port_honors_bind_address(tmp_path):
    target = desktop_tls.endpoint({
        "IDENTITY_DESKTOP_SERVER_ORIGIN": "https://service.example.net:8443",
        "ENT_WEB_BIND": "127.0.0.1",
    })
    path = Path(desktop_tls.prepare(tmp_path, target, published=5299))
    services = json.loads(path.read_text())["services"]
    assert services["desktop-https"]["ports"] == [
        {"target": 443, "published": "8443", "host_ip": "127.0.0.1"},
    ]
    desktop_tls.clear(tmp_path)
    assert not path.exists()
