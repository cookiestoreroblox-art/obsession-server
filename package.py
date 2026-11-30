"""Create a seller ZIP from a license-required build; never include server secrets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--api", default=os.getenv("OPOSSUM_API_URL", ""),
                        help="HTTPS origin; defaults to OPOSSUM_API_URL")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("Obsession-Setup.exe"))
    parser.add_argument("--force", action="store_true", help="overwrite an existing output ZIP")
    args = parser.parse_args()
    if not args.api:
        parser.error("--api or OPOSSUM_API_URL is required")
    url = urlsplit(args.api)
    if url.scheme != "https" or not url.hostname or url.username or url.password or \
            url.query or url.fragment or url.path not in ("", "/"):
        parser.error("--api must be an HTTPS origin")
    # The installer is the product now: one file, the user picks the folder and it creates an
    # Obsession directory with every binary inside. It already carries the API url.
    setup = args.build / "Obsession-Setup.exe"
    if setup.is_file():
        if args.output.exists() and not args.force:
            parser.error("Output exists; pass --force or choose a new filename")
        raw = setup.read_bytes()
        temporary = args.output.with_name(args.output.name + ".part")
        temporary.write_bytes(raw)
        os.replace(temporary, args.output)
        args.output.with_name(args.output.name + ".sha256").write_text(
            hashlib.sha256(raw).hexdigest() + "  " + args.output.name + "\n", encoding="utf-8")
        print(f"packaged {args.output} ({len(raw)} bytes)")
        return 0
    executable = args.build / "Obsession.exe"
    # The Run button starts obsession-run.exe next to the GUI and it needs the payload DLL.
    files = [executable, args.build / "avcul-attach.exe", args.build / "obsession-run.exe",
             args.build / "obsession-payload.dll"]
    missing = [file.name for file in files if not file.is_file()]
    if missing:
        parser.error("Build these targets first: " + ", ".join(missing))
    cache = (args.build / "CMakeCache.txt").read_text(encoding="utf-8")
    if "OPOSSUM_REQUIRE_LICENSE:BOOL=ON" not in cache or b"OPOSSUM_LICENSE_REQUIRED_V1" not in executable.read_bytes():
        parser.error("Use a rebuilt -DOPOSSUM_REQUIRE_LICENSE=ON seller build, not the development binary")
    if args.output.exists() and not args.force:
        parser.error("Output exists; pass --force or choose a new ZIP filename")
    # Complete archive first; publish with an exclusive same-directory hard link.
    # This needs a filesystem with hard-link support (NTFS/ext4), never a partial ZIP.
    handle, temporary = tempfile.mkstemp(prefix=".obsession-package-", suffix=".tmp", dir=args.output.parent)
    try:
        with os.fdopen(handle, "wb") as stream, zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            hashes = {}
            for file in files:
                raw = file.read_bytes()
                archive.writestr(file.name, raw)
                hashes[file.name] = hashlib.sha256(raw).hexdigest()
            archive.writestr("license.json", json.dumps({"url": args.api.rstrip("/")}, indent=2) + "\n")
            archive.writestr("manifest.json", json.dumps({"files": hashes, "license_required": True,
                "independent_roblox_execution": True}, indent=2) + "\n")
            archive.writestr("README.txt",
                "Obsession: register with /registration in the seller's Discord bot, then run Obsession.exe.\n"
                "Use a unique Obsession password, not your Roblox/Discord/Windows password.\n"
                "Windows x64 and Microsoft Visual C++ 2015-2022 x64 Redistributable are required.\n"
                "Run executes through Obsession's own loader (obsession-run.exe); keep every file in the ZIP together.\n"
                "Do not rename or move obsession-run.exe or obsession-payload.dll away from Obsession.exe.\n")
        if args.force:
            os.replace(temporary, args.output)  # Atomic same-directory swap of a complete ZIP.
        else:
            os.link(temporary, args.output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print("Created", args.output, "(licensing client package; not an independent Roblox executor)")
    if url.hostname.endswith("example.com"):
        print("WARNING: license.json still points at", args.api, "- repackage with the real HTTPS domain.")


if __name__ == "__main__":
    main()
