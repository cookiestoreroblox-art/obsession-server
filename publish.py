"""Publishes one release of the payload for the in-app update check.

Run it after a build, with the API reachable over HTTPS:

    python publish.py --api https://api.example.com --version 1.4.0 \
        --payload path/to/obsession-payload.dll --roblox version-2c6fd5e09aaf4cfa

The file is copied to `public/`, served at `/payload/obsession-payload.dll`, and the signed
manifest tells every Obsession.exe which payload it should be running.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import urllib.error
import urllib.request


def post(api, path, body, secret):
    request = urllib.request.Request(api.rstrip("/") + path,
                                     data=__import__("json").dumps(body).encode(),
                                     method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Admin-Secret", secret)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default=os.getenv("OPOSSUM_API_URL", ""), help="public HTTPS origin")
    parser.add_argument("--version", required=True, help="client version, e.g. 1.4.0")
    parser.add_argument("--roblox", required=True, help="Roblox client version the payload was built for")
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--public", type=Path, default=Path(__file__).with_name("public"))
    args = parser.parse_args()
    secret = os.getenv("OPOSSUM_ADMIN_SECRET", "")
    if not args.api.startswith("https://"):
        parser.error("--api must be an HTTPS origin")
    if len(secret) < 32:
        parser.error("set OPOSSUM_ADMIN_SECRET")
    raw = args.payload.read_bytes()
    args.public.mkdir(parents=True, exist_ok=True)
    target = args.public / "obsession-payload.dll"
    if args.payload.resolve() != target.resolve():
        shutil.copyfile(args.payload, target)
    url = args.api.rstrip("/") + "/payload/obsession-payload.dll"
    status, body = post(args.api, "/v1/client-versions", {
        "client_version": args.version,
        "roblox_version": args.roblox,
        "payload_sha256": hashlib.sha256(raw).hexdigest(),
        "payload_size": len(raw),
        "payload_url": url,
    }, secret)
    print(status, body)
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
