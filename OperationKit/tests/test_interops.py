import hashlib
import hmac
import json
import math
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from operationkit.canonical import canonical, digest, sha256
from operationkit.interops import (
    MAX_FRAME,
    StrictDecodeError,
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
        value = {"method": "query_admission", "value": 1.5}
        left, right = socket.socketpair()
        with left, right:
            send_frame(left, SECRET, canonical(value))
            self.assertEqual(receive_frame(right, SECRET, strict=True), value)

    def test_strict_decode_rejects_values_still_accepted_by_default(self):
        for body, expected in (
            (b'{"data":{"n":1,"n":2}}', {"data": {"n": 2}}),
            (b'{"n":NaN}', None),
            (b'{"n":Infinity}', {"n": math.inf}),
            (b'{"n":-Infinity}', {"n": -math.inf}),
            (b'{"n":1e400}', {"n": math.inf}),
        ):
            with self.subTest(body=body):
                left, right = socket.socketpair()
                with left, right:
                    send_frame(left, SECRET, body)
                    with self.assertRaises(StrictDecodeError) as caught:
                        receive_frame(right, SECRET, strict=True)
                    self.assertEqual(
                        str(caught.exception),
                        "InterOps frame must contain an object with unique keys and finite numbers",
                    )
                    self.assertIsNone(caught.exception.__context__)
                    send_frame(left, SECRET, body)
                    value = receive_frame(right, SECRET)
                    if expected is None:
                        self.assertTrue(math.isnan(value["n"]))
                    else:
                        self.assertEqual(value, expected)

    def test_strict_decode_maps_parser_recursion_to_the_refusal_error(self):
        left, right = socket.socketpair()
        with left, right:
            send_frame(left, SECRET, b"{}")
            with patch("operationkit.interops.strict_loads", side_effect=RecursionError):
                with self.assertRaises(StrictDecodeError):
                    receive_frame(right, SECRET, strict=True)

    def test_bad_signature_and_nonobject_frame_rejected(self):
        for body, signature, diagnostic in (
            (b'{"n":NaN}', b"x" * 32, "signature"), (b"[]", None, "must contain an object"),
        ):
            with self.subTest(body=body):
                left, right = socket.socketpair()
                with left, right:
                    sig = signature or hmac.new(SECRET, body, hashlib.sha256).digest()
                    left.sendall(struct.pack("!I", len(body)) + sig + body)
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        receive_frame(right, SECRET, strict=True)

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
                        for _ in range(2):
                            connection, _ = listener.accept()
                            with connection:
                                connection.settimeout(3)
                                seen.append(receive_frame(connection, SECRET))
                                send_frame(connection, SECRET, b'{"ok":false,"ok":true}')
                    except Exception as error:
                        errors.append(error)

                worker = threading.Thread(target=peer, daemon=True)
                worker.start()
                request = canonical({"method": "admit"})
                self.assertEqual(exchange(path, SECRET, request), {"ok": True})
                with self.assertRaises(StrictDecodeError):
                    exchange(path, SECRET, request, strict=True)
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(seen, [{"method": "admit"}] * 2)

    def test_interops_does_not_require_domain_payload_names(self):
        value = {"method": "admit", "payload": {"resource": "research.note"}}
        self.assertEqual(json.loads(canonical(value)), value)


if __name__ == "__main__":
    unittest.main()
