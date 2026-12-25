#!/usr/bin/env python3
"""Reinstall the final Pro+ component into the pinned clean Pro+ candidate.

This imports the reviewed image builder and keeps its signed APT, package,
initramfs, clean-image and boot-record checks. It never reuses the recovery QA
root or writes an original released image. Run only in the image container.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('solaros_proplus_candidate_builder', HERE / 'rebuild-023-fix1-image.py')
base = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = base
spec.loader.exec_module(base)

CANDIDATE = Path('/image-build/proplus-candidate-before-recovery.iso')
CANDIDATE_SIZE = 946470912
CANDIDATE_SHA256 = '16c4611c765302a2d00cf7555196be34f5ebb43fbabade18aedfcb90aa944e44'
AREA = 'rebuild-023-proplus-final-amd64'
REPORT = 'REBUILD-0.2.3-proplus-final-amd64.json'
CRITICAL_PAYLOADS = (
    'usr/lib/originos/originos/accounts_ui.py',
    'usr/lib/originos/originos/accounts_backend.py',
    'usr/lib/originos/originos/files.py',
    'usr/lib/originos/originos/greeter.py',
    'usr/lib/originos/originos/profile_backend.py',
    'usr/lib/originos/originos/login_integration.py',
    'usr/lib/originos/originos/trash.py',
    'usr/lib/originos/originos/usb_backend.py',
    'usr/lib/originos/originos/usb_manager.py',
    'usr/lib/solaros-plus/solaros-profile-helper',
)
base.BASES = {'amd64': base.Base(CANDIDATE.name, CANDIDATE_SIZE, CANDIDATE_SHA256)}


def reinstall_arguments(arguments):
    result = list(arguments)
    if result and str(result[0]) == '/usr/bin/apt-get' and 'install' in result and '--reinstall' not in result:
        result.insert(result.index('install'), '--reinstall')
    return result


class FinalBuilder(base.Builder):
    def __init__(self, args):
        if args.arch != 'amd64' or args.base != CANDIDATE:
            raise ValueError('Only the pinned clean /image-build Pro+ AMD64 candidate is accepted.')
        super().__init__(args)
        self.area = self.ram / AREA
        self.root = self.area / 'root'
        self.state_path = self.area / 'state.json'
        self.final_report = self.work / 'build' / REPORT

    def guest(self, arguments, capture=False):
        return super().guest(reinstall_arguments(arguments), capture=capture)

    def verify_reinstalled_payload(self):
        data = subprocess.check_output(['dpkg-deb', '--fsys-tarfile', str(self.component)])
        expected = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
            members = {item.name.removeprefix('./'): item for item in archive.getmembers()}
            for name in CRITICAL_PAYLOADS:
                member = members.get(name)
                if member is None or not member.isfile() or member.uid != 0 or member.gid != 0:
                    raise ValueError('A final repair payload is missing or unsafe: ' + name)
                payload = archive.extractfile(member).read()
                path = self.root / name
                if not stat.S_ISREG(path.lstat().st_mode) or path.read_bytes() != payload:
                    raise ValueError('The same-version package was not reinstalled exactly: ' + name)
                expected[name] = hashlib.sha256(payload).hexdigest()
        self.save(self.state['phase'], reinstalled_payload_sha256=expected,
                  same_version_reinstall=True, clean_candidate_only=True)

    def upgrade(self):
        super().upgrade()
        if self.state['phase'] in ('upgraded', 'squashed'):
            self.verify_reinstalled_payload()

    def write_final_report(self):
        payload = (json.dumps(self.state, indent=2) + '\n').encode()
        if self.final_report.exists() or self.final_report.is_symlink():
            if (self.args.resume and base.regular(self.final_report)
                    and self.final_report.read_bytes() == payload):
                return
            raise ValueError('Refusing to overwrite final rebuild evidence: ' + str(self.final_report))
        self.final_report.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.proplus-final-report-', dir=self.final_report.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload); stream.flush(); os.fsync(stream.fileno())
            os.chmod(temporary, 0o644)
            os.link(temporary, self.final_report)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def pack(self):
        # The imported builder uses a legacy literal report filename. Redirect
        # only that report into this build's private area; never replace the
        # earlier candidate report in /work/build.
        original_work = self.work
        reports = self.area / 'inherited-reports'
        (reports / 'build').mkdir(parents=True, exist_ok=True)
        self.work = reports
        try:
            super().pack()
        finally:
            self.work = original_work
        self.write_final_report()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', choices=('amd64',), default='amd64')
    parser.add_argument('--work', type=Path, default=Path('/work'))
    parser.add_argument('--scratch', type=Path, default=Path('/image-build'))
    parser.add_argument('--base', type=Path, default=CANDIDATE)
    parser.add_argument('--proot', type=Path, default=Path('/image-build/proot-src/src/proot'))
    parser.add_argument('--qemu', type=Path, default=Path('/usr/bin/qemu-aarch64'))
    parser.add_argument('--jobs', type=int, choices=range(1, 5), default=2)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--keep-root', action='store_true')
    parser.add_argument('--plan', action='store_true', help='show pinned inputs without building or touching files')
    args = parser.parse_args(argv)
    builder = FinalBuilder(args)
    if args.plan:
        print(json.dumps({'candidate': str(CANDIDATE), 'candidate_bytes': CANDIDATE_SIZE,
                          'candidate_sha256': CANDIDATE_SHA256, 'scratch': str(builder.area),
                          'output': str(builder.output), 'component': str(builder.component),
                          'report': str(builder.final_report), 'same_version_reinstall': True}, indent=2))
        return 0
    if builder.prepare():
        builder.extract(); builder.upgrade(); builder.pack()
    else:
        builder.write_final_report()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
