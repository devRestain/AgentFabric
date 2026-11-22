import hashlib
import hmac
import json
import socket
import struct
import tempfile
import threading
from pathlib import Path

import pytest

from operationkit.canonical import canonical, digest, sha256
from operationkit.interops import MAX_FRAME, Unavailable, exchange, load_secret, receive_frame, request_digest, send_frame, sender_grant

SECRET = b"s" * 32


def test_existing_canonical_bytes_and_effective_envelope_digest():
    assert canonical({"z": "한글", "a": [1, True, None]}) == '{"a":[1,true,null],"z":"한글"}'.encode()
    assert digest({"z": 2, "a": 1}) == sha256(b'{"a":1,"z":2}')
    assert request_digest({"sender": "research", "purpose": "consultation", "unused": "private"}, ("sender", "purpose")) == (
        "sha256:" + digest({"sender": "research", "purpose": "consultation"}))


def test_any_explicit_sender_can_be_authorized():
    grant = {"query": True, "purposes": ["consultation"]}
    grants = {"research": grant}
    assert sender_grant(grants, "research", "query", "consultation") == (grant, None)
    assert sender_grant(grants, "hermestrace", "query", "consultation") == (None, "FORBIDDEN")
    assert sender_grant(grants, "research", "intake", "consultation") == (None, "FORBIDDEN")
    assert sender_grant(grants, "research", "query", "domain_task") == (None, "SCOPE_DENIED")
    assert sender_grant({"research": {"query": True, "purposes": "consultation"}}, "research", "query", "consultation") == (
        None, "SCOPE_DENIED")


def test_secret_is_exact_private_regular_file_not_a_link(tmp_path):
    path = tmp_path / "credential"
    path.write_bytes(SECRET)
    path.chmod(0o600)
    assert load_secret(path) == SECRET
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises((OSError, ValueError)):
        load_secret(link)
    path.chmod(0o644)
    with pytest.raises((OSError, ValueError)):
        load_secret(path)
    path.chmod(0o600)
    path.write_bytes(SECRET + b"extra")
    with pytest.raises((OSError, ValueError)):
        load_secret(path)
    with pytest.raises((OSError, ValueError)):
        load_secret(tmp_path)


def test_authenticated_frame_round_trip():
    left, right = socket.socketpair()
    try:
        send_frame(left, SECRET, canonical({"method": "query_admission"}))
        assert receive_frame(right, SECRET) == {"method": "query_admission"}
    finally:
        left.close()
        right.close()


@pytest.mark.parametrize("body,signature", [(b"{}", b"x" * 32), (b"[]", None)])
def test_bad_signature_and_nonobject_frame_rejected(body, signature):
    left, right = socket.socketpair()
    try:
        left.sendall(struct.pack("!I", len(body)) + (signature or hmac.new(SECRET, body, hashlib.sha256).digest()) + body)
        with pytest.raises(ValueError):
            receive_frame(right, SECRET)
    finally:
        left.close()
        right.close()


@pytest.mark.parametrize("length", [0, 1, MAX_FRAME + 1])
def test_invalid_frame_length_rejected_without_reading_payload(length):
    left, right = socket.socketpair()
    try:
        right.settimeout(1)
        left.sendall(struct.pack("!I", length))
        with pytest.raises(ValueError, match="length"):
            receive_frame(right, SECRET)
        with pytest.raises(ValueError, match="length"):
            send_frame(left, SECRET, b"x" * length)
    finally:
        left.close()
        right.close()


def test_incomplete_frame_does_not_become_a_receipt():
    left, right = socket.socketpair()
    left.sendall(struct.pack("!I", 2) + b"short")
    left.close()
    try:
        with pytest.raises(ValueError, match="incomplete"):
            receive_frame(right, SECRET)
    finally:
        right.close()


def test_exchange_is_one_attempt_and_unavailable_is_presend():
    with tempfile.TemporaryDirectory(prefix="operationkit-", dir="/tmp") as directory:
        path = Path(directory) / "s"
        with pytest.raises(Unavailable):
            exchange(path, SECRET, b"{}")
        seen, errors = [], []
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            listener.listen(1)
            listener.settimeout(3)

            def peer():
                try:
                    connection, _ = listener.accept()
                    with connection:
                        connection.settimeout(3)
                        seen.append(receive_frame(connection, SECRET))
                        send_frame(connection, SECRET, canonical({"ok": True, "result": {"receipt": "owner-only"}}))
                except Exception as error:
                    errors.append(error)

            worker = threading.Thread(target=peer, daemon=True)
            worker.start()
            assert exchange(path, SECRET, canonical({"method": "admit"})) == {"ok": True, "result": {"receipt": "owner-only"}}
            worker.join(timeout=5)
            assert not worker.is_alive() and errors == [] and seen == [{"method": "admit"}]


def test_interops_does_not_require_domain_payload_names():
    value = {"method": "admit", "payload": {"resource": "research.note"}}
    assert json.loads(canonical(value)) == value
