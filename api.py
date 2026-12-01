"""Opossum licensing API. Bind locally behind an HTTPS reverse proxy."""
import base64
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dotenv import load_dotenv
load_dotenv(Path(__file__).with_name(".env"))
import db

LOG = logging.getLogger("opossum.license")
MAX_BODY = 4096
MAX_PAYLOAD = 512 * 1024 * 1024
PAYLOAD_TIMEOUT = 30
USER_AGENT = "opossum-release/1"


class Limiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def allow(self, address, login=False):
        now = time.monotonic()
        key = (address, login)
        with self.lock:
            if key not in self.entries:
                if len(self.entries) >= 4096:
                    # Do not let new addresses evict active limits and reset their budget.
                    expired = [k for k, v in self.entries.items() if not v or now - v[-1] >= 60]
                    for old in expired:
                        del self.entries[old]
                    if len(self.entries) >= 4096:
                        return False
                self.entries[key] = deque()
            hits = self.entries[key]
            while hits and now - hits[0] >= 60:
                hits.popleft()
            limit = 10 if login else 120
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


def canonical(client_version, roblox_version, payload_sha256, payload_size, payload_url):
    """Byte-exact string the client verifies: pipe separated, no padding spaces."""
    return "|".join((client_version, roblox_version, payload_sha256,
                     str(payload_size), payload_url)).encode("utf-8")


def load_private_key(raw):
    """Parse a PEM private key; only the P-256 curve (SECP256R1) is accepted."""
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except (ValueError, TypeError) as error:
        raise ValueError("invalid_signing_key") from error
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError("invalid_signing_key")
    return key


def pem_public(private):
    """SubjectPublicKeyInfo DER of the public half, used for key comparison."""
    return private.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def load_signing(key_path=None, public_path=None):
    """Load OPOSSUM_SIGNING_KEY and refuse a public key that does not match it."""
    key_path = key_path or os.getenv("OPOSSUM_SIGNING_KEY", "")
    public_path = public_path or os.getenv("OPOSSUM_SIGNING_PUB", "")
    if not key_path:
        raise ValueError("missing_signing_key")
    try:
        private = load_private_key(Path(key_path).read_bytes())
    except OSError as error:
        raise ValueError("missing_signing_key") from error
    if public_path:
        if not Path(public_path).is_file():
            raise ValueError("signing_public_mismatch")
        try:
            published = serialization.load_pem_public_key(Path(public_path).read_bytes())
            published_der = published.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        except (ValueError, TypeError, OSError) as error:
            raise ValueError("signing_public_mismatch") from error
        if published_der != pem_public(private):
            raise ValueError("signing_public_mismatch")
    return Signing(private)


PUBLIC_DIR = Path(os.getenv("OPOSSUM_PUBLIC_DIR", str(Path(__file__).resolve().parent / "public")))


