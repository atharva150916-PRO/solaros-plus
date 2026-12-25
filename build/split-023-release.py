#!/usr/bin/python3
r"""Verify and split a finished SolarOS+ 0.2.3 ISO; never build or install it.

Example inside the Linux image builder:
  python3 /work/build/split-023-release.py --arch arm64 \
    --iso /image-build/arm64/SolarOS-Plus-0.2.3-preview-arm64.iso \
    --output /work/dist/0.2.3/arm64-parts

Requires the ISO's adjacent .sha256 sidecar. Output is published only after
all parts, their reconstructed hash, and the architecture-specific joiner ZIP
have been verified. An existing output path is never reused or overwritten.
"""
import argparse
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.3"
PART_SIZE = 100 * 1024 * 1024
BLOCK_SIZE = 1024 * 1024
REQUIRED = ("Join-SolarOS.cmd", "Join-SolarOS.ps1", "join.sh", "README.txt")
ARCHITECTURES = ("amd64", "arm64")


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(BLOCK_SIZE), b""):
            value.update(block)
    return value.hexdigest()


def iso_name(arch):
    if arch not in ARCHITECTURES:
        raise ValueError("Architecture must be amd64 or arm64")
    return "SolarOS-Plus-%s-preview-%s.iso" % (VERSION, arch)


def expected_checksum(iso):
    sidecar = iso.with_name(iso.name + ".sha256")
    with sidecar.open("rb") as source:
        raw = source.read(4097)
    if len(raw) > 4096:
        raise ValueError("ISO SHA256 sidecar is unexpectedly large")
    text = raw.decode("ascii").strip()
    match = re.fullmatch(r"([0-9a-fA-F]{64})(?: [ *](.+))?", text)
    if not match or (match[2] is not None and match[2] not in {iso.name, str(iso.absolute())}):
        raise ValueError("ISO SHA256 sidecar must contain one entry for this ISO")
    return match[1].lower()


def joiner_contents(arch, count):
    """Retarget the corrected Windows 7 and shell templates, not old manifests."""
    name = iso_name(arch)
    stem = name[:-4]
    old_stem = "SolarOS-Plus-0.2.0-preview-" + arch
    templates = ROOT / "scripts" / ("joiner" if arch == "amd64" else "joiner-arm64")
    files = {}
    for filename in REQUIRED[:-1]:
        text = (templates / filename).read_text(encoding="ascii")
        if old_stem not in text:
            raise ValueError("Unexpected joiner template filename: " + filename)
        text = text.replace(old_stem, stem)
        if "0.2.0" in text:
            raise ValueError("A stale release name remains in " + filename)
        files[filename] = text
    # These templates match the AMD64 win7-v2 and ARM64 corrected ZIPs.
    # Clear() is public on .NET 2.0/3.5; HashAlgorithm.Dispose() is not.
    powershell = files["Join-SolarOS.ps1"]
    if "$algorithm.Clear()" not in powershell or ".Dispose(" in powershell:
        raise ValueError("Windows joiner lost its .NET 2.0/3.5 cleanup compatibility")
    files["README.txt"] = """SolarOS+ {version} Preview - {arch} ISO joiner

Download this joiner ZIP and ALL {count} numbered .iso.partNNN files for
SolarOS+ {version} {arch}. Each part is at most 100 MiB (104857600 bytes).
Parts from older releases or another architecture cannot be mixed in.

1. Extract ALL files from the joiner ZIP into a normal folder. Do not run
   the joiner while viewing the ZIP. Keep the .ps1 and manifest with it.
2. Put every numbered part together in that extracted folder. Alternatively,
   leave all parts together in its parent folder or your Downloads folder.
3. Windows 7 or Windows 10: double-click Join-SolarOS.cmd.
   macOS or Linux: open Terminal in the extracted folder and run sh join.sh.

The verified result is {name} in the folder containing the parts.
Existing ISO files are never overwritten. The scripts check every part and
then the complete ISO against the SHA256 manifest. Original parts remain.

Keep at least one ADDITIONAL full ISO size free on the parts folder's drive,
plus working space. Parts and the assembled ISO together occupy about twice
the full ISO size; the manifest's ISO line gives the exact byte count.

Missing, incomplete or corrupt parts must be downloaded again. Error messages
show the checked folder or failing file path. These are raw numbered pieces:
do not unzip, rename or open the parts. Only the assembled .iso can boot.

Optional explicit parts folder (paths with spaces are supported):
Windows: Join-SolarOS.cmd -PartsDirectory "D:\\My Downloads\\SolarOS"
macOS/Linux: sh join.sh "/path/to/My Downloads/SolarOS"

Windows uses PowerShell 2.0 and streaming SHA256 available on Windows 7, and
also supports Windows 10; no additional Windows programs are required.
The process-scoped execution-policy option does not change saved settings.
macOS/Linux require sha256sum or shasum and standard shell utilities.
""".format(version=VERSION, arch=arch.upper(), count=count, name=name)
    return files


def write_text(path, text):
    with path.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(text)
    path.chmod(0o644)


