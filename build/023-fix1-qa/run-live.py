#!/usr/bin/python3
"""Read-only UEFI review of the SolarOS 0.2.3 Pro+ release image.

Without --start this prints the planned VM and performs no execution. After
launch, inspect output/latest.png and send an explicit review through control.json.
There is no automatic desktop pass and no writable guest installation disk.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import time

HELPER = Path(__file__).resolve().parents[1] / '023-boot-qa/qa_support.py'
spec = importlib.util.spec_from_file_location('solaros_prior_qa', HELPER)
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)
STOP = False
PACKAGE_VERSION = '0.2.3+pro1'
MODULE_VERSION = '0.2.3 Pro+'
CONTROL_PATH = Path(__file__).with_name('run-installed.py')
control_spec = importlib.util.spec_from_file_location('solaros_live_controls', CONTROL_PATH)
controls = importlib.util.module_from_spec(control_spec)
control_spec.loader.exec_module(controls)
controls.ACTIONS.update(('close-welcome', 'terminal-check'))
TERMINAL_COMMAND = ('clear; dpkg-query -W solaros-desktop; '
                    'cat /usr/lib/originos/originos/__init__.py; uname -m; '
                    'systemctl is-active lightdm systemd-timesyncd; '
                    'systemctl --user is-active pipewire pipewire-pulse wireplumber; '
                    'pgrep -a picom')


def firmware(arch):
    if arch == 'arm64':
        pair = (Path('/usr/share/AAVMF/AAVMF_CODE.fd'), Path('/usr/share/AAVMF/AAVMF_VARS.fd'))
        if any(not p.is_file() or p.stat().st_size != 64 * 1024 * 1024 for p in pair):
            raise RuntimeError('ARM64 requires the complete Debian 64MiB AAVMF code/vars pair.')
    else:
        pair = (Path('/usr/share/OVMF/OVMF_CODE_4M.fd'), Path('/usr/share/OVMF/OVMF_VARS_4M.fd'))
        if any(not p.is_file() or p.stat().st_size == 0 for p in pair):
            raise RuntimeError('AMD64 requires the matching Debian OVMF 4M code/vars pair.')
    return pair


def command(args, code, variables):
    arm = args.arch == 'arm64'
    executable = 'qemu-system-aarch64' if arm else 'qemu-system-x86_64'
    cmd = [executable, '-name', f'SolarOS-Plus-0.2.3-Pro+-{args.arch}-UEFI-QA',
           '-machine', 'virt,gic-version=3' if arm else 'q35',
           '-cpu', 'cortex-a72' if arm else 'max', '-accel', 'tcg,tb-size=64',
           '-smp', str(args.cpus), '-m', str(args.memory),
           '-drive', f'if=pflash,unit=0,format=raw,readonly=on,file={code}',
           '-drive', f'if=pflash,unit=1,format=raw,file={variables}']
    if arm:
        cmd += ['-device', 'virtio-scsi-pci,id=scsi',
                '-drive', f'if=none,id=livecd,media=cdrom,format=raw,readonly=on,file={args.iso}',
                '-device', 'scsi-cd,drive=livecd,bus=scsi.0,bootindex=1',
                '-device', 'virtio-gpu-pci']
    else:
        cmd += ['-drive', f'file={args.iso},media=cdrom,format=raw,readonly=on',
                '-boot', 'order=d', '-vga', 'none', '-device', 'virtio-vga']
    cmd += ['-device', 'virtio-rng-pci,id=qa_rng',
            '-device', 'qemu-xhci,id=xhci', '-device', 'usb-kbd,bus=xhci.0',
            '-device', 'usb-tablet,bus=xhci.0', '-audiodev', 'none,id=qa_audio',
            '-device', 'ich9-intel-hda', '-device', 'hda-duplex,audiodev=qa_audio',
            '-display', 'none', '-nic', 'none', '-no-reboot',
            '-qmp', f'unix:{args.runtime / "qa.qmp"},server=on,wait=off',
            '-chardev', f'socket,id=serial0,path={args.runtime / "qa.serial"},server=on,wait=off,logfile={args.output / "qemu-serial.log"}',
            '-serial', 'chardev:serial0', '-pidfile', str(args.runtime / 'qa.pid')]
    return cmd


class AnsweringSocket:
    """Answer the serial terminal-size query that otherwise blocks some gettys."""
    def __init__(self, connection):
        self.connection = connection

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def recv(self, count):
        data = self.connection.recv(count)
        if b'\x1b[6n' in data:
            self.connection.sendall(b'\x1b[24;80R')
        return data


def terminal_check(qmp, output):
    # This only reads status from the live VM; it does not install or update it.
    qmp.command('human-monitor-command', {'command-line': 'sendkey meta_l-r 80'})
    time.sleep(3)
    qmp.command('human-monitor-command', {'command-line': 'sendkey meta_l-up 80'})
    # HMP returns before the held hotkey releases; let Meta clear before text.
    time.sleep(.35)
    controls.keyboard.type_text(qmp, TERMINAL_COMMAND)
    qmp.command('human-monitor-command', {'command-line': 'sendkey ret 80'})
    time.sleep(4)
    qmp.screenshot('terminal-version-services.png')
    return {'command': TERMINAL_COMMAND, 'screenshot': 'terminal-version-services.png',
            'status': 'captured_requires_visual_review'}


def stop(_signal, _frame):
    global STOP
    STOP = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arch', choices=('amd64', 'arm64'), default='amd64')
    parser.add_argument('--iso', required=True, type=Path)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--start', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--runtime', type=Path)
    parser.add_argument('--memory', type=int, choices=(2048, 3072), default=2048)
    parser.add_argument('--cpus', type=int, choices=(1, 2), default=2)
    parser.add_argument('--boot-timeout', type=int, default=1200)
    parser.add_argument('--screenshot-every', type=int, default=20)
    parser.add_argument('--login', action='store_true')
    args = parser.parse_args()
    args.output = args.output or Path('/work/build/023-fix1-qa/live-20261207')
    args.runtime = args.runtime or Path('/image-build/live-proplus-qa')
    if not args.iso.is_absolute() or not args.output.is_absolute() or not args.runtime.is_absolute():
        parser.error('ISO, output, and runtime paths must be absolute.')
    if any(',' in str(path) for path in (args.iso, args.output, args.runtime)):
        parser.error('QEMU paths must not contain commas.')
    if not 1 <= args.boot_timeout <= 1800 or not 5 <= args.screenshot_every <= 120:
        parser.error('Use bounded timeout1–1800s and screenshot interval5–120seconds.')
    if len(args.sha256) != 64 or any(c not in '0123456789abcdefABCDEF' for c in args.sha256):
        parser.error('Supply the completed ISO SHA-256 digest.')
    code, template = firmware(args.arch) if args.start else (
        Path('/usr/share/AAVMF/AAVMF_CODE.fd' if args.arch == 'arm64' else '/usr/share/OVMF/OVMF_CODE_4M.fd'),
        Path('/usr/share/AAVMF/AAVMF_VARS.fd' if args.arch == 'arm64' else '/usr/share/OVMF/OVMF_VARS_4M.fd'))
    cmd = command(args, code, args.runtime / 'vars.fd')
    if not args.start:
        print(json.dumps({'mode': 'prepare_only', 'expected_iso_sha256': args.sha256,
                          'package_version': PACKAGE_VERSION, 'module_version': MODULE_VERSION,
                          'qemu': cmd, 'output': str(args.output)}, indent=2))
        return 0
    if not shutil.which(cmd[0]):
        raise RuntimeError('Missing system emulator: ' + cmd[0])
    if not args.iso.is_file() or prior.sha256(args.iso).lower() != args.sha256.lower():
        raise RuntimeError('Completed ISO is missing or differs from its expected SHA-256.')
    if (args.output / 'result.json').exists() or (args.output / 'launch.json').exists():
        raise RuntimeError('Choose a fresh output directory to preserve prior evidence.')
    headroom = prior.memory_headroom(args.memory)
    args.output.mkdir(parents=True, mode=0o755, exist_ok=True)
    args.output.chmod(0o755)
    args.runtime.mkdir(parents=True, mode=0o700, exist_ok=True)
    for name in ('qa.qmp', 'qa.serial', 'qa.pid'):
        if (args.runtime / name).exists():
            raise RuntimeError('Existing QA runtime; inspect it before starting another VM.')
    control = args.output / 'control.json'
    if control.exists():
        raise RuntimeError('A stale control.json exists; review it before starting.')
    shutil.copyfile(template, args.runtime / 'vars.fd')
    manifest = {'architecture': args.arch, 'target_component_version': PACKAGE_VERSION, 'package_version': PACKAGE_VERSION, 'module_version': MODULE_VERSION,
                'iso': str(args.iso), 'iso_bytes': args.iso.stat().st_size,
                'iso_sha256': args.sha256.lower(), 'memory_mib': args.memory,
                'cpus': args.cpus, 'headroom': headroom, 'qemu': cmd,
                'isolation': 'Read-only ISO; private firmware vars; no writable guest disk, NIC, KVM, host folder or host audio.'}
    controls.write_json(args.output / 'launch.json', manifest)
    result = {'architecture': args.arch, 'target_component_version': PACKAGE_VERSION, 'package_version': PACKAGE_VERSION, 'module_version': MODULE_VERSION,
              'iso_sha256': args.sha256.lower(), 'uefi_live_desktop_verified': False,
              'component_version_verified': False, 'serial_facts_collected': False,
              'scope': 'Actual ISO UEFI live boot on virtual hardware only; installation and physical machines are not tested.'}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    process = qmp = serial = None
    screenshots = []
    result['screenshots'] = screenshots
    privacy = False
    started = time.monotonic()
    try:
        with (args.output / 'qemu.log').open('w') as errors:
            os.fchmod(errors.fileno(), 0o644)
            process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, umask=0o022)
            qmp = prior.QMP(prior.connect(args.runtime / 'qa.qmp', process), args.output)
            connection = AnsweringSocket(prior.connect(args.runtime / 'qa.serial', process))
            serial = prior.SerialInspector(connection, args.output, args.login)
            last = -args.screenshot_every
            print('UEFI QA started; inspect latest.png before recording a pass.', flush=True)
            while not STOP and time.monotonic() - started < args.boot_timeout:
                if process.poll() is not None:
                    raise RuntimeError('QEMU exited; inspect qemu.log.')
                elapsed = time.monotonic() - started
                serial.poll()
                if not privacy and elapsed - last >= args.screenshot_every:
                    name = f'boot-{int(elapsed):03d}.png'
                    qmp.screenshot(name)
                    screenshots.append(name)
                    last = elapsed
                    print(f'Boot {int(elapsed)}s; serial={serial.state}', flush=True)
                if control.is_file():
                    instruction = controls.read_control(control)
                    action = instruction.get('action')
                    ack = {key: instruction[key] for key in ('id', 'action')}
                    ack['success'] = False
                    done = False
                    try:
                        if action == 'close-welcome':
                            if privacy: raise ValueError('Capture suppressed during privacy mode.')
                            qmp.screenshot('desktop-first.png')
                            qmp.command('human-monitor-command', {'command-line': 'sendkey alt-f4 80'})
                        elif action == 'terminal-check':
                            if privacy: raise ValueError('Capture suppressed during privacy mode.')
                            result['terminal_check'] = terminal_check(qmp, args.output)
                        elif action == 'finish':
                            if type(instruction.get('desktop_verified')) is not bool or type(instruction.get('version_verified')) is not bool:
                                raise ValueError('Desktop and package/module review need explicit booleans.')
                            note = instruction.get('note', '')
                            if not isinstance(note, str) or len(note) > 4000:
                                raise ValueError('Use a bounded review note without credentials.')
                            if 'trash_verified' in instruction and type(instruction['trash_verified']) is not bool:
                                raise ValueError('Trash review needs an explicit boolean.')
                            if not privacy: qmp.screenshot('desktop.png')
                            result['uefi_live_desktop_verified'] = instruction['desktop_verified']
                            result['component_version_verified'] = instruction['version_verified']
                            result['visual_review_note'] = note
                            if 'trash_verified' in instruction:
                                result['trash_verified'] = instruction['trash_verified']
                            result['completion'] = 'reviewed'
                            done = True
                        else:
                            privacy, done = controls.execute_action(qmp, instruction, args.output, result, privacy)
                        ack['success'] = True
                    except (ValueError, RuntimeError):
                        pass
                    finally:
                        instruction.clear()
                    controls.write_json(args.output / 'ack.json', ack)
                    if done: break
                time.sleep(.15)
            else:
                result['completion'] = 'signal' if STOP else 'timeout_requires_review'
            if not privacy: qmp.screenshot('final.png')
            result['qemu_status'] = qmp.command('query-status')
    except Exception as error:
        result['completion'] = 'error'
        result['error_type'] = type(error).__name__
        raise RuntimeError('Live QA controller stopped; inspect bounded evidence files.') from None
    finally:
        result['elapsed_seconds'] = round(time.monotonic() - started, 1)
        result['screenshots'] = screenshots
        result['serial_facts_collected'] = bool(serial and serial.success)
        controls.write_json(args.output / 'result.json', result)
        if qmp and process and process.poll() is None:
            try:
                qmp.command('quit')
            except (OSError, ValueError, RuntimeError):
                pass
        if process and process.poll() is None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
        if serial:
            serial.close()
    return 0 if result['uefi_live_desktop_verified'] and result['component_version_verified'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