def fetch_payload(url):
    """Download the payload and return (size, sha256 hex) or None on any failure."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=PAYLOAD_TIMEOUT) as response:
            if response.status != 200:
                return None
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_PAYLOAD:
                    return None
                digest.update(chunk)
    except urllib.error.HTTPError as error:
        error.close()
        return None
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return size, digest.hexdigest()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address, admin_secret, session_ttl, signing=None):
        self.admin_secret, self.session_ttl = admin_secret, session_ttl
        self.signing = signing
        self.limiter = Limiter()
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Signing:
    """ECDSA P-256 release signer; only the private half stays on the server.

    Signatures are DER encoded ECDSA over SHA-256 of the canonical line, which is
    what Windows CNG on the C++ client can verify natively.
    """

    def __init__(self, private):
        self.private = private
        self.public = private.public_key()

    def signature(self, client_version, roblox_version, payload_sha256, payload_size, payload_url):
        line = canonical(client_version, roblox_version, payload_sha256, payload_size, payload_url)
        return base64.b64encode(self.private.sign(line, ec.ECDSA(hashes.SHA256()))).decode("ascii")


class Handler(BaseHTTPRequestHandler):
    server_version = "OpossumLicense/1"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_args):
        pass  # Never log credentials, bearer tokens, keys, request paths or bodies.

    def send_json(self, status, data):
        body = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def fail(self, status, error):
        self.send_json(status, {"ok": False, "error": error})

    def send_file(self, path):
        # Auto-update download: the same host serves the payload the manifest points at.
        try:
            raw = path.read_bytes()
        except OSError:
            self.fail(404, "not_found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def body(self):
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise ValueError("invalid_framing")
        raw_length = self.headers["Content-Length"]
        if not raw_length.isascii() or not raw_length.isdecimal():
            raise ValueError("invalid_length")
        length = int(raw_length)
        if not 1 <= length <= MAX_BODY:
            raise ValueError("invalid_length")
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            raise ValueError("expected_json")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("incomplete_body")

        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate_field")
                result[key] = value
            return result

        result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(result, dict):
            raise ValueError("expected_object")
        return result

    def token(self):
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1 or not headers[0].startswith("Bearer "):
            return None
        token = headers[0][7:]
        return token if db.TOKEN_RE.fullmatch(token) else None

    def do_GET(self):
        try:
            if self.path == "/health":
                self.send_json(200, {"ok": True, "service": "opossum-license", "version": 1})
            elif self.path.startswith("/payload/"):
                name = self.path[len("/payload/"):]
                # One flat file name only, so the route cannot walk out of the folder.
                if (not name or "/" in name or "\\" in name or ".." in name
                        or len(name) > 96 or not all(ch.isalnum() or ch in "._-" for ch in name)):
                    self.fail(404, "not_found")
                    return
                if not self.server.limiter.allow(self.client_address[0]):
                    self.fail(429, "rate_limited")
                    return
                self.send_file(PUBLIC_DIR / name)
            elif self.path == "/v1/client-versions":
                if not self.server.limiter.allow(self.client_address[0]):
                    self.fail(429, "rate_limited")
                    return
                self.client_version_manifest()
            else:
                self.fail(404, "not_found")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            LOG.error("License request failed internally; request content omitted.")
            self.fail(503, "temporarily_unavailable")

    def client_version_manifest(self):
        if self.server.signing is None:
            self.fail(503, "signing_unavailable")
            return
        row = db.latest_client_version()
        if row is None:
            self.fail(404, "no_version")
            return
        self.send_json(200, {
            "client_version": row["client_version"],
            "roblox_version": row["roblox_version"],
            "payload": {"sha256": row["payload_sha256"], "size": row["payload_size"],
                        "url": row["payload_url"]},
            "signature": self.server.signing.signature(
                row["client_version"], row["roblox_version"], row["payload_sha256"],
                row["payload_size"], row["payload_url"])})

    def publish_client_version(self, body):
        if set(body) != {"client_version", "roblox_version", "payload_sha256",
                         "payload_size", "payload_url"}:
            raise ValueError("invalid_fields")
        values = (body["client_version"], body["roblox_version"], body["payload_sha256"],
                  body["payload_size"], body["payload_url"])
        if not db.valid_client_version(*values):
            raise ValueError("invalid_fields")
        if self.server.signing is None:
            self.fail(503, "signing_unavailable")
            return
        # The URL must really serve the declared bytes before anything is stored.
        remote = fetch_payload(values[4])
        if remote is None:
            self.fail(502, "payload_unavailable")
            return
        if remote != (values[3], values[2]):
            self.fail(409, "payload_mismatch")
            return
        created = db.add_client_version(*values)
        LOG.info("Published client %s for Roblox %s, %s bytes verified.", values[0], values[1], remote[0])
        self.send_json(200, {"ok": True, "id": created, "client_version": values[0]})

    # ------------------------------------------- web activation (added by keygen) ---
    # The Discord bot calls db.redeem_key/db.register with a Discord id; a key delivered
    # without Discord needs the same two steps over HTTP. Both handlers reuse db verbatim,
    # so /v1/redeem and /v1/register behave exactly like /key and /register in the bot.
    def key_owner(self, key, supplied):
        """Numeric owner id: the caller's Discord id, or one derived from the key itself."""
        if supplied is not None:
            if not db.valid_discord(supplied):
                raise ValueError("invalid_discord")
            return supplied
        # Mirrored in keygen.py. 14 hex digits + 1 stays below 2^56, i.e. below every
        # Discord snowflake, so a synthetic owner never collides with a real account id.
        return str(1 + int(db.sha(key)[:14], 16))

    def key_expiry(self, key):
        """Expiry recorded by keygen.py, or 0 when the key has none (schema unchanged)."""
        try:
            with db.conn() as connection:
                row = connection.execute("SELECT expires_at FROM keygen_meta WHERE key=?",
                                         (key,)).fetchone()
        except Exception:
            return 0  # no metadata table on this backend yet; nothing recorded
        return int(row["expires_at"] or 0) if row else 0

    def out_of_date(self, key):
        expiry = self.key_expiry(key)
        if not expiry or expiry > int(time.time()):
            return False
        self.fail(403, "key_expired")
        return True

    def activate(self, body):
        if "key" not in body or not set(body) <= {"key", "discord_id"} or \
                not isinstance(body["key"], str):
            raise ValueError("invalid_fields")
        key = body["key"].strip().upper()
        if not db.KEY_RE.fullmatch(key):
            self.fail(403, "invalid_key")
            return
        owner = self.key_owner(key, body.get("discord_id"))
        if self.out_of_date(key):
            return
        if not db.redeem_key(key, owner):
            self.fail(403, "invalid_key")  # unknown, revoked, or used by another owner
            return
        self.send_json(200, {"ok": True, "owner": owner})

    def register_account(self, body):
        required = {"key", "login", "password", "hwid"}
        if not required <= set(body) or not set(body) <= required | {"discord_id"}:
            raise ValueError("invalid_fields")
        for name in required:
            if not isinstance(body[name], str):
                raise ValueError("invalid_fields")
        key = body["key"].strip().upper()
        if not db.KEY_RE.fullmatch(key):
            self.fail(403, "invalid_key")
            return
        if not db.LOGIN_RE.fullmatch(body["login"]) or not db.valid_password(body["password"]):
            self.fail(400, "invalid_credentials")
            return
        if not db.HWID_RE.fullmatch(body["hwid"]):
            self.fail(400, "invalid_hwid")
            return
        owner = self.key_owner(key, body.get("discord_id"))
        if self.out_of_date(key):
            return
        if not db.redeem_key(key, owner):  # registering implies activating the key
            self.fail(403, "invalid_key")
            return
        bound, error = db.register(owner, body["login"], body["password"])
        if error:
            self.fail({"login_taken": 409, "already_registered": 409}.get(error, 403), error)
            return
        # db.register takes no hwid; bind this machine now so the first /v1/login from it
        # succeeds and any other machine is refused as hwid_mismatch.
        with db.conn(write=True) as connection:
            connection.execute("UPDATE accounts SET hwid=? WHERE key=? AND hwid IS NULL",
                               (body["hwid"], bound))
        self.send_json(200, {"ok": True, "login": body["login"], "owner": owner})

    def do_POST(self):
        try:
            route = self.path
            if route not in {"/admin/generate_key", "/admin/revoke", "/v1/client-versions",
                             "/v1/login", "/v1/verify", "/v1/logout",
                             "/v1/redeem", "/v1/register"}:
                self.fail(404, "not_found")
                return
            # Ignore untrusted X-Forwarded-For. Limits apply to the socket peer.
            if not self.server.limiter.allow(self.client_address[0]):
                self.fail(429, "rate_limited")
                return
            if route.startswith("/admin/") or route == "/v1/client-versions":
                supplied = self.headers.get_all("X-Admin-Secret", [])
                if len(supplied) != 1 or not hmac.compare_digest(
                        supplied[0].encode(), self.server.admin_secret.encode()):
                    self.fail(401, "unauthorized")
                    return
            body = self.body()
            if route == "/admin/generate_key":
                if set(body) != {"order_id"}:
                    raise ValueError("invalid_fields")
                self.send_json(200, {"ok": True, "key": db.gen_key(body["order_id"])})
            elif route == "/admin/revoke":
                if set(body) != {"key"} or not isinstance(body["key"], str) or \
                        not db.KEY_RE.fullmatch(body["key"].strip().upper()):
                    raise ValueError("invalid_fields")
                self.send_json(200, {"ok": True, "revoked": db.revoke(body["key"])})
            elif route == "/v1/client-versions":
                self.publish_client_version(body)
            elif route == "/v1/login":
                if set(body) != {"login", "password", "hwid"}:
                    raise ValueError("invalid_fields")
                if isinstance(body["login"], str) and len(body["login"]) <= 32:
                    if not self.server.limiter.allow(self.client_address[0], db.sha(body["login"].lower())):
                        self.fail(429, "rate_limited")
                        return
                # Never log the password or the HWID: only that an attempt arrived.
                LOG.debug("login attempt for %r", body["login"][:32] if isinstance(body["login"], str) else "?")
                token, error = db.login(body["login"], body["password"], body["hwid"], self.server.session_ttl)
                if error:
                    self.fail(403 if error in {"key_revoked", "hwid_mismatch"} else 401, error)
                else:
                    info = db.session_info(token, body["hwid"])
                    if info is None:  # A concurrent reset/revoke may invalidate a just-issued token.
                        self.fail(401, "invalid_session")
                        return
                    self.send_json(200, {"ok": True, "token": token, **info})
            elif route in {"/v1/redeem", "/v1/register"}:
                if route == "/v1/redeem":
                    self.activate(body)
                else:
                    self.register_account(body)
            else:
                if set(body) != {"hwid"} or not isinstance(body["hwid"], str) or not db.HWID_RE.fullmatch(body["hwid"]):
                    raise ValueError("invalid_fields")
                token = self.token()
                info = db.session_info(token, body["hwid"])
                if not info:
                    self.fail(401, "invalid_session")
                elif route == "/v1/logout":
                    db.logout(token, body["hwid"])
                    self.send_json(200, {"ok": True})
                else:
                    self.send_json(200, {"ok": True, **info})
        except (ValueError, UnicodeError, TypeError, RecursionError):
            self.fail(400, "invalid_request")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:
            LOG.error("License request failed internally; request content omitted.")
            self.fail(503, "temporarily_unavailable")


