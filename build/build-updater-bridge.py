#!/usr/bin/env python3
"""Build the dependency-neutral 0.2.0 updater bridge; never install packages.

The original 0.2.0 GUI only installs cached dependencies. This bridge retains
its exact desktop and hard dependencies, replaces the feature-update backend
and preinstall gate, and omits optional recommendations so the old GUI can
install it. After reopening the Updater, the administrator can select the
complete 0.2.3 package and download dependencies through the new backend.
"""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
BASE_VERSION = "0.2.0"
VERSION = "0.2.0+updater3"
BASE_SHA256 = "44b4945c79ea0842702c728c578469d4dd2e0cb82b783fb7e9d1697d3350efc4"
BASE_NAME = "solaros-desktop_" + BASE_VERSION + "_all.deb"
OUTPUT_NAME = "solaros-desktop_" + VERSION + "_all.deb"
BACKEND = "usr/lib/originos/originos/patch_backend.py"
PREINST = "DEBIAN/preinst"


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            value.update(chunk)
    return value.hexdigest()


def snapshot(root, *, control=False):
    """Compare names, file types, modes, contents and symlink targets."""
    result = {}
    for path in sorted(Path(root).rglob("*")):
        relative = path.relative_to(root)
        if (relative.parts[0] == "DEBIAN") != control:
            continue
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            entry = ("symlink", mode, os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            entry = ("directory", mode)
        elif stat.S_ISREG(info.st_mode):
            entry = ("file", mode, digest(path))
        else:
            raise RuntimeError("Unexpected package file type: " + str(relative))
        result[relative.as_posix()] = entry
    return result


def installed_size(root):
    total = sum(path.lstat().st_size for path in Path(root).rglob("*")
                if path.relative_to(root).parts[0] != "DEBIAN"
                and not path.is_dir())
    return (total + 1023) // 1024


def bridge_control(original, size):
    """Retain original control field text except the four deliberate changes."""
    blocks = []
    fields = {}
    for line in original.splitlines(keepends=True):
        if line.startswith((" ", "\t")) and blocks:
            blocks[-1][1] += line
            continue
        if ":" not in line or line.startswith((" ", "\t")):
            raise RuntimeError("The baseline control file is malformed.")
        key = line.split(":", 1)[0]
        if key in fields:
            raise RuntimeError("The baseline control file has duplicate fields.")
        fields[key] = line.split(":", 1)[1].strip()
        blocks.append([key, line])
    expected = {"Package": "solaros-desktop", "Version": BASE_VERSION,
                "Architecture": "all", "Provides": "originos-desktop (= " + BASE_VERSION + ")"}
    if any(fields.get(key) != value for key, value in expected.items()):
        raise RuntimeError("The baseline package identity is unexpected.")
    if not {"Depends", "Installed-Size", "Recommends"} <= fields.keys():
        raise RuntimeError("The baseline dependency or size fields are missing.")
    replacements = {"Version": VERSION, "Provides": "originos-desktop (= " + VERSION + ")",
                    "Installed-Size": str(size)}
    return "".join(key + ": " + replacements[key] + "\n" if key in replacements else text
                   for key, text in blocks if key != "Recommends")


def verify_bridge(baseline, candidate, replacement, preinstall):
    before, after = snapshot(baseline), snapshot(candidate)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    if changed != {BACKEND}:
        raise RuntimeError("The bridge must change only the feature-update backend payload.")
    if after.get(BACKEND) != ("file", before[BACKEND][1], digest(replacement)):
        raise RuntimeError("The bridge backend differs from the replacement source or original mode.")
    before_control, after_control = snapshot(baseline, control=True), snapshot(candidate, control=True)
    before_preinstall = before_control.pop(PREINST, None)
    after_preinstall = after_control.pop(PREINST, None)
    if before_preinstall is None or before_preinstall[0] != "file":
        raise RuntimeError("The baseline preinstall script is not a regular file.")
    if after_preinstall != ("file", before_preinstall[1], digest(preinstall)):
        raise RuntimeError("The bridge preinstall script differs from the replacement source or original mode.")
    if before_preinstall == after_preinstall:
        raise RuntimeError("The bridge must replace the original preinstall script.")
    before_control.pop("DEBIAN/control", None)
    after_control.pop("DEBIAN/control", None)
    if before_control != after_control:
        raise RuntimeError("The bridge changed maintainer scripts other than preinst or other control files.")
    expected = bridge_control((Path(baseline) / "DEBIAN/control").read_text(), installed_size(candidate))
    if (Path(candidate) / "DEBIAN/control").read_text() != expected:
        raise RuntimeError("The bridge control fields differ from the reviewed changes.")


def build(root=ROOT):
    root = Path(root)
    baseline = root / "dist" / BASE_NAME
    replacement = root / "rootfs" / BACKEND
    preinstall = root / "packaging/preinst"
    output = root / "dist" / OUTPUT_NAME
    companion = output.with_name(output.name + ".sha256")
    for path in (output, companion):
        if path.exists() or path.is_symlink():
            raise RuntimeError("Refusing to overwrite an existing bridge artifact: " + str(path))
    for path in (baseline, replacement, preinstall):
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("Required regular bridge input is missing: " + str(path))
    if digest(baseline) != BASE_SHA256:
        raise RuntimeError("The baseline package SHA256 does not match the exact released 0.2.0 package.")
    with tempfile.TemporaryDirectory(prefix=".solaros-updater-bridge-", dir=output.parent) as temporary:
        work = Path(temporary)
        original = work / "original"
        subprocess.run(["/usr/bin/dpkg-deb", "--raw-extract", str(baseline), str(original)], check=True)
        stage = work / "stage"
        shutil.copytree(original, stage, symlinks=True)
        target = stage / BACKEND
        mode = stat.S_IMODE(target.stat().st_mode)
        shutil.copyfile(replacement, target)
        target.chmod(mode)
        target_preinstall = stage / PREINST
        if not target_preinstall.is_file() or target_preinstall.is_symlink():
            raise RuntimeError("The baseline preinstall script is not a regular file.")
        preinstall_mode = stat.S_IMODE(target_preinstall.stat().st_mode)
        shutil.copyfile(preinstall, target_preinstall)
        target_preinstall.chmod(preinstall_mode)
        (stage / "DEBIAN/control").write_text(bridge_control(
            (original / "DEBIAN/control").read_text(), installed_size(stage)))
        verify_bridge(original, stage, replacement, preinstall)
        built = work / OUTPUT_NAME
        # Normalize archive timestamps for a reproducible bridge.
        environment = {**os.environ, "SOURCE_DATE_EPOCH": "0"}
        subprocess.run(["/usr/bin/dpkg-deb", "--root-owner-group", "--uniform-compression",
                        "-Zxz", "-z9", "--build", str(stage), str(built)], check=True, env=environment)
        extracted = work / "verified"
        subprocess.run(["/usr/bin/dpkg-deb", "--raw-extract", str(built), str(extracted)], check=True)
        verify_bridge(original, extracted, replacement, preinstall)
        checksum = digest(built)
        staged_checksum = work / (OUTPUT_NAME + ".sha256")
        staged_checksum.write_text(checksum + "  " + OUTPUT_NAME + "\n")
        # Same filesystem, atomic creation, and no overwrite even in a build race.
        os.link(built, output)
        try:
            os.link(staged_checksum, companion)
        except BaseException:
            output.unlink()
            raise
    print(str(output) + " " + checksum)
    return output


if __name__ == "__main__":
    try:
        build()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print("Bridge packaging stopped: " + str(error), file=sys.stderr)
        raise SystemExit(1)
