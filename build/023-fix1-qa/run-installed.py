#!/usr/bin/python3
"""Manual-review controller for a private installed-filesystem login test.

Default is a preparation/command plan. --start checks the recorded private
image/kernel/initrd hashes and package version, then runs the isolated VM.
Control JSON may contain fixture credentials: it is0600, consumed promptly,
never logged, and acknowledged only by id/action/success. Enable privacy while
a recovery key is displayed. No pass is inferred from elapsed boot time.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import time

HERE = Path(__file__).resolve().parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


support = load_module('installed_qa_support', HERE.parent / '023-boot-qa/qa_support.py')
keyboard = load_module('installed_qa_keyboard', HERE.parent / '023-boot-qa/adopt-controller.py')
PREPARE = load_module('installed_qa_preparation', HERE / 'make-installed-disk.py')
PACKAGE_VERSION = '0.2.3+pro1'
CHECKS = ('installed_login_verified', 'profile_picture_verified', 'forgot_password_visible', 'trash_verified')
OPTIONAL_CHECKS = ('recovery_verified', 'add_account_verified', 'package_version_verified')
ACTIONS = {'keys', 'text', 'click', 'capture', 'privacy', 'finish', 'stop'}
STOP = False


def write_json(path, data, mode=0o644):
    temporary = path.with_name(path.name + '.new')
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(data, stream, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def expected_file(path, expected):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not isinstance(expected, str) or not re.fullmatch(r'[a-f0-9]{64}', expected)
            or support.sha256(path) != expected):
        raise ValueError('A recorded private QA input failed ownership/hash verification.')


def preparation(path, verify=False):
    path = path.resolve()
    if not path.is_relative_to('/image-build') or path.name != 'installed-disk-preparation.json':
        raise ValueError('Select installed-disk-preparation.json under /image-build.')
    data = json.loads(path.read_text())
    if data.get('mode') != 'prepared_not_booted' or data.get('image_bytes') != 4 * 1024**3:
        raise ValueError('The disposable installed disk has not been prepared.')
    image = path.parent / 'installed-login-qa.ext4'
    if data.get('image') != str(image) or image.is_symlink():
        raise ValueError('The private disk path does not match its preparation record.')
    files = {'image': image}
    for name in ('kernel', 'initrd'):
        basename = Path(data[name]).name
        if not re.fullmatch(r'[A-Za-z0-9._+\-]+', basename):
            raise ValueError('Unsafe kernel or initrd basename.')
        files[name] = path.parent / basename
    if verify:
        expected_file(image, data['filesystem_sha256_before_boot'])
        if image.stat().st_size != data['image_bytes']:
            raise ValueError('The private installed disk has the wrong byte length.')
        expected_file(files['kernel'], data['kernel_sha256'])
        expected_file(files['initrd'], data['initrd_sha256'])
        checked = subprocess.run(['debugfs', '-R', 'cat /var/lib/dpkg/status', str(image)],
                                 capture_output=True, text=True, timeout=60, check=False)
        if checked.returncode or not any(
            ('Package: solaros-desktop\n' in block + '\n' and
             'Status: install ok installed\n' in block + '\n' and
             'Version: ' + PACKAGE_VERSION + '\n' in block + '\n')
            for block in checked.stdout.split('\n\n')):
            raise ValueError('The installed QA disk does not contain the required desktop package.')
    return data, files


def command(files, runtime, output):
    return ['qemu-system-x86_64', '-name', 'SolarOS-0.2.3-Pro+-installed-login-QA',
            '-machine', 'q35', '-cpu', 'max', '-accel', 'tcg,tb-size=64', '-smp', '2', '-m', '2048',
            '-kernel', str(files['kernel']), '-initrd', str(files['initrd']),
            '-append', 'root=/dev/vda rw console=tty0 console=ttyS0,115200n8 systemd.unit=graphical.target solaros.accounts.qa=1',
            '-drive', 'file=' + str(files['image']) + ',if=virtio,format=raw',
            '-vga', 'virtio', '-device', 'virtio-rng-pci', '-device', 'qemu-xhci',
            '-device', 'usb-kbd', '-device', 'usb-tablet', '-nic', 'none', '-display', 'none', '-no-reboot',
            '-qmp', 'unix:' + str(runtime / 'qa.qmp') + ',server=on,wait=off',
            '-chardev', 'socket,id=serial0,path=' + str(runtime / 'qa.serial') + ',server=on,wait=off,logfile=' + str(output / 'qemu-serial.log'),
            '-serial', 'chardev:serial0', '-pidfile', str(runtime / 'qa.pid')]


def read_control(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError('Control requests must be root-owned0600 regular files.')
        with os.fdopen(descriptor, 'rb') as stream:
            descriptor = None
            raw = stream.read(65537)
        path.unlink()
        if not 0 < len(raw) <= 65536:
            raise ValueError('Invalid QA request size.')
        value = json.loads(raw)
        if (not isinstance(value, dict) or value.get('action') not in ACTIONS
                or not isinstance(value.get('id'), str) or not re.fullmatch(r'[a-f0-9]{32}', value['id'])):
            raise ValueError('Invalid QA control request.')
        return value
    finally:
        if descriptor is not None:
            os.close(descriptor)


def execute_action(qmp, instruction, output, result, privacy):
    action = instruction['action']
    if action == 'keys':
        keys = instruction.get('keys')
        if not isinstance(keys, str) or not re.fullmatch(r'[a-z0-9_-]{1,80}', keys):
            raise ValueError('Invalid keyboard action.')
        qmp.command('human-monitor-command', {'command-line': 'sendkey ' + keys + ' 80'})
    elif action == 'text':
        keyboard.type_text(qmp, instruction.get('text'))
    elif action == 'click':
        x, y = instruction.get('x'), instruction.get('y')
        if type(x) is not int or type(y) is not int or not 0 <= x <= 32767 or not 0 <= y <= 32767:
            raise ValueError('Use absolute pointer coordinates0–32767.')
        qmp.command('input-send-event', {'events': [
            {'type': 'abs', 'data': {'axis': 'x', 'value': x}},
            {'type': 'abs', 'data': {'axis': 'y', 'value': y}}]})
        time.sleep(.12)
        qmp.command('input-send-event', {'events': [{'type': 'btn', 'data': {'down': True, 'button': 'left'}}]})
        time.sleep(.15)
        qmp.command('input-send-event', {'events': [{'type': 'btn', 'data': {'down': False, 'button': 'left'}}]})
    elif action == 'privacy':
        if type(instruction.get('enabled')) is not bool:
            raise ValueError('Privacy must be an explicit boolean.')
        privacy = instruction['enabled']
    elif action == 'capture':
        if privacy:
            raise ValueError('Capture is disabled while privacy is enabled.')
        name = instruction.get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.png', name) or (output / name).exists():
            raise ValueError('Use a fresh safe PNG basename.')
        qmp.screenshot(name)
        result['screenshots'].append(name)
    elif action in ('finish', 'stop'):
        if action == 'finish':
            for field in CHECKS:
                if type(instruction.get(field)) is not bool:
                    raise ValueError('Every manual-review check must be an explicit boolean.')
            for field in OPTIONAL_CHECKS:
                if field in instruction and type(instruction[field]) is not bool:
                    raise ValueError('Optional checks must be explicit booleans when supplied.')
            note = instruction.get('note', '')
            if not isinstance(note, str) or len(note) > 4000:
                raise ValueError('Use a bounded manual-review note without credentials.')
            result.update({field: instruction[field] for field in CHECKS})
            result.update({field: instruction.get(field, False) for field in OPTIONAL_CHECKS})
            result['review_note'] = note
        result['completion'] = 'reviewed' if action == 'finish' else 'stopped_by_controller'
        return privacy, True
    return privacy, False


def stop(_signal, _frame):
    global STOP
    STOP = True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preparation', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('/work/build/023-fix1-qa/installed-20261207'))
    parser.add_argument('--runtime', type=Path)
    parser.add_argument('--iso-sha256')
    parser.add_argument('--prepare-plan', action='store_true', help='print the default plan without booting')
    parser.add_argument('--start', action='store_true')
    parser.add_argument('--timeout', type=int, default=1200)
    parser.add_argument('--screenshot-every', type=int, default=20)
    args = parser.parse_args(argv)
    if args.prepare_plan and args.start:
        parser.error('--prepare-plan and --start are mutually exclusive.')
    if not 1 <= args.timeout <= 1800 or not 5 <= args.screenshot_every <= 120:
        parser.error('Use bounded timeout1–1800s and screenshot interval5–120s.')
    if args.iso_sha256 is not None and not re.fullmatch(r'[a-f0-9]{64}', args.iso_sha256):
        parser.error('Use the associated release ISO SHA256, lowercase64hex.')
    runtime = PREPARE.private_path(args.runtime or args.preparation.parent)
    output = args.output
    if not output.is_absolute() or output.is_symlink() or not output.resolve().is_relative_to('/work/build/023-fix1-qa') or ',' in str(output):
        parser.error('Use a private evidence output under /work/build/023-fix1-qa.')
    data, files = preparation(args.preparation, verify=args.start)
    cmd = command(files, runtime, output)
    if not args.start:
        print(json.dumps({'mode': 'prepare_plan', 'expected_package_version': PACKAGE_VERSION,
                          'preparation': str(args.preparation), 'qemu': cmd, 'associated_iso_sha256': args.iso_sha256}, indent=2))
        return 0
    if os.getuid() != 0 or os.geteuid() != 0 or 'PKEXEC_UID' in os.environ or not Path('/.dockerenv').is_file():
        raise ValueError('Run only as real root in the disposable builder container.')
    if not shutil.which(cmd[0]):
        raise ValueError('The system emulator is unavailable.')
    if (output / 'result.json').exists() or (output / 'launch.json').exists():
        raise ValueError('Use a fresh evidence output; previous reviews are preserved.')
    if any((runtime / name).exists() for name in ('qa.qmp', 'qa.serial', 'qa.pid')):
        raise ValueError('A QA runtime already exists; inspect it before starting another VM.')
    if (output / 'control.json').exists():
        raise ValueError('Remove and review any stale control request before launching.')
    headroom = support.memory_headroom(2048)
    output.mkdir(parents=True, mode=0o755, exist_ok=True)
    output.chmod(0o755)
    runtime.mkdir(parents=True, mode=0o700, exist_ok=True)
    result = {field: False for field in (*CHECKS, *OPTIONAL_CHECKS)}
    result.update({'architecture': 'amd64', 'target_component_version': PACKAGE_VERSION,
                   'package_version': PACKAGE_VERSION, 'preboot_package_version_verified': True,
                   'iso_sha256': args.iso_sha256, 'associated_iso_sha256': args.iso_sha256, 'scope': data['scope'],
                   'completion': 'not_reviewed', 'screenshots': []})
    launch = {'kind': 'normal_installed_root_direct_kernel', 'memory_mib': 2048, 'cpus': 2,
              'preparation_sha256': support.sha256(args.preparation),
              'disk_sha256_before_boot': data['filesystem_sha256_before_boot'],
              'kernel_sha256': data['kernel_sha256'], 'initrd_sha256': data['initrd_sha256'],
              'target_component_version': PACKAGE_VERSION, 'associated_iso_sha256': args.iso_sha256,
              'package_version': PACKAGE_VERSION, 'iso_sha256': args.iso_sha256,
              'qemu': cmd, 'headroom': headroom, 'isolation': 'Private disposable writable root disk; no NIC, host folder, physical disks or live-boot arguments.'}
    write_json(output / 'launch.json', launch)
    for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig, stop)
    process = qmp = None
    started = time.monotonic()
    privacy = False
    last = -args.screenshot_every
    try:
        with (output / 'qemu.log').open('w') as errors:
            os.fchmod(errors.fileno(), 0o644)
            process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, umask=0o022)
            qmp = support.QMP(support.connect(runtime / 'qa.qmp', process), output)
            print('Installed-root QA started; manual screenshot review required for every check.', flush=True)
            while not STOP and time.monotonic() - started < args.timeout:
                if process.poll() is not None:
                    raise RuntimeError('QEMU exited before review finished.')
                elapsed = time.monotonic() - started
                if not privacy and elapsed - last >= args.screenshot_every:
                    name = 'installed-%03d.png' % elapsed
                    qmp.screenshot(name)
                    result['screenshots'].append(name)
                    last = elapsed
                    print('Installed boot/capture %ds; privacy=off' % elapsed, flush=True)
                control = output / 'control.json'
                if control.exists():
                    instruction = read_control(control)
                    ack = {key: instruction[key] for key in ('id', 'action')}
                    ack['success'] = False
                    done = False
                    try:
                        privacy, done = execute_action(qmp, instruction, output, result, privacy)
                        ack['success'] = True
                    except (ValueError, RuntimeError):
                        pass  # Never echo an input value, password, key or answer.
                    finally:
                        instruction.clear()
                    write_json(output / 'ack.json', ack)
                    if done: break
                time.sleep(.1)
            else:
                result['completion'] = 'signal' if STOP else 'timeout_requires_review'
            result['qemu_status'] = qmp.command('query-status')
            if not privacy: qmp.screenshot('final.png')
    except Exception as error:
        result['completion'] = 'controller_error'
        result['error_type'] = type(error).__name__
        raise RuntimeError('Installed QA controller stopped; inspect bounded evidence files.') from None
    finally:
        result['elapsed_seconds'] = round(time.monotonic() - started, 2)
        write_json(output / 'result.json', result)
        if qmp and process and process.poll() is None:
            try: qmp.command('quit')
            except (OSError, ValueError, RuntimeError): pass
        if process and process.poll() is None:
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate(); process.wait(timeout=5)
        if qmp: qmp.connection.close()
    return 0 if result['completion'] == 'reviewed' and all(result[field] for field in CHECKS) else 2


if __name__ == '__main__': raise SystemExit(main())
