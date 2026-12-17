"""Loopback only, synthetic SSE; run against the patched WorkSwarm installation."""

import http.client
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from jiuwenswarm.channels.web import app_web


class SyntheticServer(ThreadingHTTPServer):
    request_queue_size = 128


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        label = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/api/v1/sessions":
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"data: " + label + b"\n\n")
        self.wfile.flush()
        if self.server.release.wait(10):
            self.wfile.write(b"data: done\n\n")


@contextmanager
def serve(server_type, handler):
    with server_type(("127.0.0.1", 0), handler) as server:
        server.release = threading.Event()
        worker = threading.Thread(target=server.serve_forever, args=(0.05,))
        worker.start()
        try:
            yield server
        finally:
            server.release.set()
            server.shutdown()
            worker.join()


def test_concurrent_first_frames_arrive_before_completion(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    count = 30
    start = threading.Barrier(count, timeout=12)
    first_frames = threading.Barrier(count, timeout=12)
    with serve(SyntheticServer, Upstream) as upstream:
        class Proxy(app_web._SpaStaticHandler):
            api_target = f"http://127.0.0.1:{upstream.server_port}"

        with serve(app_web._WebHTTPServer, Proxy) as relay:
            def exchange(index):
                label = f"sample-{index}".encode()
                conn = http.client.HTTPConnection("127.0.0.1", relay.server_port, timeout=15)
                try:
                    start.wait()
                    conn.request("POST", "/api/v1/chat/completions", body=label)
                    response = conn.getresponse()
                    assert response.status == 200
                    assert response.readline() == b"data: " + label + b"\n"
                    assert len(response.headers.get_all("Date")) == 1
                    assert len(response.headers.get_all("Server")) == 1
                    first_frames.wait()
                    upstream.release.set()
                    assert response.read() == b"\ndata: done\n\n"
                finally:
                    conn.close()

            with ThreadPoolExecutor(max_workers=count) as pool:
                list(pool.map(exchange, range(count)))
            conn = http.client.HTTPConnection("127.0.0.1", relay.server_port, timeout=5)
            try:
                conn.request("POST", "/api/v1/sessions", body=b"{}")
                response = conn.getresponse()
                assert response.status == 201
                assert response.read() == b"{}"
            finally:
                conn.close()
