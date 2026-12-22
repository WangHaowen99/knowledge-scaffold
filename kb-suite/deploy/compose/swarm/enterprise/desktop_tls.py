"""Prepare the desktop origin and optional HTTPS gateway outside the checkout."""

import base64
from dataclasses import dataclass
import hashlib
import http.client
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
import time
from urllib.parse import urlsplit

from enterprise_cli import executable, run


# Desktop keys v3 use the deployment CA and this TLS name, without resolving it in DNS.
DESKTOP_TLS_NAME = "desktop.example.org"


@dataclass(frozen=True)
class Endpoint:
    origin: str
    host: str
    port: int
    mode: str
    web_port: int | None = None
    bind: str = ""

    @property
    def auto_tls(self):
        return self.mode == "auto" and (not self.origin or self.origin.startswith("https://"))


def _origin_host(value, address):
    host = address.hostname or ""
    invalid_scheme = address.scheme not in ("http", "https")
    invalid_host = host in ("", "localhost") or "%" in host
    invalid_port = address.port == 0 or address.netloc.endswith(":")
    has_credentials = address.username is not None or address.password is not None
    has_suffix = address.path not in ("", "/") or address.query or address.fragment
    invalid_characters = any(char.isspace() or char in "?#" for char in value)
    if any((invalid_scheme, invalid_host, invalid_port, has_credentials, has_suffix, invalid_characters)):
        raise ValueError("Desktop access needs a reachable HTTP or HTTPS origin without a path.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or re.fullmatch(r"(?:0x[\da-f]+|[0-9]+)(?:\.(?:0x[\da-f]+|[0-9]+))*", host)
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                           for label in host.split("."))):
            raise ValueError("Invalid desktop DNS name.") from None
        return host
    if any((ip.is_loopback, ip.is_unspecified, ip.is_multicast, ip.is_link_local, getattr(ip, "ipv4_mapped", None))):
        raise ValueError("Desktop access needs a reachable IP.")
    return f"[{ip}]" if ip.version == 6 else str(ip)


def endpoint(settings, *, default_port=None):
    value = settings.get("IDENTITY_DESKTOP_SERVER_ORIGIN", "").strip()
    mode = settings.get("ENTERPRISE_TLS_MODE", "auto")
    if not value and (default_port is None or mode == "gateway"):
        return None
    address = urlsplit(value or f"https://{DESKTOP_TLS_NAME}:{default_port}")
    name = _origin_host(value, address)
    default = 443 if address.scheme == "https" else 80
    port = address.port or default
    if mode not in ("auto", "gateway"):
        raise ValueError("ENTERPRISE_TLS_MODE must be auto or gateway.")
    # A single explicit Web port controls both the public listener and signed URL.
    # An external gateway may deliberately use a different public port.
    web_port = settings.get("ENT_WEB_PORT")
    if web_port:
        if not re.fullmatch(r"[0-9]{1,5}", web_port) or not 1 <= int(web_port) <= 65535:
            raise ValueError("ENT_WEB_PORT must be between 1 and 65535.")
        web_port = int(web_port)
        if mode == "auto":
            port = web_port
    bind = settings.get("ENT_WEB_BIND", "")
    if bind:
        bind = str(ipaddress.ip_address(bind.strip("[]")))
    origin = f"{address.scheme}://{name}" + (f":{port}" if port != default else "")
    return Endpoint(origin if value else "", address.hostname, port, mode, web_port or None, bind)


def read_endpoint(path, *, default_port=None):
    values = {}
    names = ("IDENTITY_DESKTOP_SERVER_ORIGIN", "ENTERPRISE_TLS_MODE", "ENT_WEB_PORT", "ENT_WEB_BIND")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Z_]+)\s*=\s*(.*?)\s*", line)
        if match and match[1] in names:
            values[match[1]] = match[2].split(" #", 1)[0].strip().strip("\"'")
    for key in names:
        if key in os.environ:
            values[key] = os.environ[key]
    return endpoint(values, default_port=default_port)


def openssl(*args, check=True):
    result = run(str(executable("openssl")), *map(str, args), capture=True, check=False)
    if result.returncode and check:
        raise ValueError(f"OpenSSL {args[0]} failed. Check the deployment certificate configuration.")
    return result


def _valid_certificate(leaf, key, verify, ca):
    if not leaf.exists() or not key.exists():
        return False
    if openssl(*verify, leaf, check=False).returncode:
        return False
    if openssl("verify", "-CAfile", ca, "-verify_hostname", DESKTOP_TLS_NAME, leaf, check=False).returncode:
        return False
    if openssl("x509", "-in", leaf, "-noout", "-checkend", str(30 * 86400), check=False).returncode:
        return False
    public_key = openssl("pkey", "-in", key, "-pubout").stdout
    return public_key == openssl("x509", "-in", leaf, "-noout", "-pubkey").stdout


