#!/usr/bin/env python3
"""Create explicit SolarOS+ upgrade/source ZIPs after the DEB is final.

--check only inspects inputs. --build creates archives and SHA256 companions;
it never builds or installs a Debian package and never includes an ISO.
"""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.2.3"
DEB_NAME = "solaros-desktop_0.2.3_all.deb"
UPGRADE_NAME = "SolarOS-plus-0.2.3-upgrade"
SOURCE_NAME = "SolarOS-plus-0.2.3-source"
SOURCE_TREES = ("rootfs", "packaging", "scripts", "docs", "tests")
SOURCE_FILES = (".gitignore", ".dockerignore", "README.md", "build/Dockerfile", "build/build-component.py", "build/build-updater-bridge.py", "build/package-gui-fixes.py", "build/package-update.py",
                "build/rebuild-023-image.py", "build/split-023-release.py", "build/023-boot-qa/smoke.py", "build/023-boot-qa/qa_support.py", "build/023-boot-qa/README.txt", "build/023-account-qa/README.md",
                "build/finish-image.py", "build/finish-arm64-image.py", "build/split-release.py", "build/split-arm64-release.py",
                "build/render-wordmark.py", "build/fetch-dropbox.py", "build/arm64-proot-source.txt",
                "build/boot-qa/smoke.py", "build/arm64-boot-qa/smoke.py", "build/arm64-boot-qa/terminal_check.py")
EXCLUDED_PARTS = {"private", "artifacts", "dist", "recovered", ".git", ".aws", ".ssh", ".codex", ".agents",
                  "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules"}
EXCLUDED_SUFFIXES = {".iso", ".img", ".raw", ".qcow2", ".vmdk", ".deb", ".zip", ".log", ".pyc", ".pyo", ".pem", ".key", ".p12", ".pfx"}


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            value.update(chunk)
    return value.hexdigest()


def excluded(relative):
    return (any(part.lower() in EXCLUDED_PARTS for part in relative.parts)
            or relative.suffix.lower() in EXCLUDED_SUFFIXES
            or any(part.lower().startswith((".env", "id_rsa", "id_ed25519", "release-private", "private-key")) for part in relative.parts))


def source_inputs(root=ROOT):
    """Allowlisted roots only; no whole-workspace glob or symlink traversal."""
    result = {}
    def add(path):
        relative = path.relative_to(root)
        if excluded(relative):
            return
        if path.is_symlink():
            target = path.resolve()
            if not target.is_relative_to(root.resolve()):
                raise RuntimeError("Source symlink points outside the project: " + str(relative))
        elif not path.is_file():
            raise RuntimeError("Unexpected source file type: " + str(relative))
        result[relative.as_posix()] = path
    for tree in SOURCE_TREES:
        directory = root / tree
        if not directory.is_dir() or directory.is_symlink():
            raise RuntimeError("Required source directory is missing or unsafe: " + tree)
        for current, directories, filenames in os.walk(directory, followlinks=False):
            parent = Path(current)
            retained = []
            for name in directories:
                path = parent / name
                if excluded(path.relative_to(root)):
                    continue
                if path.is_symlink():
                    add(path)
                else:
                    retained.append(name)
            directories[:] = retained
            for name in filenames:
                add(parent / name)
    for name in SOURCE_FILES:
        path = root / name
        if path.exists() or path.is_symlink():
            add(path)
    return dict(sorted(result.items()))


def upgrade_inputs(root=ROOT):
    files = {DEB_NAME: root / "dist" / DEB_NAME,
             DEB_NAME + ".sha256": root / "dist" / (DEB_NAME + ".sha256"),
             "upgrade-solaros-plus": root / "scripts/upgrade-solaros-plus",
             "Upgrade-SolarOS-plus.desktop": root / "scripts/Upgrade-SolarOS-plus.desktop",
             "README.md": root / "docs/UPGRADE-README.md",
             "SolarOS-0.2.3-fixes-README.txt": root / "docs/SolarOS-0.2.3-fixes-README.txt"}
    for name, path in files.items():
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("Required regular upgrade input is missing: " + str(path))
    package = files[DEB_NAME]
    expected_checksum = digest(package) + "  " + DEB_NAME
    if files[DEB_NAME + ".sha256"].read_text().strip() != expected_checksum:
        raise RuntimeError("The component package companion SHA256 does not match.")
    for field, expected in (("Package", "solaros-desktop"), ("Version", VERSION), ("Architecture", "all")):
        result = subprocess.run(["/usr/bin/dpkg-deb", "--field", str(package), field], check=True, capture_output=True, text=True)
        if result.stdout.strip() != expected:
            raise RuntimeError("Unexpected component package metadata: " + field)
    return files


def write_archive(output, prefix, files, *, release_dates=False):
    """Stable timestamps, explicit modes, atomic output; refuse to overwrite."""
    companion = output.with_name(output.name + ".sha256")
    temporary = output.with_name(output.name + ".building")
    temporary_checksum = temporary.with_name(temporary.name + ".sha256")
    for path in (output, companion, temporary, temporary_checksum):
        if path.exists() or path.is_symlink():
            raise RuntimeError("Archive artifact already exists; refusing to overwrite: " + str(path))
    try:
        with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for relative, path in sorted(files.items()):
                date = (1980, 1, 1, 0, 0, 0)
                if release_dates and relative.startswith("rootfs/") and path.lstat().st_mtime >= 1796774400:
                    date = (2026, 12, 9, 0, 0, 0)
                entry = zipfile.ZipInfo(prefix + "/" + relative, date_time=date)
                entry.create_system = 3
                entry.compress_type = zipfile.ZIP_DEFLATED
                if path.is_symlink():
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                    content = os.readlink(path).encode("utf-8")
                else:
                    executable = path.stat().st_mode & 0o111 or relative.endswith(".desktop")
                    entry.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
                    content = path.read_bytes()
                archive.writestr(entry, content)
        with temporary_checksum.open("x") as checksum:
            checksum.write(digest(temporary) + "  " + output.name + "\n")
        os.link(temporary, output)
        try:
            os.link(temporary_checksum, companion)
        except BaseException:
            output.unlink()
            raise
    except BaseException:
        temporary.unlink(missing_ok=True)
        temporary_checksum.unlink(missing_ok=True)
        raise
    temporary.unlink()
    temporary_checksum.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="verify inputs and report archive contents without writing ZIPs")
    actions.add_argument("--build", action="store_true", help="build the upgrade and source ZIPs after the DEB is final")
    args = parser.parse_args(argv)
    upgrade = upgrade_inputs()
    source = source_inputs()
    print("Verified solaros-desktop 0.2.3 (Architecture: all); upgrade %s files, source %s files." % (len(upgrade), len(source)))
    if args.build:
        for name, files in ((UPGRADE_NAME, upgrade), (SOURCE_NAME, source)):
            write_archive(ROOT / "dist" / (name + ".zip"), name, files)
            print(ROOT / "dist" / (name + ".zip"))
    else:
        print("Check only: no ZIPs were created.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print("Packaging stopped: " + str(error), file=sys.stderr)
        raise SystemExit(1)
