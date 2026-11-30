"""Signed client manifest checks. Offline: a local static file server stands in for the CDN."""
import base64
import functools
import hashlib
import http.client
import http.server
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import db

MISSING = [name for name in ("dotenv", "cryptography") if importlib.util.find_spec(name) is None]


@unittest.skipIf(MISSING, "Install Opossum-sell/requirements.txt for HTTP checks")
class ClientVersionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.previous_db = db.DB_PATH
        db.DB_PATH = root / "synthetic.db"
        db.init()
        self.payload_dir = root / "payload"
        self.payload_dir.mkdir()
        private = ec.generate_private_key(ec.SECP256R1())
        self.public = private.public_key()
        key_file = root / "signing.key"
        pub_file = root / "signing.pub"
        key_file.write_bytes(private.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        pub_file.write_bytes(self.public.public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
        self.previous_env = {k: os.environ.get(k) for k in ("OPOSSUM_SIGNING_KEY", "OPOSSUM_SIGNING_PUB")}
        os.environ["OPOSSUM_SIGNING_KEY"] = str(key_file)
        os.environ["OPOSSUM_SIGNING_PUB"] = str(pub_file)

        # Static payload host; nothing is written to it after startup.
        handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                    directory=str(self.payload_dir))
        self.files = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.files.daemon_threads = True
        self.files_thread = threading.Thread(target=self.files.serve_forever, daemon=True)
        self.files_thread.start()

        import api
        self.api = api
        self.server = api.Server(("127.0.0.1", 0), "SYNTHETIC_ONLY_" + "x" * 40, 86400, api.load_signing())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        for server, thread in ((self.server, self.thread), (self.files, self.files_thread)):
            server.shutdown()
            thread.join()
            server.server_close()
        for key, value in self.previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        db.DB_PATH = self.previous_db
        self.directory.cleanup()

    def request(self, method, path, body=None, headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            client.request(method, path, None if body is None else json.dumps(body),
                           {"Content-Type": "application/json", **(headers or {})})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def publish_payload(self, name, content=b"synthetic payload"):
        (self.payload_dir / name).write_bytes(content)
        return (f"http://127.0.0.1:{self.files.server_port}/{name}",
                hashlib.sha256(content).hexdigest(), len(content))

    def entry(self, version="1.0.0", roblox="v640", content=b"synthetic payload"):
        url, digest, size = self.publish_payload(f"payload-{version}", content)
        return {"client_version": version, "roblox_version": roblox,
                "payload_sha256": digest, "payload_size": size, "payload_url": url}

    def publish(self, body, headers=None):
        return self.request("POST", "/v1/client-versions", body,
                            {"X-Admin-Secret": self.server.admin_secret, **(headers or {})})

    def test_store_and_manifest_order(self):
        first = db.add_client_version("1.0.0", "v640", "a" * 64, 12, "https://example.invalid/a.zip")
        second = db.add_client_version("1.1.0", "v641", "b" * 64, 34, "https://example.invalid/b.zip")
        self.assertEqual(db.latest_client_version()["id"], second)
        versions = db.list_client_versions()
        self.assertEqual([row["id"] for row in versions], [second, first])
        self.assertEqual(len(db.list_client_versions(limit=1)), 1)
        with self.assertRaises(ValueError):
            db.add_client_version("1.0.0", "v640", "c" * 63, 12, "https://example.invalid/a.zip")
        with self.assertRaises(ValueError):
            db.add_client_version("1.0.0", "v640", "a" * 64, 0, "ftp://example.invalid/a.zip")

    def test_manifest_is_signed_over_canonical_line(self):
        body = self.entry()
        status, published = self.publish(body)
        self.assertEqual(status, 200, published)
        self.assertEqual(db.latest_client_version()["payload_sha256"], body["payload_sha256"])

        status, manifest = self.request("GET", "/v1/client-versions")
        self.assertEqual(status, 200, manifest)
        self.assertEqual(manifest["client_version"], body["client_version"])
        self.assertEqual(manifest["roblox_version"], body["roblox_version"])
        self.assertEqual(manifest["payload"], {"sha256": body["payload_sha256"],
                                               "size": body["payload_size"],
                                               "url": body["payload_url"]})
        line = "|".join((body["client_version"], body["roblox_version"], body["payload_sha256"],
                         str(body["payload_size"]), body["payload_url"])).encode("utf-8")
        signature = base64.b64decode(manifest["signature"])
        self.public.verify(signature, line, ec.ECDSA(hashes.SHA256()))
        # ECDSA P-256 in DER: a SEQUENCE of two integers, so 66..72 bytes wide
        # (each half is 31..33 bytes plus framing).
        self.assertTrue(66 <= len(signature) <= 72, len(signature))
        self.assertEqual(signature[0], 0x30)

    def test_wrong_digest_or_size_is_rejected(self):
        body = self.entry()
        wrong_hash = dict(body, payload_sha256="0" * 64)
        self.assertEqual(self.publish(wrong_hash)[0], 409)
        wrong_size = dict(body, payload_size=body["payload_size"] + 1)
        self.assertEqual(self.publish(wrong_size)[0], 409)
        self.assertIsNone(db.latest_client_version())
        missing = dict(body, payload_url=body["payload_url"] + "-absent")
        self.assertEqual(self.publish(missing)[0], 502)
        self.assertIsNone(db.latest_client_version())
        self.assertEqual(self.publish(body)[0], 200)

    def test_admin_secret_is_required(self):
        body = self.entry()
        status, response = self.request("POST", "/v1/client-versions", body)
        self.assertEqual(status, 401)
        self.assertEqual(response["error"], "unauthorized")
        self.assertIsNone(db.latest_client_version())
        self.assertEqual(self.publish(body, {"X-Admin-Secret": "wrong"})[0], 401)

    def test_manifest_without_release_and_bad_fields(self):
        self.assertEqual(self.request("GET", "/v1/client-versions")[0], 404)
        body = self.entry()
        self.assertEqual(self.publish(dict(body, extra=True))[0], 400)
        self.assertEqual(self.publish({k: v for k, v in body.items()
                                       if k != "roblox_version"})[0], 400)
        self.assertEqual(self.publish(dict(body, payload_url="ftp://example.invalid/x"))[0], 400)

    def test_signature_fails_for_tampered_manifest(self):
        body = self.entry()
        self.assertEqual(self.publish(body)[0], 200)
        _, manifest = self.request("GET", "/v1/client-versions")
        signature = base64.b64decode(manifest["signature"])
        tampered = "|".join((manifest["client_version"], manifest["roblox_version"],
                            "f" * 64, str(manifest["payload"]["size"]),
                            manifest["payload"]["url"])).encode("utf-8")
        with self.assertRaises(InvalidSignature):
            self.public.verify(signature, tampered, ec.ECDSA(hashes.SHA256()))
        self.public.verify(signature, "|".join((
            manifest["client_version"], manifest["roblox_version"],
            manifest["payload"]["sha256"], str(manifest["payload"]["size"]),
            manifest["payload"]["url"])).encode("utf-8"), ec.ECDSA(hashes.SHA256()))


if __name__ == "__main__":
    unittest.main()