def publish_directory(staging, output):
    """Atomically publish a directory, refusing even a racing empty target."""
    if os.name == "nt":
        # Windows rename refuses an existing destination, including directories.
        os.rename(staging, output)
        return
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        rename = getattr(library, "renameat2", None)
        if rename is None:
            raise RuntimeError("Atomic no-replace publication requires renameat2 on this builder")
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        result = rename(-100, os.fsencode(staging), -100, os.fsencode(output), 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        rename = getattr(library, "renamex_np", None)
        if rename is None:
            raise RuntimeError("Atomic no-replace publication is unavailable")
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        result = rename(os.fsencode(staging), os.fsencode(output), 4)  # RENAME_EXCL
    else:
        raise RuntimeError("Atomic no-replace publication is unsupported on this builder")
    if result:
        code = ctypes.get_errno()
        if code in (errno.EEXIST, errno.ENOTEMPTY):
            raise FileExistsError(code, "Output already exists; refusing to overwrite", str(output))
        raise OSError(code, os.strerror(code), str(output))


def split_release(arch, iso, output, *, part_size=PART_SIZE):
    iso, output = Path(iso).absolute(), Path(output).absolute()
    if iso.name != iso_name(arch):
        raise ValueError("Expected ISO named " + iso_name(arch))
    if isinstance(part_size, bool) or not isinstance(part_size, int) or not 0 < part_size <= PART_SIZE:
        raise ValueError("Part size must be a positive integer no larger than 100 MiB")
    if output.exists() or output.is_symlink():
        raise FileExistsError("Output already exists; refusing to overwrite: " + str(output))
    if not iso.is_file():
        raise ValueError("ISO must be a regular file")
    size = iso.stat().st_size
    count = (size + part_size - 1) // part_size
    if size <= 0 or count > 999:
        raise ValueError("ISO must be nonempty and fit in at most 999 parts")
    expected = expected_checksum(iso)
    if digest(iso) != expected:
        raise RuntimeError("ISO checksum failed; no parts were created")
    files = joiner_contents(arch, count)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".solaros-%s-%s-" % (VERSION, arch), dir=output.parent))
    published = False
    try:
        source_hash = hashlib.sha256()
        parts = []
        with iso.open("rb") as source:
            for index in range(1, count + 1):
                length = min(part_size, size - (index - 1) * part_size)
                name = iso.name + ".part%03d" % index
                part_hash = hashlib.sha256()
                remaining = length
                with (staging / name).open("xb") as target:
                    while remaining:
                        block = source.read(min(BLOCK_SIZE, remaining))
                        if not block:
                            raise RuntimeError("ISO changed or was truncated during splitting")
                        target.write(block)
                        source_hash.update(block)
                        part_hash.update(block)
                        remaining -= len(block)
                (staging / name).chmod(0o644)
                parts.append((name, length, part_hash.hexdigest()))
            if source.read(1) or source_hash.hexdigest() != expected:
                raise RuntimeError("ISO changed during splitting; SHA256 does not match")
        # Independently read the on-disk parts in order: verify both each part
        # and the complete reconstructed byte stream, without another ISO copy.
        reconstructed = hashlib.sha256()
        reconstructed_size = 0
        for name, length, expected_part in parts:
            path = staging / name
            if not 0 < path.stat().st_size == length <= PART_SIZE:
                raise RuntimeError("Incorrect part size: " + name)
            actual_part = hashlib.sha256()
            with path.open("rb") as source:
                for block in iter(lambda: source.read(BLOCK_SIZE), b""):
                    actual_part.update(block)
                    reconstructed.update(block)
                    reconstructed_size += len(block)
            if actual_part.hexdigest() != expected_part:
                raise RuntimeError("Part write verification failed: " + name)
        if reconstructed_size != size or reconstructed.hexdigest() != expected:
            raise RuntimeError("Full reconstruction SHA256 verification failed")
        manifest_name = iso.stem + ".manifest.txt"
        manifest = "SOLAROS-ISO-PARTS 1\nISO %s %d %s\n" % (iso.name, size, expected)
        manifest += "".join("PART %s %d %s\n" % part for part in parts)
        write_text(staging / manifest_name, manifest)
        write_text(staging / (iso.name + ".sha256"), expected + "  " + iso.name + "\n")
        files[manifest_name] = manifest
        bundle_name = iso.stem + "-joiner.zip"
        bundle = staging / bundle_name
        with zipfile.ZipFile(bundle, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, text in files.items():
                if name.endswith((".cmd", ".ps1", ".txt")):
                    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = (0o100755 if name.endswith((".cmd", ".sh")) else 0o100644) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, text.encode("ascii"))
        with zipfile.ZipFile(bundle) as archive:
            if archive.testzip() is not None or set(archive.namelist()) != set(files):
                raise RuntimeError("Joiner ZIP verification failed")
            for name, text in files.items():
                if archive.read(name).decode("ascii").replace("\r\n", "\n") != text.replace("\r\n", "\n"):
                    raise RuntimeError("Joiner ZIP content mismatch: " + name)
        bundle.chmod(0o644)
        write_text(staging / (bundle_name + ".sha256"), digest(bundle) + "  " + bundle_name + "\n")
        staging.chmod(0o755)
        publish_directory(staging, output)
        published = True
    finally:
        if not published:
            shutil.rmtree(staging)
    print("Verified %d %s parts, %d bytes; full reconstruction SHA256 %s" % (count, arch, size, expected))
    print("Joiner " + str(output / bundle_name))
    return {"architecture": arch, "parts": parts, "manifest": output / manifest_name,
            "bundle": output / bundle_name, "sha256": expected, "size": size}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arch", choices=ARCHITECTURES, required=True)
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        split_release(args.arch, args.iso, args.output)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, "Split release failed: " + str(error) + "\n")


if __name__ == "__main__":
    main()
