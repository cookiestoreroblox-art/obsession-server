"""Shared licensing store for the Discord bot and HTTP API; no game runtime.

Two backends behind one interface: a local SQLite file (development, tests) and a remote
libSQL/Turso database over HTTPS, which a free container host can reach without a disk.
Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN to use the remote one.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
import urllib.error
import urllib.request

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("OPOSSUM_DB", "opossum.db"))
if not DB_PATH.is_absolute():
    DB_PATH = BASE / DB_PATH
TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", "").strip()
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "").strip()
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
KEY_RE = re.compile(r"(?:OBSENS|OPSM)-(?:[A-Z2-9]{5}-){3}[A-Z2-9]{5}\Z")
LOGIN_RE = re.compile(r"[A-Za-z0-9_]{3,32}\Z")
HWID_RE = re.compile(r"[0-9a-f]{64}\Z")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
VERSION_RE = re.compile(r"[0-9A-Za-z._+-]{1,64}\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
URL_RE = re.compile(r"https?://[^\s|]{1,512}\Z")

# Tables differ per backend only in the autoincrement syntax.
CREATE_TABLES = [
    """CREATE TABLE IF NOT EXISTS keys(
        key TEXT PRIMARY KEY, order_id TEXT UNIQUE, discord_id TEXT,
        redeemed_at INTEGER, revoked INTEGER DEFAULT 0, created_at INTEGER)""",
    """CREATE TABLE IF NOT EXISTS accounts(
        key TEXT PRIMARY KEY REFERENCES keys(key), discord_id TEXT,
        login TEXT UNIQUE COLLATE NOCASE, pw_hash TEXT, hwid TEXT,
        token_hash TEXT, last_reset INTEGER DEFAULT 0, created_at INTEGER,
        session_expires_at INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS account_token_idx ON accounts(token_hash)",
    "CREATE INDEX IF NOT EXISTS key_owner_idx ON keys(discord_id)",
    """CREATE TABLE IF NOT EXISTS client_versions(
        id {serial} PRIMARY KEY, client_version TEXT NOT NULL,
        roblox_version TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
        payload_size INTEGER NOT NULL, payload_url TEXT NOT NULL,
        created_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS client_version_order_idx ON client_versions(id DESC)",
]


# Both backends raise sqlite3.IntegrityError for a unique constraint, so callers catch one type.
IntegrityError = sqlite3.IntegrityError


def use_remote():
    return bool(TURSO_DATABASE_URL and TURSO_AUTH_TOKEN)


# ------------------------------------------------------------------ libSQL ---
def _turso_endpoint():
    url = TURSO_DATABASE_URL
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    return url.rstrip("/") + "/v2/pipeline"


def _encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": "1" if value else "0"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, (bytes, bytearray)):
        return {"type": "blob", "base64": base64.b64encode(bytes(value)).decode()}
    return {"type": "text", "value": str(value)}


def _decode(cell):
    kind = cell.get("type")
    value = cell.get("value")
    if kind == "null":
        return None
    if kind == "integer":
        return int(value)
    if kind == "float":
        return float(value)
    if kind == "blob":
        return base64.b64decode(cell.get("base64", ""))
    return value


class _Result:
    """Just enough of a DB-API cursor for the queries in this module."""

    def __init__(self, columns, rows, affected, last_id):
        self._rows = [dict(zip(columns, [_decode(cell) for cell in row])) for row in rows]
        self._index = 0
        self.rowcount = affected
        self.lastrowid = last_id

    def fetchone(self):
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    def fetchall(self):
        rows = self._rows[self._index:]
        self._index = len(self._rows)
        return rows


def _remote(sql, params=()):
    body = {"requests": [
        {"type": "execute", "stmt": {"sql": sql,
                                     "args": [_encode(value) for value in params],
                                     "named_args": []}},
        {"type": "close"},
    ]}
    request = urllib.request.Request(_turso_endpoint(), data=json.dumps(body).encode(), method="POST")
    request.add_header("Authorization", "Bearer " + TURSO_AUTH_TOKEN)
    request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", "obsession-license/1")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as failure:
        detail = failure.read().decode(errors="replace")[:300]
        raise RuntimeError(f"turso http {failure.code}: {detail}") from None
    except urllib.error.URLError as failure:
        raise RuntimeError(f"turso unreachable: {failure.reason}") from None
    first = payload["results"][0]
    if first.get("type") == "error":
        message = first.get("error", {}).get("message", "sql error")
        if "UNIQUE" in message.upper():
            raise sqlite3.IntegrityError(message)
        raise RuntimeError(message)
    result = first["response"]["result"]
    columns = [column["name"] for column in result.get("cols", [])]
    rows = result.get("rows", [])
    return _Result(columns, rows, result.get("affected_row_count", 0),
                   int(result.get("last_insert_rowid") or 0))


class _RemoteConn:
    def execute(self, sql, params=()):
        return _remote(sql, params)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@contextmanager
def conn(write=False):
    if use_remote():
        connection = _RemoteConn()
        try:
            yield connection
        except BaseException:
            raise
        return
    connection = sqlite3.connect(str(DB_PATH), timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def init():
    if not use_remote():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(DB_PATH), timeout=10)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
    with conn(write=True) as connection:
        for statement in CREATE_TABLES:
            if "{serial}" in statement:
                serial = "INTEGER PRIMARY KEY AUTOINCREMENT" if not use_remote() \
                    else "INTEGER PRIMARY KEY"
                statement = statement.replace("id {serial} PRIMARY KEY", "id " + serial)
            connection.execute(statement)
        try:
            connection.execute("SELECT session_expires_at FROM accounts LIMIT 1")
        except (RuntimeError, sqlite3.OperationalError):
            connection.execute(
                "ALTER TABLE accounts ADD COLUMN session_expires_at INTEGER NOT NULL DEFAULT 0")


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + ":" + digest.hex()


def check_pw(pw, stored):
    try:
        salt, expected = stored.split(":")
        if len(salt) != 32 or len(expected) != 128:
            return False
        actual = hashlib.scrypt(pw.encode("utf-8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except (ValueError, TypeError, AttributeError):
        return False


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def valid_discord(value):
    return isinstance(value, str) and 1 <= len(value) <= 20 and \
        value.isascii() and value.isdecimal() and 0 < int(value) < 2**64


def valid_password(value):
    return isinstance(value, str) and 6 <= len(value) <= 128 and "\0" not in value


def gen_key(order_id=None):
    if order_id is not None and (not isinstance(order_id, str) or
            not 1 <= len(order_id) <= 128 or any(ord(ch) < 32 for ch in order_id)):
        raise ValueError("invalid_order_id")
    if order_id is not None:
        with conn() as connection:
            row = connection.execute("SELECT key FROM keys WHERE order_id=?", (order_id,)).fetchone()
            if row:
                return row["key"]
    for _ in range(8):
        key = "OBSENS-" + "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4))
        try:
            with conn(write=True) as connection:
                connection.execute("INSERT INTO keys(key,order_id,created_at) VALUES(?,?,?)",
                                   (key, order_id, int(time.time())))
            return key
        except IntegrityError:
            # Either this key already exists (retry) or the order is already served; the remote
            # backend cannot tell us which, so both are checked before giving up.
            with conn() as connection:
                if order_id is not None:
                    row = connection.execute("SELECT key FROM keys WHERE order_id=?",
                                             (order_id,)).fetchone()
                    if row:
                        return row["key"]
                if connection.execute("SELECT 1 FROM keys WHERE key=?", (key,)).fetchone():
                    continue
            raise
    raise RuntimeError("key_generation_failed")


def redeem_key(key, discord_id):
    if not isinstance(key, str) or not valid_discord(discord_id):
        return False
    key = key.strip().upper()
    if not KEY_RE.fullmatch(key):
        return False
    now = int(time.time())
    # The readable key is deleted from the table: only its hash stays, so a leaked database
    # never shows usable keys. One conditional UPDATE keeps that atomic on a remote database,
    # where there is no interactive transaction to hold.
    with conn(write=True) as connection:
        claimed = connection.execute(
            """UPDATE keys SET key=?,discord_id=?,redeemed_at=?
               WHERE key IN (?,?) AND discord_id IS NULL AND revoked=0""",
            (sha(key), discord_id, now, key, sha(key))).rowcount
    if claimed:
        return True
    with conn() as connection:
        row = connection.execute("SELECT discord_id,revoked FROM keys WHERE key IN (?,?)",
                                 (key, sha(key))).fetchone()
    if not row or row["revoked"]:
        return False
    # Spent key: only the owner who activated it can ask for the package again.
    return row["discord_id"] == discord_id


def register(discord_id, login, password):
    if not valid_discord(discord_id):
        return None, "invalid_discord"
    if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
        return None, "invalid_login"
    if not valid_password(password):
        return None, "invalid_password"
    password_hash = hash_pw(password)
    with conn() as connection:
        if connection.execute("SELECT 1 FROM accounts WHERE discord_id=?",
                              (discord_id,)).fetchone():
            return None, "already_registered"
        key = connection.execute("""SELECT key FROM keys WHERE discord_id=? AND revoked=0
            AND key NOT IN (SELECT key FROM accounts) ORDER BY created_at,key LIMIT 1""",
            (discord_id,)).fetchone()
    if not key:
        return None, "no_key"
    try:
        with conn(write=True) as connection:
            connection.execute(
                "INSERT INTO accounts(key,discord_id,login,pw_hash,created_at) VALUES(?,?,?,?,?)",
                (key["key"], discord_id, login, password_hash, int(time.time())))
    except IntegrityError:
        return None, "login_taken"
    return key["key"], None


def reset_hwid(discord_id, cooldown_h):
    if not valid_discord(discord_id) or type(cooldown_h) is not int or not 0 <= cooldown_h <= 8760:
        raise ValueError("invalid_reset_parameters")
    now = int(time.time())
    with conn() as connection:
        rows = connection.execute("""SELECT a.last_reset FROM accounts a JOIN keys k USING(key)
            WHERE a.discord_id=? AND k.revoked=0""", (discord_id,)).fetchall()
    if not rows:
        return "no_account"
    left = max(row["last_reset"] or 0 for row in rows) + cooldown_h * 3600 - now
    if cooldown_h and left > 0:
        return f"cooldown:{left}"
    with conn(write=True) as connection:
        connection.execute(
            """UPDATE accounts SET hwid=NULL,token_hash=NULL,session_expires_at=0,last_reset=?
               WHERE discord_id=? AND key IN (SELECT key FROM keys WHERE revoked=0)""",
            (now, discord_id))
    return "ok"


def revoke(key):
    key = key.strip().upper()
    digest = sha(key)
    with conn(write=True) as connection:
        # Accept both a fresh readable key and a spent one, which is stored hashed.
        changed = connection.execute("UPDATE keys SET revoked=1 WHERE key IN (?,?)",
                                     (key, digest)).rowcount
        connection.execute("UPDATE accounts SET token_hash=NULL,session_expires_at=0 WHERE key IN (?,?)",
                           (key, digest))
    return bool(changed)


def login(login_, password, hwid, ttl=86400):
    if not isinstance(login_, str) or not LOGIN_RE.fullmatch(login_) or \
            not valid_password(password) or not isinstance(hwid, str) or not HWID_RE.fullmatch(hwid):
        return None, "invalid_credentials"
    if type(ttl) is not int or not 60 <= ttl <= 604800:
        raise ValueError("invalid_session_ttl")
    with conn() as connection:
        account = connection.execute("SELECT * FROM accounts WHERE login=?", (login_,)).fetchone()
    if not account:
        hash_pw(password)  # Keep the unknown-login path computationally expensive too.
        return None, "invalid_credentials"
    if not check_pw(password, account["pw_hash"]):
        return None, "invalid_credentials"
    token = secrets.token_urlsafe(32)
    with conn(write=True) as connection:
        current = connection.execute("""SELECT a.*,k.revoked FROM accounts a JOIN keys k USING(key)
            WHERE a.key=?""", (account["key"],)).fetchone()
        if not current or current["pw_hash"] != account["pw_hash"]:
            return None, "invalid_credentials"
        if current["revoked"]:
            return None, "key_revoked"
        if current["hwid"] and not hmac.compare_digest(current["hwid"], hwid):
            return None, "hwid_mismatch"
        connection.execute("UPDATE accounts SET hwid=?,token_hash=?,session_expires_at=? WHERE key=?",
                           (hwid, sha(token), int(time.time()) + ttl, current["key"]))
    return token, None


def session_info(token, hwid):
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token) or \
            not isinstance(hwid, str) or not HWID_RE.fullmatch(hwid):
        return None
    with conn() as connection:
        row = connection.execute("""SELECT a.login,a.hwid,a.session_expires_at,k.revoked
            FROM accounts a JOIN keys k USING(key) WHERE a.token_hash=?""", (sha(token),)).fetchone()
    if row and not row["revoked"] and row["session_expires_at"] > int(time.time()) and \
            row["hwid"] and hmac.compare_digest(row["hwid"], hwid):
        return {"login": row["login"], "expires_at": row["session_expires_at"]}
    return None


def verify(token, hwid):
    return session_info(token, hwid) is not None


def logout(token, hwid):
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token) or \
            not isinstance(hwid, str) or not HWID_RE.fullmatch(hwid):
        return False
    with conn(write=True) as connection:
        return bool(connection.execute("""UPDATE accounts SET token_hash=NULL,session_expires_at=0
            WHERE token_hash=? AND hwid=?""", (sha(token), hwid)).rowcount)


def has_active_key(discord_id):
    with conn() as connection:
        return connection.execute("SELECT 1 FROM keys WHERE discord_id=? AND revoked=0 LIMIT 1",
                                  (discord_id,)).fetchone() is not None


def usage_stats():
    """Aggregate counters for /stats: no keys, logins or tokens leave the database."""
    now = int(time.time())
    with conn() as connection:
        row = connection.execute("""SELECT
            (SELECT COUNT(*) FROM keys) AS keys_total,
            (SELECT COUNT(*) FROM keys WHERE discord_id IS NOT NULL AND revoked=0) AS keys_active,
            (SELECT COUNT(*) FROM accounts) AS accounts,
            (SELECT COUNT(*) FROM accounts
                WHERE token_hash IS NOT NULL AND session_expires_at>?) AS sessions""",
            (now,)).fetchone()
    return {name: int(row[name] or 0)
            for name in ("keys_total", "keys_active", "accounts", "sessions")}


def account_status(discord_id, cooldown_h):
    """One account summary for /stats; deliberately free of hashes, tokens and keys."""
    if not valid_discord(discord_id) or type(cooldown_h) is not int or not 0 <= cooldown_h <= 8760:
        raise ValueError("invalid_status_request")
    with conn() as connection:
        row = connection.execute("""SELECT a.login,a.hwid,a.last_reset,k.revoked
            FROM accounts a JOIN keys k USING(key) WHERE a.discord_id=?
            ORDER BY a.created_at DESC,a.login LIMIT 1""", (discord_id,)).fetchone()
        has_key = connection.execute("SELECT 1 FROM keys WHERE discord_id=? AND revoked=0 LIMIT 1",
                                     (discord_id,)).fetchone() is not None
    if row is None:
        return {"key": has_key, "login": None, "bound": False, "revoked": False,
                "next_reset": 0}
    last = int(row["last_reset"] or 0)
    return {"key": has_key and not row["revoked"], "login": row["login"],
            "bound": bool(row["hwid"]), "revoked": bool(row["revoked"]),
            "next_reset": last + cooldown_h * 3600 if last else 0}


def valid_client_version(client_version, roblox_version, payload_sha256,
                         payload_size, payload_url):
    return isinstance(client_version, str) and VERSION_RE.fullmatch(client_version) and \
        isinstance(roblox_version, str) and VERSION_RE.fullmatch(roblox_version) and \
        isinstance(payload_sha256, str) and SHA256_RE.fullmatch(payload_sha256) and \
        type(payload_size) is int and 0 < payload_size <= 2**31 - 1 and \
        isinstance(payload_url, str) and URL_RE.fullmatch(payload_url) is not None


def add_client_version(client_version, roblox_version, payload_sha256, payload_size, payload_url):
    """Store one signed manifest entry; the payload itself is verified by the caller."""
    if not valid_client_version(client_version, roblox_version, payload_sha256, payload_size, payload_url):
        raise ValueError("invalid_client_version")
    with conn(write=True) as connection:
        row = connection.execute("""INSERT INTO client_versions(client_version,roblox_version,
            payload_sha256,payload_size,payload_url,created_at) VALUES(?,?,?,?,?,?) RETURNING id""",
            (client_version, roblox_version, payload_sha256, payload_size, payload_url,
             int(time.time()))).fetchone()
    return int(row["id"])


def latest_client_version():
    """Newest manifest entry, or None while no release has been published."""
    with conn() as connection:
        row = connection.execute("""SELECT id,client_version,roblox_version,payload_sha256,
            payload_size,payload_url,created_at FROM client_versions ORDER BY id DESC LIMIT 1""").fetchone()
    return dict(row) if row else None


def list_client_versions(limit=50):
    """Newest-first history, newest entry included."""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("invalid_limit")
    with conn() as connection:
        rows = connection.execute("""SELECT id,client_version,roblox_version,payload_sha256,
            payload_size,payload_url,created_at FROM client_versions ORDER BY id DESC LIMIT ?""",
            (limit,)).fetchall()
    return [dict(row) for row in rows]