def issue_certificate(state, target):
    """Keep CA private material separate from the directory mounted in nginx."""
    root = state / "issuer"
    live = state / "gateway"
    for folder in (state, root, live):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            folder.chmod(0o700)
    ca, issuer = root / "ca.crt", root / "ca.key"
    leaf, key = live / "server.crt", live / "server.key"
    if ca.exists() != issuer.exists() or (not ca.exists() and leaf.exists()):
        raise ValueError("Incomplete deployment CA. Restore the issuer before starting.")
    try:
        ipaddress.ip_address(target.host)
        kind, verify_option = "IP", "-verify_ip"
    except ValueError:
        kind, verify_option = "DNS", "-verify_hostname"
    with tempfile.TemporaryDirectory(dir=state) as temp:
        work = Path(temp)
        req = work / "openssl.cnf"
        req.write_text("[req]\ndistinguished_name = dn\n[dn]\n", encoding="ascii")
        if not ca.exists():
            openssl("req", "-config", req, "-new", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-days", "3650", "-subj", "/CN=Desktop Deployment Root",
                    "-addext", "basicConstraints=critical,CA:true,pathlen:0",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-keyout", work / "ca.key", "-out", work / "ca.crt")
            if os.name != "nt":
                (work / "ca.key").chmod(0o600)
            (work / "ca.key").replace(issuer)
            (work / "ca.crt").replace(ca)
        openssl("x509", "-in", ca, "-noout", "-checkend", str(365 * 86400))
        verify = ("verify", "-CAfile", ca, "-purpose", "sslserver", verify_option, target.host)
        if not _valid_certificate(leaf, key, verify, ca):
            ext = work / "extensions.cnf"
            names = [f"DNS:{DESKTOP_TLS_NAME}"]
            if target.host != DESKTOP_TLS_NAME:
                names.append(f"{kind}:{target.host}")
            ext.write_text("basicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature\n"
                           f"extendedKeyUsage=serverAuth\nsubjectAltName={','.join(names)}\n", encoding="ascii")
            openssl("req", "-config", req, "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", "/CN=Desktop Web", "-out", work / "web.csr", "-keyout", work / "server.key")
            openssl("x509", "-req", "-in", work / "web.csr", "-CA", ca, "-CAkey", issuer,
                    "-set_serial", "0x" + os.urandom(16).hex(), "-days", "365", "-extfile", ext,
                    "-out", work / "server.crt")
            openssl(*verify, work / "server.crt")
            if os.name != "nt":
                (work / "server.key").chmod(0o600)
            (work / "server.key").replace(key)
            (work / "server.crt").replace(leaf)
    return base64.b64encode(ssl.PEM_cert_to_DER_cert(ca.read_text(encoding="ascii"))).decode("ascii")


def gateway_service(state, target, upstream, port, network, shared, bind):
    if not re.fullmatch(r"[a-z0-9-]+", upstream) or not 1 <= int(port) <= 65535:
        raise ValueError("Invalid Web service endpoint.")
    live = state / "gateway"
    template = Path(__file__).with_name("desktop-nginx.conf").read_text(encoding="utf-8")
    conf = template.replace("__WEB_TARGET__", f"{upstream}:{int(port)}")
    conf = conf.replace("__LISTENER__", "8443" if shared else "443")
    conf = conf.replace("__PLAIN_PORT__", "8080" if shared else "8444")
    # Only publish the protocol detector when the Web and TLS ports coincide.
    # Separate HTTPS listeners must never start accepting cleartext by accident.
    nginx = live / "nginx.conf"
    if not nginx.is_file() or nginx.read_text(encoding="utf-8") != conf:
        nginx.write_text(conf, encoding="utf-8")
    revision = hashlib.sha256(conf.encode() + (live / "server.crt").read_bytes()).hexdigest()
    return {
        "image": "nginx:1.27-alpine",
        "restart": "unless-stopped",
        "networks": [network],
        "ports": [{"target": 8443 if shared else 443, "published": str(target.port),
                   **({"host_ip": bind} if bind else {})}],
        "labels": {"desktop.tls.revision": revision},
        "volumes": [
            {"type": "bind", "source": str(live.resolve()), "target": "/etc/desktop-tls", "read_only": True},
            {"type": "bind", "source": str(nginx.resolve()),
             "target": "/etc/nginx/nginx.conf", "read_only": True},
        ],
    }


def prepare(state, target, *, identity="identity", upstream="user-web", port=80, network="default",
            published=None, bind=""):
    checkout = Path(__file__).resolve().parents[5]
    if state.resolve().is_relative_to(checkout):
        raise ValueError("Keep desktop HTTPS state outside the repository.")
    state.mkdir(mode=0o700, exist_ok=True, parents=True)
    settings = {"IDENTITY_DESKTOP_SERVER_ORIGIN": target.origin, "IDENTITY_DESKTOP_CA_DER": ""}
    services = {identity: {"environment": settings}}
    shared = target.auto_tls and target.port == (target.web_port or published)
    if target.auto_tls:
        settings["IDENTITY_DESKTOP_CA_DER"] = issue_certificate(state, target)
        settings["IDENTITY_DESKTOP_HTTPS_PORT"] = str(target.port)
        services["desktop-https"] = gateway_service(state, target, upstream, port, network, shared, target.bind or bind)
        if shared and upstream == "user-web":
            # The external listener owns TLS. The unexposed native Web upstream speaks HTTP.
            services[upstream] = {"environment": {"WEB_TLS_VERIFY": "false"}}
    ports_file = state / "compose.desktop-ports.yaml"
    direct_http = target.mode == "auto" and not target.auto_tls and bool(published)
    listener_changed = target.port != published or (target.bind or bind) != bind
    if shared:
        # Compose normally merges port lists. The gateway must be the only host listener.
        ports_file.write_text(f"services:\n  {upstream}:\n    ports: !reset []\n", encoding="ascii")
    elif direct_http and listener_changed:
        # A native bundle may use its own variable for the user-web port.
        mapping = {"target": int(port), "published": str(target.port)}
        if target.bind or bind:
            mapping["host_ip"] = target.bind or bind
        ports_file.write_text(f"services:\n  {upstream}:\n    ports: !override {json.dumps([mapping])}\n",
                              encoding="ascii")
    else:
        ports_file.unlink(missing_ok=True)
    path = state / "compose.https.json"
    path.write_text(json.dumps({"services": services}, indent=2) + "\n", encoding="utf-8")
    return str(path)


def clear(state):
    """Remove generated desktop Compose overlays when desktop access is disabled."""
    removed = False
    for name in ("compose.https.json", "compose.desktop-ports.yaml"):
        path = state / name
        if path.is_file():
            path.unlink()
            removed = True
    return removed


def compose_files(overlay):
    path = Path(overlay)
    ports = path.with_name("compose.desktop-ports.yaml")
    return (["-f", str(ports)] if ports.is_file() else []) + ["-f", str(path)]


def stop_gateway(docker, app, *, project=None, runner=run):
    """Release the previous gateway's port before restoring direct HTTP."""
    if not project:
        project = json.loads(runner(*app, "config", "--format", "json", capture=True).stdout)["name"]
    ids = runner(docker, "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                 "--filter", "label=com.docker.compose.service=desktop-https", capture=True).stdout.split()
    for container in ids:
        runner(docker, "stop", container.decode("ascii"))
    return bool(ids)


def wait_ready(path, timeout):
    """Verify the published port locally against the configured external name/IP."""
    services = json.loads(path.read_text(encoding="utf-8"))["services"]
    wait_for_services(services, timeout)


def wait_for_services(services, timeout):
    """Use the CA signed into this version, including after rollback."""
    env = next(row["environment"] for row in services.values()
               if "IDENTITY_DESKTOP_SERVER_ORIGIN" in row.get("environment", {}))
    listener = services["desktop-https"]["ports"][0]
    target = endpoint(env, default_port=int(listener["published"]))
    local = listener.get("host_ip", "")
    if local in ("", "0.0.0.0", "::"):
        local = "::1" if local == "::" else "127.0.0.1"
    port = int(listener["published"])
    context = ssl.create_default_context(cadata=base64.b64decode(env["IDENTITY_DESKTOP_CA_DER"], validate=True))
    deadline = time.monotonic() + timeout
    for scheme in (("https", "http") if listener["target"] == 8443 else ("https",)):
        while True:
            client = http.client.HTTPConnection(target.host, port, timeout=4)
            try:
                client.sock = socket.create_connection((local, port), 4)
                if scheme == "https":
                    client.sock = context.wrap_socket(client.sock, server_hostname=target.host)
                client.request("GET", "/desktop/v1/auth/public-key")
                response = client.getresponse()
                if response.status == 200 and b"BEGIN PUBLIC KEY" in response.read(8192):
                    break
            except (OSError, http.client.HTTPException) as error:
                logging.getLogger(__name__).debug("Desktop readiness pending (%s)", type(error).__name__)
            finally:
                client.close()
            if time.monotonic() >= deadline:
                raise ValueError(f"Desktop {scheme.upper()} readiness failed. Check the gateway and login service.")
            time.sleep(1)
