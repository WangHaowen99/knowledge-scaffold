"""Run the patched User Web nginx on loopback; no Docker or deployed services."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

swarm = pytest.importorskip("jiuwenswarm")


class PublicKeys(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.command, self.path))
        assert self.path == "/.well-known/jwks.json"
        assert not self.headers.get("Authorization")
        assert not self.headers.get("X-User-Token")
        assert not self.headers.get("X-Swarm-Ticket")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"keys": []}).encode())

    def do_HEAD(self):
        self.server.seen.append((self.command, self.path))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_only_public_jwks_is_reachable(tmp_path):
    nginx = os.environ.get("NGINX_BIN") or shutil.which("nginx")
    if not nginx:
        pytest.skip("Set NGINX_BIN to run the local nginx integration")
    source = Path(swarm.__file__).parent.parent / "docker/jiuwenswarm-ee"
    includes = tmp_path / "includes"
    includes.mkdir()
    script = tmp_path / "optional.sh"
    script.write_text((source / "web-optional-upstreams.sh").read_text().replace(
        "/etc/nginx/optional-upstreams", str(includes),
    ))
    script.chmod(0o700)
    with ThreadingHTTPServer(("127.0.0.1", 0), PublicKeys) as upstream, socket.socket() as sock:
        upstream.seen = []
        worker = threading.Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        env = {**os.environ, "JIUWENSWARM_EDITION": "enterprise", "WEB_TLS_VERIFY": "false",
               "WEB_HTTP_PORT": str(port), "USER_WEB_RESOLVER": "127.0.0.1",
               "USER_WEB_BACKEND_TARGET": f"http://127.0.0.1:{upstream.server_port}"}
        subprocess.run(  # NOSONAR(S4721) Fixed copied entrypoint; only synthetic loopback env and temporary files.
            [str(script)], env=env, check=True, capture_output=True,
        )
        mime = tmp_path / "mime.types"
        mime.write_text("types {}\n")
        template = (source / "web.nginx.conf.template").read_text()
        template = template.replace("/etc/nginx/optional-upstreams", str(includes))
        template = template.replace("/etc/nginx/mime.types", str(mime))
        for key in ("JIUWENSWARM_EDITION", "LOGIN_AUTH_SIMULATE", "WEB_TRANSPORT", "WORKSPACE_QUOTA_ENABLED"):
            template = template.replace("${" + key + "}", "enterprise" if key == "JIUWENSWARM_EDITION" else "false")
        config = tmp_path / "nginx.conf"
        config.write_text(f"pid {tmp_path}/nginx.pid;\nerror_log stderr warn;\nevents {{}}\nhttp {{\n"
                          + "access_log off;\n" + template + "\n}\n")
        process = subprocess.Popen(  # NOSONAR(S4721) Explicit local nginx binary, isolated config and ports.
            [str(Path(nginx).resolve()), "-p", str(tmp_path), "-c", str(config), "-g", "daemon off;"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        try:
            for _ in range(100):
                if process.poll() is not None:
                    pytest.fail(process.stderr.read().decode())
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.02)
            for method, path, status in (
                ("GET", "/.well-known/jwks.json", 200), ("HEAD", "/.well-known/jwks.json", 200),
                ("POST", "/.well-known/jwks.json", 403), ("GET", "/trust/v1/token", 404),
                ("POST", "/trust/v1/mcp/reports/", 404), ("GET", "/trust/v1/llm", 404),
            ):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    connection.request(method, path, headers={"Authorization": "synthetic",
                                       "X-User-Token": "synthetic", "X-Swarm-Ticket": "synthetic"})
                    response = connection.getresponse()
                    assert response.status == status
                    response.read()
                finally:
                    connection.close()
            assert upstream.seen == [("GET", "/.well-known/jwks.json"), ("HEAD", "/.well-known/jwks.json")]
        finally:
            process.terminate()
            process.communicate(timeout=5)
            upstream.shutdown()
            worker.join()
