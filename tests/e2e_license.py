"""Local HTTPS end-to-end check of the licensing client against the real GUI.

Touches only a temporary CurrentUser certificate (root + personal store),
%LOCALAPPDATA%\\Opossum\\license-session.bin and license.json next to the binary;
both must not pre-exist. No Attach, injection, Roblox or Discord access.

    python tests\\e2e_license.py --binary ..\\native\\build-040\\Opossum.exe
"""
import argparse
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import winreg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TEMP = Path(tempfile.mkdtemp(prefix="opossum-lic-e2e-"))
os.environ["OPOSSUM_DB"] = str(TEMP / "e2e.db")
import db  # noqa: E402  (reads OPOSSUM_DB at import)
import api  # noqa: E402

PASSWORD = "e2e-unique-password"


class BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def protect(raw: bytes) -> bytes:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_string_buffer(raw, len(raw))
    source = BLOB(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    out = BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(source), "Opossum e2e", None, None, None,
                                   0x1, ctypes.byref(out)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def hwid() -> str:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        guid = winreg.QueryValueEx(key, "MachineGuid")[0]
    return hashlib.sha256(b"Opossum-HWID-v1:" + guid.encode("utf-8")).hexdigest()


def powershell(command: str) -> str:
    result = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"powershell exit {result.returncode}")
    return result.stdout.strip()


def window_titles(pid: int) -> list:
    titles = []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    prototype = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value:
                titles.append(buffer.value)
        return True

    user32.EnumWindows(prototype(collect), 0)
    return titles


class Counting(api.Handler):
    def do_POST(self):
        self.server.seen.append(self.path)
        if self.headers.get("Authorization"):
            self.server.bearer += 1
        super().do_POST()


class Server(api.Server):
    """api.Server binds the module-level handler, so swap it during construction."""

    def __init__(self, address, secret, ttl):
        self.seen = []
        self.bearer = 0
        original = api.Handler
        api.Handler = Counting
        try:
            super().__init__(address, secret, ttl)
        finally:
            api.Handler = original


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=25)
    parser.add_argument("--mode", choices=["resume", "dialog"], default="resume",
                        help="resume: cached DPAPI session; dialog: no cache, credential dialog must appear")
    args = parser.parse_args()
    binary = args.binary.resolve()
    if not binary.is_file():
        parser.error(f"{binary} not found")
    license_file = binary.parent / "license.json"
    if license_file.exists():
        parser.error("license.json already exists next to the binary; move it away first")
    appdata = Path(os.environ["LOCALAPPDATA"]) / "Opossum"
    session = appdata / "license-session.bin"
    if session.exists():
        parser.error(f"{session} already exists; move it away first")

    cer, pem, key = TEMP / "localhost.cer", TEMP / "cert.pem", TEMP / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-keyout", str(key), "-out", str(pem), "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost"],
                   check=True, capture_output=True)
    subprocess.run(["openssl", "x509", "-in", str(pem), "-out", str(cer)],
                   check=True, capture_output=True)
    subprocess.run(["certutil", "-user", "-addstore", "Root", str(cer)],
                   check=True, capture_output=True)
    thumbprint = powershell(
        f"$c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2('{cer}'); "
        "$c.Thumbprint")

    server = Server(("localhost", 0), "e2e-" + "s" * 40, 86400)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(pem), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    url = f"https://localhost:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    db.init()
    key_value = db.gen_key("e2e-order")
    assert db.redeem_key(key_value, "900001")
    assert db.register("900001", "e2e_user", PASSWORD)[1] is None
    machine = hwid()
    token, error = db.login("e2e_user", PASSWORD, machine)
    assert error is None, error

    license_file.write_text(json.dumps({"url": url}), encoding="utf-8")
    appdata.mkdir(parents=True, exist_ok=True)
    if args.mode == "resume":
        session.write_bytes(protect(json.dumps(
            {"url": url, "hwid": machine, "token": token}).encode("utf-8")))

    # Preflight: the certificate must already be trusted by an independent TLS stack.
    import urllib.request
    with urllib.request.urlopen(url + "/health", timeout=10) as response:
        print("health", response.status, response.read().decode(), flush=True)

    process = None
    try:
        process = subprocess.Popen([str(binary)], cwd=str(binary.parent))
        deadline = time.time() + args.timeout
        titles, dialog = [], []
        while time.time() < deadline and process.poll() is None:
            titles = window_titles(process.pid)
            dialog = [t for t in titles if "license" in t.lower() or "sign in" in t.lower()]
            print(int(args.timeout - (deadline - time.time())), titles, server.seen, flush=True)
            if "Opossum" in titles and not dialog:
                break
            time.sleep(0.4)
        result = {
            "mode": args.mode,
            "exit_code": process.poll(),
            "server_paths": server.seen,
            "bearer_requests": server.bearer,
            "window_titles": titles,
            "license_dialog": dialog,
            "license_file": str(license_file),
            "session_file": str(session),
        }
        print(json.dumps(result, indent=2))
        if args.mode == "resume":
            ok = (process.poll() is None and "Opossum" in titles and not dialog
                  and "/v1/verify" in server.seen and server.bearer > 0
                  and session.exists())
        else:
            ok = (process.poll() is None and bool(dialog) and "Opossum" not in titles
                  and "/v1/login" not in server.seen and not session.exists())
        print("E2E", "PASSED" if ok else "FAILED")
        return 0 if ok else 1
    finally:
        if process and process.poll() is None:
            process.kill()
            process.wait()
        server.shutdown()
        thread.join()
        server.server_close()
        license_file.unlink(missing_ok=True)
        session.unlink(missing_ok=True)
        subprocess.run(["certutil", "-user", "-delstore", "Root", thumbprint], capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
