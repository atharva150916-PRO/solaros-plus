#!/usr/bin/python3
"""Verify the finished ARM64 ISO and package 100 MiB parts with its joiner.

Run inside the builder with this repository mounted at /work. Importing this
module does not read an ISO or create output; tests use temporary tiny files.
"""
import hashlib
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ISO_NAME = "SolarOS-Plus-0.2.0-preview-arm64.iso"
ISO = Path("/image-build/arm64") / ISO_NAME
OUTPUT = ROOT / "dist/arm64-parts"
JOINERS = ROOT / "scripts/joiner-arm64"
PART_SIZE = 100 * 1024 * 1024
REQUIRED = ("Join-SolarOS.cmd", "Join-SolarOS.ps1", "join.sh", "README.txt")


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def write_text(path, text):
    path.write_text(text, encoding="ascii")
    path.chmod(0o644)


def split_release(iso=ISO, out=OUTPUT, joiners=JOINERS, part_size=PART_SIZE):
    iso, out, joiners = Path(iso), Path(out), Path(joiners)
    if iso.name != ISO_NAME:
        raise ValueError("Expected ARM64 ISO named " + ISO_NAME)
    if part_size <= 0:
        raise ValueError("Part size must be positive")
    size = iso.stat().st_size
    if size <= 0 or (size + part_size - 1) // part_size > 999:
        raise ValueError("ISO must be nonempty and fit in at most 999 parts")
    checksum = iso.with_name(iso.name + ".sha256")
    fields = checksum.read_text(encoding="ascii").split()
    if not fields or not re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]):
        raise ValueError("Invalid ISO SHA256 sidecar: " + str(checksum))
    expected = fields[0].lower()
    if digest(iso) != expected:
        raise RuntimeError("ISO checksum failed; no parts were created")
    for name in REQUIRED:
        if not (joiners / name).is_file():
            raise FileNotFoundError("Missing ARM64 joiner: " + str(joiners / name))
    # Refuse to reuse any earlier output folder or replace an existing part.
    out.mkdir(parents=True, mode=0o755, exist_ok=False)
    complete = hashlib.sha256()
    parts = []
    with iso.open("rb") as source:
        index = 1
        while source.tell() < size:
            target = out / (iso.name + ".part%03d" % index)
            part_hash = hashlib.sha256()
            remaining = min(part_size, size - source.tell())
            length = remaining
            with target.open("xb") as output:
                while remaining:
                    block = source.read(min(1024 * 1024, remaining))
                    if not block:
                        raise RuntimeError("Source ISO changed or was truncated during splitting")
                    output.write(block)
                    part_hash.update(block)
                    complete.update(block)
                    remaining -= len(block)
            target.chmod(0o644)
            if target.stat().st_size != length or digest(target) != part_hash.hexdigest():
                raise RuntimeError("Part write verification failed: " + str(target))
            parts.append((target.name, length, part_hash.hexdigest()))
            index += 1
        if source.read(1) or complete.hexdigest() != expected:
            raise RuntimeError("Reconstructed ISO checksum mismatch; source changed")
    manifest_name = iso.stem + ".manifest.txt"
    manifest = "SOLAROS-ISO-PARTS 1\nISO %s %d %s\n" % (iso.name, size, expected)
    manifest += "".join("PART %s %d %s\n" % part for part in parts)
    write_text(out / manifest_name, manifest)
    write_text(out / (iso.name + ".sha256"), expected + "  " + iso.name + "\n")
    bundle = out / (iso.stem + "-joiner.zip")
    with zipfile.ZipFile(bundle, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in REQUIRED + (manifest_name,):
            data = (joiners / name).read_bytes() if name in REQUIRED else manifest.encode("ascii")
            if name.endswith((".cmd", ".ps1", ".txt")):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            mode = 0o100755 if name.endswith((".cmd", ".sh")) else 0o100644
            entry.external_attr = mode << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    bundle.chmod(0o644)
    write_text(out / (bundle.name + ".sha256"), digest(bundle) + "  " + bundle.name + "\n")
    print("Verified", len(parts), "ARM64 parts,", size, "bytes; reconstructed SHA256", expected)
    print("Joiner", bundle)
    return {"parts": parts, "manifest": out / manifest_name, "bundle": bundle, "sha256": expected, "size": size}


def main():
    split_release()


if __name__ == "__main__":
    main()
