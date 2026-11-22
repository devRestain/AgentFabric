"""Exercise real local HTTP without an Operation runtime or provider."""

import http.client
import json
import socket

import pytest

from operationkit.exops import ExOpsServer, ExposurePolicy, Router


@pytest.fixture
def start_server():
    servers = []

    def start(**kwargs):
        router = kwargs.pop("router", None)
        if router is None:
            router = Router()
            router.add("GET", "/api/health", lambda owner, req: {"healthy": True})
            router.add("POST", "/api/change", lambda owner, req: req.body)
        server = ExOpsServer(object(), router=router, owner_operation_id="research", **kwargs).start()
        servers.append(server)
        return server

    yield start
    for server in reversed(servers):
        server.stop()


def call(server, method="GET", path="/api/health", *, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        return response.status, json.loads(data) if data else None
    finally:
        connection.close()


def test_local_default_and_explicit_tailnet_host_origin(start_server):
    server = start_server(policy=ExposurePolicy(
        allowed_hosts=("server.example-tailnet.ts.net",),
        allowed_origins=("https://server.example-tailnet.ts.net",),
    ))
    assert call(server)[0] == 200
    assert call(server, headers={"Host": "attacker.example"})[0] == 403
    assert call(server, headers={"Origin": "https://attacker.example"})[0] == 403
    assert call(server, "POST", "/api/change", body=b'{"intent":"owner-admission"}', headers={
        "Host": "server.example-tailnet.ts.net", "Origin": "https://server.example-tailnet.ts.net",
        "Content-Type": "application/json",
    }) == (200, {"intent": "owner-admission"})
    # Forwarded headers do not authorize a Host or change the owner.
    assert call(server, headers={"Host": "attacker.example", "X-Forwarded-Host": "server.example-tailnet.ts.net"})[0] == 403


@pytest.mark.parametrize("body,content_type,status", [
    (b"{}", "text/plain", 415), (b"[]", "application/json", 400),
    (b"not json", "application/json", 400), (b"\xff", "application/json", 400),
    (b"{}", "application/json; charset=utf-8", 200),
])
def test_json_mutation_boundary(start_server, body, content_type, status):
    assert call(start_server(), "POST", "/api/change", body=body, headers={"Content-Type": content_type})[0] == status


def test_cross_site_mutation_and_framing_rejected_before_effect(start_server):
    effects = []
    router = Router()
    router.add("POST", "/api/change", lambda owner, req: effects.append(req.body))
    server = start_server(router=router, policy=ExposurePolicy(max_body=4))
    assert call(server, "POST", "/api/change", body=b"{}", headers={
        "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site",
    })[0] == 403
    assert call(server, "POST", "/api/change", body=b"12345", headers={"Content-Type": "application/json"})[0] == 413
    assert call(server, "POST", "/api/change", body=b"", headers={
        "Content-Type": "application/json", "Transfer-Encoding": "chunked",
    })[0] == 413
    with socket.create_connection(("127.0.0.1", server.port), timeout=3) as connection:
        connection.sendall((f"POST /api/change HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n"
                            "Content-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}").encode())
        assert b" 413 " in connection.recv(1024).split(b"\r\n", 1)[0]
    assert effects == []


def test_loopback_is_default_and_container_bridge_binding_is_explicit():
    assert ExposurePolicy().bind_host == "127.0.0.1"
    assert ExposurePolicy(bind_host="0.0.0.0").bind_host == "0.0.0.0"


def test_router_params_duplicates_and_owner_exception_mapping(start_server):
    router = Router()
    router.add("GET", "/api/item/{item}", lambda owner, req: req.params)
    with pytest.raises(ValueError, match="twice"):
        router.add("GET", "/api/item/{item}", lambda owner, req: None)
    assert call(start_server(router=router), path="/api/item/hello%20world") == (200, {"item": "hello world"})
    broken = Router()

    def refuse(owner, req):
        raise ValueError("Owner admission refused")

    broken.add("POST", "/api/change", refuse)
    server = start_server(router=broken, on_error=lambda error: (409, {"error": str(error)}))
    assert call(server, "POST", "/api/change", body=b"{}", headers={"Content-Type": "application/json"}) == (
        409, {"error": "Owner admission refused"})
