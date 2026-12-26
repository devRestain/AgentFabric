"""Local HTTP mechanics for owner APIs and Sites behind an explicit ingress boundary."""

from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from .sites import PublishedSite, static_file

log = logging.getLogger("operationkit.exops")
_SITES_CSP = "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'"


@dataclass
class Req:
    method: str
    path: str
    params: dict[str, str] = field(default_factory=dict)
    query: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)


Handler = Callable[[Any, Req], Any]


@dataclass(frozen=True)
class ExposurePolicy:
    bind_host: str = "127.0.0.1"
    bind_port: int = 0
    allowed_hosts: tuple[str, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    max_body: int = 1 << 20

    def __post_init__(self) -> None:
        if not self.bind_host or type(self.bind_port) is not int or not 0 <= self.bind_port <= 65535:
            raise ValueError("invalid bind address")
        if self.max_body < 0:
            raise ValueError("invalid max_body")
        if any(not host or any(char in host for char in "/\\@?#\r\n*") for host in self.allowed_hosts):
            raise ValueError("allowed_hosts must contain exact Host authorities")
        for origin in self.allowed_origins:
            parts = urlsplit(origin)
            if parts.scheme not in ("http", "https") or not parts.netloc or parts.path or parts.query or parts.fragment:
                raise ValueError("allowed_origins must contain exact http(s) origins")


class Router:
    def __init__(self) -> None:
        self._routes: list[tuple[str, list[str], Handler]] = []

    def add(self, method: str, pattern: str, handler: Handler) -> None:
        segments = pattern.strip("/").split("/")
        if any(existing_method == method and existing == segments for existing_method, existing, _ in self._routes):
            raise ValueError(f"route {method} {pattern} registered twice")
        self._routes.append((method, segments, handler))

    def match(self, method: str, path: str) -> tuple[Handler, dict[str, str]] | None:
        parts = path.strip("/").split("/")
        for route_method, segments, handler in self._routes:
            if route_method != method or len(segments) != len(parts):
                continue
            params: dict[str, str] = {}
            for segment, part in zip(segments, parts, strict=True):
                if segment.startswith("{") and segment.endswith("}"):
                    if not part:
                        break
                    params[segment[1:-1]] = unquote(part)
                elif segment != part:
                    break
            else:
                return handler, params
        return None


def build_router(routes: Iterable[tuple[str, str, Handler]]) -> Router:
    router = Router()
    for method, pattern, handler in routes:
        router.add(method, pattern, handler)
    return router


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], exops: ExOpsServer):
        self.exops = exops
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, _RequestHandler)


