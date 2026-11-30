"""Release signing helper: create an ECDSA P-256 key pair and sign a payload manifest.

The keys are PEM files: the private one never leaves the operator machine, the
public one is embedded in the client build. Signatures are ECDSA over SHA-256 in
DER encoding, base64 encoded, because Windows CNG (BCrypt) has no Ed25519 but
supports SECP256R1 everywhere. Pass the printed signature to
POST /v1/client-versions, which recomputes and checks everything.
"""
import argparse
import hashlib
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
import api


def generate(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    private_path, public_path = directory / "signing.key", directory / "signing.pub"
    if private_path.exists() or public_path.exists():
        raise SystemExit(f"{directory} already holds a key pair; move it away first.")
    private = ec.generate_private_key(ec.SECP256R1())
    private_path.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    public_path.write_bytes(private.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    print(private_path)
    print(public_path)
    print("OPOSSUM_SIGNING_KEY=" + str(private_path))
    print("OPOSSUM_SIGNING_PUB=" + str(public_path))


def sign(payload, client_version, roblox_version, payload_url, key_path):
    payload = Path(payload)
    if not payload.is_file():
        raise SystemExit(f"Missing payload file: {payload}")
    try:
        private = api.load_private_key(Path(key_path).read_bytes())
    except (ValueError, OSError) as error:
        raise SystemExit(f"Cannot use signing key {key_path}: {error}")
    raw = payload.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    print(api.Signing(private).signature(client_version, roblox_version, digest, len(raw), payload_url))
    print(f"sha256={digest} size={len(raw)}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--generate", metavar="DIR", help="create signing.key/signing.pub in DIR")
    parser.add_argument("--sign", metavar="PAYLOAD", help="print the base64 signature of PAYLOAD")
    parser.add_argument("--private-key", default=os.getenv("OPOSSUM_SIGNING_KEY", ""),
                        help="PEM signing key file; defaults to OPOSSUM_SIGNING_KEY")
    parser.add_argument("--client-version", default="")
    parser.add_argument("--roblox-version", default="")
    parser.add_argument("--url", default="", help="payload download URL that will be published")
    args = parser.parse_args()
    if not args.generate and not args.sign:
        parser.error("--generate or --sign is required")
    if args.generate:
        generate(args.generate)
    if args.sign:
        missing = [name for name, value in (("--private-key", args.private_key),
                                            ("--client-version", args.client_version),
                                            ("--roblox-version", args.roblox_version),
                                            ("--url", args.url)) if not value]
        if missing:
            parser.error("--sign needs " + ", ".join(missing))
        sign(args.sign, args.client_version, args.roblox_version, args.url, args.private_key)


if __name__ == "__main__":
    main()
