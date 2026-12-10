import hashlib
import hmac
import json
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from operationkit.canonical import canonical, digest, sha256
from operationkit.interops import (
    MAX_FRAME,
    Unavailable,
    exchange,
    load_secret,
    receive_frame,
    request_digest,
    send_frame,
    sender_grant,
)

SECRET = b"s" * 32


class InterOpsTest(unittest.TestCase):
    def make_temp_dir(self) -> Path:
        tempdir = tempfile.TemporaryDirectory(prefix="operationkit-")
        self.addCleanup(tempdir.cleanup)
        return Path(tempdir.name)

    def test_existing_canonical_bytes_and_effective_envelope_digest(self):
        self.assertEqual(
            canonical({"z": "한글", "a": [1, True, None]}),
            '{"a":[1,true,null],"z":"한글"}'.encode(),
        )
        self.assertEqual(digest({"z": 2, "a": 1}), sha256(b'{"a":1,"z":2}'))
        self.assertEqual(
            request_digest({"sender": "research", "purpose": "consultation", "unused": "private"}, ("sender", "purpose")),
            "sha256:" + digest({"sender": "research", "purpose": "consultation"}),
        )

    def test_any_explicit_sender_can_be_authorized(self):
        grant = {"query": True, "purposes": ["consultation"]}
        grants = {"research": grant}
        self.assertEqual(sender_grant(grants, "research", "query", "consultation"), (grant, None))
        self.assertEqual(sender_grant(grants, "lemnosisland", "query", "consultation"), (None, "FORBIDDEN"))
        self.assertEqual(sender_grant(grants, "research", "intake", "consultation"), (None, "FORBIDDEN"))
        self.assertEqual(sender_grant(grants, "research", "query", "domain_task"), (None, "SCOPE_DENIED"))
        self.assertEqual(
            sender_grant({"research": {"query": True, "purposes": "consultation"}}, "research", "query", "consultation"),
            (None, "SCOPE_DENIED"),
        )

    def test_secret_is_exact_private_regular_file_not_a_link(self):
        tmp_path = self.make_temp_dir()
        path = tmp_path / "credential"
        path.write_bytes(SECRET)
        path.chmod(0o600)
        self.assertEqual(load_secret(path), SECRET)
        link = tmp_path / "link"
        link.symlink_to(path)
        with self.assertRaises((OSError, ValueError)):
            load_secret(link)
        path.chmod(0o644)
        with self.assertRaises((OSError, ValueError)):
            load_secret(path)
        path.chmod(0o600)
        path.write_bytes(SECRET + b"extra")
        with self.assertRaises((OSError, ValueError)):
            load_secret(path)
        with self.assertRaises((OSError, ValueError)):
            load_secret(tmp_path)

    def test_authenticated_frame_round_trip(self):
        left, right = socket.socketpair()
        try:
            send_frame(left, SECRET, canonical({"method": "query_admission"}))
            self.assertEqual(receive_frame(right, SECRET), {"method": "query_admission"})
        finally:
            left.close()
            right.close()

    def test_bad_signature_and_nonobject_frame_rejected(self):
        for body, signature in [(b"{}", b"x" * 32), (b"[]", None)]:
            with self.subTest(body=body, signature=signature):
                left, right = socket.socketpair()
                try:
                    sig = signature or hmac.new(SECRET, body, hashlib.sha256).digest()
                    left.sendall(struct.pack("!I", len(body)) + sig + body)
                    with self.assertRaises(ValueError):
                        receive_frame(right, SECRET)
                finally:
                    left.close()
                    right.close()

    def test_invalid_frame_length_rejected_without_reading_payload(self):
        for length in [0, 1, MAX_FRAME + 1]:
            with self.subTest(length=length):
                left, right = socket.socketpair()
                try:
                    right.settimeout(1)
                    left.sendall(struct.pack("!I", length))
                    with self.assertRaisesRegex(ValueError, "length"):
                        receive_frame(right, SECRET)
                    with self.assertRaisesRegex(ValueError, "length"):
                        send_frame(left, SECRET, b"x" * length)
                finally:
                    left.close()
                    right.close()

    def test_incomplete_frame_does_not_become_a_receipt(self):
        left, right = socket.socketpair()
        left.sendall(struct.pack("!I", 2) + b"short")
        left.close()
        try:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                receive_frame(right, SECRET)
        finally:
            right.close()

    def test_exchange_is_one_attempt_and_unavailable_is_presend(self):
        with tempfile.TemporaryDirectory(prefix="operationkit-", dir="/tmp") as directory:
            path = Path(directory) / "s"
            with self.assertRaises(Unavailable):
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
                self.assertEqual(
                    exchange(path, SECRET, canonical({"method": "admit"})),
                    {"ok": True, "result": {"receipt": "owner-only"}},
                )
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(seen, [{"method": "admit"}])

    def test_interops_does_not_require_domain_payload_names(self):
        value = {"method": "admit", "payload": {"resource": "research.note"}}
        self.assertEqual(json.loads(canonical(value)), value)


if __name__ == "__main__":
    unittest.main()
