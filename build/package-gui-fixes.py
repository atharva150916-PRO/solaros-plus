#!/usr/bin/env python3
"""Package the tested two-step 0.2.0 -> 0.2.3 GUI update; never install it."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("solaros-desktop_0.2.0+updater3_all.deb", "solaros-desktop_0.2.3_all.deb")


def build(root=ROOT):
    root = Path(root)
    target = root / "dist/SolarOS-plus-0.2.3-GUI-fixes.zip"
    companion = target.with_name(target.name + ".sha256")
    for path in (target, companion):
        if path.exists() or path.is_symlink():
            raise RuntimeError("Refusing to overwrite a GUI update artifact: " + str(path))
    files = {}
    for name in PACKAGES:
        path = root / "dist" / name
        checksum = path.with_name(name + ".sha256")
        for source in (path, checksum):
            if not source.is_file() or source.is_symlink():
                raise RuntimeError("Required regular GUI update input is missing: " + str(source))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if checksum.read_text().strip() != digest + "  " + name:
            raise RuntimeError("Checksum mismatch: " + name)
        version = name.split("_")[1]
        for field, expected in (("Package", "solaros-desktop"), ("Version", version), ("Architecture", "all")):
            result = subprocess.run(["dpkg-deb", "--field", str(path), field], check=True, capture_output=True, text=True)
            if result.stdout.strip() != expected:
                raise RuntimeError("Unexpected package metadata: " + name)
        files[name] = path
        files[checksum.name] = checksum
    files["README.txt"] = root / "docs/SolarOS-0.2.3-fixes-README.txt"
    with tempfile.TemporaryDirectory(prefix=".solaros-gui-fixes-", dir=target.parent) as directory:
        built = Path(directory) / target.name
        with zipfile.ZipFile(built, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, source in sorted(files.items()):
                archive.writestr(name, source.read_bytes())
        with zipfile.ZipFile(built) as archive:
            if archive.testzip() is not None or set(archive.namelist()) != set(files):
                raise RuntimeError("Archive verification failed")
            for name, source in files.items():
                if archive.read(name) != source.read_bytes():
                    raise RuntimeError("Archive content mismatch: " + name)
        digest = hashlib.sha256(built.read_bytes()).hexdigest()
        staged_checksum = Path(directory) / companion.name
        staged_checksum.write_text(digest + "  " + target.name + "\n")
        os.link(built, target)
        try:
            os.link(staged_checksum, companion)
        except BaseException:
            target.unlink()
            raise
    print(target, target.stat().st_size, digest)
    return target


def main():
    return build()


if __name__ == "__main__":
    main()