def main():
    secret = os.environ.get("OPOSSUM_ADMIN_SECRET", "")
    if len(secret) < 32 or secret.startswith("change_") or not secret.isascii():
        raise SystemExit("Configure OPOSSUM_ADMIN_SECRET: at least 32 random ASCII characters.")
    host = os.getenv("OPOSSUM_BIND", "127.0.0.1")
    # Loopback behind a local reverse proxy (Caddy) or 0.0.0.0 inside a container, where the
    # platform terminates TLS and forwards to the port it assigns.
    if host not in {"127.0.0.1", "localhost", "0.0.0.0"}:
        raise SystemExit("OPOSSUM_BIND must be 127.0.0.1 or 0.0.0.0.")
    port = int(os.getenv("OPOSSUM_PORT") or os.getenv("PORT") or "8840")
    ttl = int(os.getenv("OPOSSUM_SESSION_TTL", "86400"))
    if not 1 <= port <= 65535 or not 60 <= ttl <= 604800:
        raise SystemExit("Invalid port/session TTL.")
    try:
        signing = load_signing()
    except (ValueError, OSError) as error:
        raise SystemExit(f"Configure OPOSSUM_SIGNING_KEY (and OPOSSUM_SIGNING_PUB): {error}.")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    db.init()
    with Server((host, port), secret, ttl, signing) as server:
        LOG.info("License API listening on loopback port %s; game execution is not provided by this service.", port)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
