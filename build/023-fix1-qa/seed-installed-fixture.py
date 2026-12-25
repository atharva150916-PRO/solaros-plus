#!/usr/bin/python3
"""Seed only the disposable, already-packed Pro+ root for installed UI QA."""
import base64
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import zlib

ROOT = Path('/image-build/rebuild-023-fix1-amd64/root')


def run(args, payload=None):
    result = subprocess.run(['/usr/sbin/chroot', str(ROOT), *args], input=payload,
                            text=True, capture_output=True, check=False, timeout=90,
                            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
    if result.returncode:
        raise RuntimeError('Disposable fixture operation failed: ' + Path(args[0]).name)
    return result.stdout


def main():
    if os.geteuid() != 0 or not Path('/.dockerenv').is_file() or 'PKEXEC_UID' in os.environ:
        raise RuntimeError('Disposable builder root required')
    state = json.loads(Path('/image-build/rebuild-023-fix1-amd64/state.json').read_text())
    if state.get('phase') != 'packed' or state.get('component_sha256') != 'ac42d1109f7b97f847e6f6a2de885022539617374271e7200fe941f0b09b2eb1':
        raise RuntimeError('Pack and verify the actual release before changing the QA source')
    if not ROOT.is_dir() or ROOT.is_symlink() or (ROOT / '.proplus-qa-seeded').exists():
        raise RuntimeError('Choose the original, unseeded disposable root')
    fixture = json.loads(sys.stdin.readline())
    if set(fixture) != {'password', 'new_password', 'answers'} or len(fixture['answers']) != 3:
        raise ValueError('Invalid private QA fixture')
    for value in [fixture['password'], fixture['new_password'], *fixture['answers']]:
        if not isinstance(value, str) or not 8 <= len(value) <= 128 or any(c in value for c in '\n\r\x00:'):
            raise ValueError('Invalid QA fixture secret')
    names = {line.split(':', 1)[0] for line in (ROOT / 'etc/passwd').read_text().splitlines()}
    if 'solaros' not in names:
        groups = {line.split(':', 1)[0] for line in (ROOT / 'etc/group').read_text().splitlines()}
        allowed = ','.join(name for name in ('sudo', 'audio', 'video', 'plugdev', 'netdev') if name in groups)
        run(['/usr/sbin/useradd', '--uid', '1000', '--create-home', '--user-group', '--shell', '/bin/bash',
             '--groups', allowed, '--', 'solaros'])
    hashed = subprocess.run(['/usr/bin/openssl', 'passwd', '-6', '-stdin'],
                            input=fixture['password'] + '\n', text=True, capture_output=True,
                            check=True, timeout=15).stdout.strip()
    run(['/usr/sbin/chpasswd', '--encrypted'], 'solaros:' + hashed + '\n')
    run(['/usr/sbin/usermod', '--comment', 'SolarOS QA Tester', 'solaros'])
    run(['/usr/sbin/useradd', '--create-home', '--user-group', '--shell', '/bin/bash', '--', 'legacyqa'])
    run(['/usr/sbin/chpasswd', '--encrypted'], 'legacyqa:' + hashed + '\n')
    home = ROOT / 'home/solaros'
    info = home.lstat()
    if not home.is_dir() or home.is_symlink() or info.st_uid != 1000:
        raise RuntimeError('Unexpected disposable user home')
    home.chmod(0o700)
    def chunk(name, data):
        return struct.pack('!I', len(data)) + name + data + struct.pack('!I', zlib.crc32(name + data) & 0xffffffff)
    rows = b''.join(b'\0' + b''.join(bytes((40 + x, 80 + y, 210, 255)) for x in range(96)) for y in range(96))
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 96, 96, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')
    face = home / '.face'
    if face.is_symlink():
        raise RuntimeError('Unexpected fixture image symlink')
    face.write_bytes(png); face.chmod(0o644); os.chown(face, 1000, 1000)
    preference = home / '.config/originos/preferences.json'
    preference.parent.mkdir(parents=True, exist_ok=True)
    preference.write_text(json.dumps({'setup_complete': True, 'display_name': 'SolarOS QA Tester'}))
    os.chown(preference.parent, 1000, 1000); os.chown(preference, 1000, 1000); preference.chmod(0o600)
    sys.path.insert(0, '/work/rootfs/usr/lib/originos')
    from originos.accounts_backend import hash_secret, normalize_answer
    questions = ['What is the first QA recovery phrase?', 'What is the second QA recovery phrase?', 'What is the third QA recovery phrase?']
    records = {'accounts': [{'username': 'solaros', 'key': None, 'opted_out': False,
                           'questions': [{'question': q, 'answer': hash_secret(normalize_answer(a))}
                                         for q, a in zip(questions, fixture['answers'])]}]}
    run(['/usr/lib/solaros-plus/solaros-accounts-helper', '--initialize-install'], json.dumps(records))
    run(['/usr/lib/solaros-plus/solaros-accounts-helper', '--initialize-legacy', '0.2.2'])
    result = json.loads(run(['/usr/lib/solaros-plus/solaros-profile-helper', '--migrate-existing']))
    if result.get('ok') is not True:
        raise RuntimeError('Private-home profile migration failed')
    cached = ROOT / 'var/lib/solaros-profiles/1000-solaros.png'
    if not cached.is_file() or cached.stat().st_uid != 0 or cached.stat().st_mode & 0o777 != 0o644:
        raise RuntimeError('Public login profile was not prepared')
    (home / 'qa-trash.txt').write_text('Disposable Trash-flow verification file.\n')
    os.chown(home / 'qa-trash.txt', 1000, 1000)
    (ROOT / '.proplus-qa-seeded').write_text('Disposable fixture only; never repack this root.\n')
    print(json.dumps({'seeded': True, 'user': 'solaros', 'private_home_mode': '0700',
                      'login_photo_sha256': hashlib.sha256(cached.read_bytes()).hexdigest(),
                      'legacy_user': 'legacyqa', 'original_iso_unchanged': True}))


if __name__ == '__main__':
    main()
