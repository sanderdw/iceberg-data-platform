"""Per-query loopback catalog proxy: hides real Polaris tokens from DuckDB and rewrites vended S3 endpoints."""

import http.client
import json
import socket
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
    "accept-encoding", "authorization",
}
MAX_BODY = 64 * 1024 * 1024


def rewrite_s3_endpoint(value, public_endpoints: set[str], internal_endpoint: str):
    """Replace vended `s3.endpoint` matching any public endpoint with the internal S3 endpoint."""
    if isinstance(value, dict):
        return {
            key: (
                internal_endpoint
                if key == "s3.endpoint" and isinstance(item, str) and item.rstrip("/") in public_endpoints
                else rewrite_s3_endpoint(item, public_endpoints, internal_endpoint)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [rewrite_s3_endpoint(item, public_endpoints, internal_endpoint) for item in value]
    return value


class CatalogProxy:
    """Loopback HTTP proxy mapping ephemeral proxy secrets to real Polaris Bearer tokens."""

    def __init__(
        self,
        upstream_uri: str,
        token_map: dict[str, str],
        public_s3_endpoints: set[str],
        internal_s3_endpoint: str,
    ):
        self.upstream = urlsplit(upstream_uri.rstrip("/"))
        self.base_path = self.upstream.path.rstrip("/")
        self.token_map = token_map
        self.public_s3 = {u.rstrip("/") for u in public_s3_endpoints if u}
        self.internal_s3 = internal_s3_endpoint.rstrip("/")
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> str:
        parent = self

        class ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            # Headers and body are two writes: with Nagle the body waits for the client's delayed ACK, about 40 ms.
            disable_nagle_algorithm = True

            def log_message(self, *args):
                pass

            def relay(self):
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    self.send_error(401)
                    return
                proxy_secret = auth[len("Bearer "):]
                real_token = parent.token_map.get(proxy_secret)
                if not real_token:
                    self.send_error(403)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self.send_error(413)
                    return
                body = self.rfile.read(length) if length else None
                headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
                headers["Authorization"] = f"Bearer {real_token}"
                headers["Polaris-Realm"] = "POLARIS"
                headers["Accept-Encoding"] = "identity"
                conn_cls = (
                    http.client.HTTPSConnection
                    if parent.upstream.scheme == "https"
                    else http.client.HTTPConnection
                )
                default_port = 443 if parent.upstream.scheme == "https" else 80
                conn = conn_cls(parent.upstream.hostname, parent.upstream.port or default_port, timeout=120)
                try:
                    conn.request(self.command, self.path, body=body, headers=headers)
                    resp = conn.getresponse()
                    data = resp.read(MAX_BODY + 1)
                    if len(data) > MAX_BODY:
                        self.send_error(502)
                        return
                    if (
                        parent.internal_s3
                        and "json" in (resp.getheader("Content-Type") or "")
                        and b"s3.endpoint" in data
                    ):
                        data = json.dumps(
                            rewrite_s3_endpoint(json.loads(data), parent.public_s3, parent.internal_s3)
                        ).encode("utf-8")
                    self.send_response(resp.status, resp.reason)
                    for key, val in resp.getheaders():
                        if key.lower() not in HOP_BY_HOP:
                            self.send_header(key, val)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (OSError, http.client.HTTPException, ValueError):
                    self.send_error(502)
                finally:
                    conn.close()

            do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = relay

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        host, port = self._server.server_address
        return f"http://{host}:{port}{self.base_path}"

    def close(self):
        # A connection that is still open gets no token anymore.
        self.token_map = {}
        if self._server is not None:
            # Wakes serve_forever, which otherwise notices a shutdown only at its next 0.5 s poll.
            with suppress(OSError):
                self._server.socket.shutdown(socket.SHUT_RDWR)
            self._server.shutdown()
            self._server.server_close()
            self._server = None