class _RequestHandler(BaseHTTPRequestHandler):
    server: _Server
    server_version = "OperationKit"
    sys_version = ""
    timeout = 10

    def log_message(self, format: str, *args: Any) -> None:
        log.debug("%s " + format, self.address_string(), *args)

    def _send(self, status: int, data: bytes, content_type: str, *,
              csp: str | None = None, location: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if csp is not None:
            self.send_header("Content-Security-Policy", csp)
        if location is not None:
            self.send_header("Location", location)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        if len(self.headers.get_all("Host", [])) != 1:
            return False
        policy = self.server.exops.policy
        port = self.server.server_address[1]
        hosts = (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", *policy.allowed_hosts)
        return self.headers["Host"] in hosts

    def _origin_ok(self) -> bool:
        if len(self.headers.get_all("Origin", [])) > 1:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in (f"http://{self.headers['Host']}", *self.server.exops.policy.allowed_origins)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _not_allowed(self) -> None:
        self.close_connection = True
        self._json(405, {"error": "method not allowed"})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

    def _read_body(self) -> bytes | None:
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
            return None
        try:
            length = int(lengths[0]) if lengths else 0
        except ValueError:
            return None
        if length < 0 or length > self.server.exops.policy.max_body:
            return None
        body = self.rfile.read(length) if length else b""
        return body if len(body) == length else None

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            self._json(403, {"error": "forbidden host"})
            return
        try:
            split = urlsplit(self.path)
        except ValueError:
            self._json(400, {"error": "invalid request path"})
            return
        if split.scheme or split.netloc:
            self._json(400, {"error": "request path must be local"})
            return
        exops = self.server.exops
        path = split.path
        matched = exops.router.match(method, path)
        if matched is None:
            if method in ("GET", "HEAD") and not path.startswith(("/api/", "/interops/")):
                asset = exops.site.read(path, owner=exops.owner_operation_id) if exops.site is not None else None
                if asset is None and exops.static_root is not None:
                    asset = static_file(exops.static_root, path, sites=exops.sites)
                    if exops.sites and asset is None and not path.endswith("/"):
                        if static_file(exops.static_root, path + "/", sites=True) is not None:
                            location = urlunsplit(("", "", path + "/", split.query, ""))
                            self._send(308, b"", "text/plain", location=location)
                            return
                if asset is not None:
                    csp = _SITES_CSP if exops.sites and asset[1].startswith("text/html") else None
                    self._send(200, *asset, csp=csp)
                    return
            self._json(404, {"error": "not found"})
            return
        if not self._origin_ok() or self.headers.get("Sec-Fetch-Site") == "cross-site" and method == "POST":
            self._json(403, {"error": "forbidden origin"})
            return
        handler, params = matched
        req = Req(method, path, params, {key: values[0] for key, values in parse_qs(split.query).items()},
                  headers={key.lower(): value for key, value in self.headers.items()})
        try:
            if method == "POST":
                content_types = self.headers.get_all("Content-Type", [])
                if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
                    self._json(415, {"error": "content type must be application/json"})
                    return
                raw = self._read_body()
                if raw is None:
                    self.close_connection = True
                    self._json(413, {"error": "invalid body length"})
                    return
                try:
                    req.body = json.loads(raw or b"{}")
                except (ValueError, UnicodeDecodeError):
                    self._json(400, {"error": "body must be JSON"})
                    return
                if not isinstance(req.body, dict):
                    self._json(400, {"error": "body must be a JSON object"})
                    return
            result = handler(exops.owner, req)
        except Exception as error:
            response = exops.on_error(error) if exops.on_error is not None else None
            if response is None:
                log.exception("%s %s failed", method, path)
                response = 500, {"error": "internal error"}
            self._json(*response)
            return
        status, payload = result if isinstance(result, tuple) else (200, result)
        self._json(status, payload)


class ExOpsServer:
    def __init__(self, owner: Any = None, *, policy: ExposurePolicy | None = None, router: Router | None = None,
                 static_root: Path | None = None, site: PublishedSite | None = None, sites: bool = False,
                 owner_operation_id: str | None = None,
                 on_error: Callable[[Exception], tuple[int, Any] | None] | None = None):
        self.owner = owner
        self.policy = policy or ExposurePolicy()
        if router is not None and owner_operation_id is None:
            raise ValueError("owner API requires an owner_operation_id")
        self.router = router or Router()
        self.static_root = Path(static_root).absolute() if static_root is not None else None
        self.site = site
        self.sites = sites
        self.owner_operation_id = owner_operation_id
        self.on_error = on_error
        host = "127.0.0.1" if self.policy.bind_host == "localhost" else self.policy.bind_host
        self.server = _Server((host, self.policy.bind_port), self)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    @property
    def url(self) -> str:
        host = self.policy.bind_host
        return f"http://{'[' + host + ']' if ':' in host else host}:{self.port}"

    def start(self) -> ExOpsServer:
        self._thread = threading.Thread(target=self.server.serve_forever, name="operationkit-exops", daemon=True)
        self._thread.start()
        return self

    def serve_forever(self) -> None:
        self.server.serve_forever()

    def stop(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.server.shutdown()
            self._thread.join(timeout=5)
        self.server.server_close()
