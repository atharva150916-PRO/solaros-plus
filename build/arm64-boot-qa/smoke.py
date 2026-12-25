#!/usr/bin/python3
"""Inspect a finished ARM64 ISO in a private, read-only UEFI virtual machine.

Preparation/dry run (never launches QEMU):
  docker exec solaros-plus-builder python3 /work/build/arm64-boot-qa/smoke.py

After the build is complete and the parent has released RAM:
  docker exec solaros-plus-builder python3 /work/build/arm64-boot-qa/smoke.py --start

The monitor saves screenshots throughout boot and accepts a control.json file
in the output directory. Its actions are capture, close-welcome, finish, stop.
A finish action must explicitly provide desktop_verified:true after screenshot
inspection; merely reaching a running QEMU process does not count as a pass.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import subprocess
import time

MIB = 1024 * 1024
FLASH_SIZE = 64 * MIB
DEFAULT_ISO = Path('/image-build/arm64/SolarOS-Plus-0.2.0-preview-arm64.iso')
DEFAULT_OUTPUT = Path('/work/build/arm64-boot-qa')
DEFAULT_RUNTIME = Path('/image-build/arm64-qa')
FIRMWARE_CODE = Path('/usr/share/AAVMF/AAVMF_CODE.fd')
FIRMWARE_VARS = Path('/usr/share/AAVMF/AAVMF_VARS.fd')
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)')
STOP = False


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(MIB), b''):
            digest.update(block)
    return digest.hexdigest()


def memory_headroom(memory_mib):
    cgroup = Path('/sys/fs/cgroup')
    try:
        current = int((cgroup / 'memory.current').read_text())
        maximum_text = (cgroup / 'memory.max').read_text().strip()
        maximum = None if maximum_text == 'max' else int(maximum_text)
    except (OSError, ValueError):
        return {'checked': False}
    # Guest RAM, TCG cache/process overhead, firmware copy and I/O headroom.
    required = (memory_mib + 512) * MIB
    result = {'checked': True, 'used_bytes': current, 'limit_bytes': maximum,
              'required_headroom_bytes': required}
    if maximum is not None and maximum - current < required:
        raise RuntimeError('Not enough cgroup RAM headroom for QA. Finish build/RAM cleanup first: ' + json.dumps(result))
    return result


def command_line(args, code_path, vars_path):
    runtime = args.runtime
    command = ['qemu-system-aarch64', '-name', 'SolarOS-plus-arm64-readonly-UEFI-QA',
               '-machine', 'virt,gic-version=3', '-cpu', args.cpu,
               '-accel', 'tcg,tb-size=64', '-smp', '2', '-m', str(args.memory),
               '-drive', 'if=pflash,unit=0,format=raw,readonly=on,file=' + str(code_path),
               '-drive', 'if=pflash,unit=1,format=raw,file=' + str(vars_path),
               '-device', 'virtio-scsi-pci,id=scsi',
               '-drive', 'if=none,id=livecd,media=cdrom,format=raw,readonly=on,file=' + str(args.iso),
               '-device', 'scsi-cd,drive=livecd,bus=scsi.0,bootindex=1',
               '-device', 'virtio-gpu-pci', '-device', 'virtio-rng-pci,id=qa_rng',
               '-device', 'qemu-xhci,id=xhci',
               '-device', 'usb-kbd,bus=xhci.0', '-device', 'usb-tablet,bus=xhci.0',
               '-audiodev', 'none,id=qa_audio', '-device', 'ich9-intel-hda',
               '-device', 'hda-duplex,audiodev=qa_audio',
               '-display', 'none', '-nic', 'none', '-no-reboot',
               '-qmp', 'unix:' + str(runtime / 'qa.qmp') + ',server=on,wait=off',
               '-chardev', 'socket,id=serial0,path=' + str(runtime / 'qa.serial') + ',server=on,wait=off,logfile=' + str(args.output / 'qemu-serial.log'),
               '-serial', 'chardev:serial0', '-pidfile', str(runtime / 'qa.pid')]
    return command


def connect(path, process, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited before its sockets became available. Inspect qemu.log.')
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.connect(str(path))
            connection.settimeout(10)
            return connection
        except (FileNotFoundError, ConnectionRefusedError):
            connection.close()
            time.sleep(.1)
    raise TimeoutError('Socket did not become available: ' + str(path))


class QMP:
    def __init__(self, connection, output):
        self.connection = connection
        self.stream = connection.makefile('rb')
        self.output = output
        self.greeting = json.loads(self.stream.readline())
        self.command('qmp_capabilities')

    def command(self, name, arguments=None):
        request = {'execute': name}
        if arguments is not None:
            request['arguments'] = arguments
        self.connection.sendall(json.dumps(request).encode() + b'\r\n')
        while True:
            line = self.stream.readline()
            if not line:
                raise RuntimeError('QMP connection closed.')
            response = json.loads(line)
            if 'error' in response:
                raise RuntimeError(response['error'])
            if 'return' in response:
                return response['return']

    def screenshot(self, name):
        path = self.output / name
        self.command('screendump', {'filename': str(path), 'format': 'png'})
        temporary = self.output / 'latest.tmp.png'
        shutil.copyfile(path, temporary)
        temporary.replace(self.output / 'latest.png')
        return path


class SerialInspector:
    """Optional, bounded login; screenshots never depend on serial success."""
    def __init__(self, connection, output, enable_login):
        self.connection = connection
        self.connection.setblocking(False)
        self.log = (output / 'serial.log').open('wb')
        self.output = output
        self.enable_login = enable_login
        self.tail = ''
        self.state = 'login'
        self.attempts = 0
        self.last_username = -100
        self.success = False

    def poll(self):
        ready, _, _ = select.select([self.connection], [], [], 0)
        if not ready:
            return
        data = self.connection.recv(65536)
        if not data:
            return
        self.log.write(data)
        self.log.flush()
        self.tail = (self.tail + ANSI.sub('', data.decode('utf-8', 'replace')))[-64000:]
        if not self.enable_login:
            return
        now = time.monotonic()
        if re.search(r'login:\s*$', self.tail) and self.attempts < 3 and now - self.last_username > 10:
            self.connection.sendall(b'solaros\n')
            self.last_username = now
            self.attempts += 1
            self.state = 'password'
            self.tail = ''
            print('Serial login attempt %d of 3.' % self.attempts, flush=True)
        elif self.state == 'password' and re.search(r'Password:\s*$', self.tail):
            self.connection.sendall(b'live\n')
            self.state = 'shell'
            self.tail = ''
        elif self.state in ('password', 'shell') and re.search(r'[$#]\s*$', self.tail):
            command = "printf '\\nQA_BEGIN\\n'; cat /etc/os-release; uname -m; id; cat /usr/lib/originos/originos/__init__.py; systemctl is-active lightdm; ps -eo user,args | grep -E '[o]riginos|[o]penbox|[X]org|[p]icom|[p]ipewire|[w]ireplumber'; export XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; systemctl --user --no-pager is-active pipewire.service wireplumber.service pipewire-pulse.service; wpctl status; cat $XDG_RUNTIME_DIR/solaros/audio-status.json; cat /proc/asound/cards; printf '\\nQA_END\\n'\n"
            self.connection.sendall(command.encode())
            self.state = 'facts'
            self.tail = ''
        elif self.state == 'facts' and re.search(r'\r?\nQA_END\r?\n', self.tail):
            (self.output / 'guest-facts.txt').write_text(self.tail)
            self.success = True
            self.state = 'done'
            print('Guest facts collected; screenshot review still required.', flush=True)

    def close(self):
        self.log.close()
        self.connection.close()


def signal_stop(_signum, _frame):
    global STOP
    STOP = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', action='store_true', help='Explicitly authorize launch after image build and RAM cleanup')
    parser.add_argument('--iso', type=Path, default=DEFAULT_ISO)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--runtime', type=Path, default=DEFAULT_RUNTIME)
    parser.add_argument('--memory', type=int, choices=(2048, 3072), default=2048)
    parser.add_argument('--cpu', choices=('cortex-a72', 'max'), default='cortex-a72')
    parser.add_argument('--boot-timeout', type=int, default=600)
    parser.add_argument('--screenshot-every', type=int, default=20)
    parser.add_argument('--login', action='store_true', help='Try solaros/live on optional ttyAMA0 serial getty')
    parser.add_argument('--sha256', help='Expected checksum of the completed ISO')
    args = parser.parse_args()
    if args.boot_timeout < 1 or args.screenshot_every < 5:
        parser.error('Use a positive boot timeout and screenshot interval of at least five seconds.')
    code_path, vars_template = FIRMWARE_CODE, FIRMWARE_VARS
    planned = command_line(args, code_path, args.runtime / 'vars.fd')
    if not args.start:
        print(json.dumps({'mode': 'prepare_only', 'launch_requires': '--start after parent confirms build completion and RAM cleanup',
                          'iso': str(args.iso), 'firmware_code': str(code_path), 'firmware_vars_template': str(vars_template),
                          'expected_firmware_bytes_each': FLASH_SIZE, 'qemu': planned}, indent=2))
        return 0
    if not shutil.which('qemu-system-aarch64'):
        raise RuntimeError('qemu-system-arm must be installed in the builder before launch.')
    for path in (code_path, vars_template):
        if not path.is_file() or path.stat().st_size != FLASH_SIZE:
            raise RuntimeError('Require Debian AAVMF full64MiB firmware files; refusing partial/legacy flash: ' + str(path))
    if not args.iso.is_file() or args.iso.stat().st_size == 0:
        raise RuntimeError('The completed ARM64 ISO is missing: ' + str(args.iso))
    headroom = memory_headroom(args.memory)
    iso_hash = sha256(args.iso)
    if args.sha256 and iso_hash.lower() != args.sha256.lower():
        raise RuntimeError('ISO checksum differs from the expected completed build.')
    args.output.mkdir(parents=True, exist_ok=True)
    args.runtime.mkdir(parents=True, exist_ok=True)
    control = args.output / 'control.json'
    if control.exists():
        raise RuntimeError('Remove or rename the previous control.json before starting a new QA run.')
    variables = args.runtime / 'vars.fd'
    for name in ('qa.qmp', 'qa.serial', 'qa.pid'):
        path = args.runtime / name
        if path.exists():
            raise RuntimeError('QA runtime already contains a socket/PID; inspect existing VM first: ' + str(path))
    shutil.copyfile(vars_template, variables)
    manifest = {'architecture': 'arm64', 'iso': str(args.iso), 'iso_bytes': args.iso.stat().st_size,
                'iso_sha256': iso_hash, 'memory_mib': args.memory, 'cpus': 2, 'headroom': headroom,
                'firmware_code': str(code_path), 'firmware_code_bytes': code_path.stat().st_size,
                'firmware_vars_template': str(vars_template), 'private_vars': str(variables), 'qemu': planned,
                'isolation': 'Read-only optical ISO; private RAM firmware variables; no writable guest disk, NIC, host audio, KVM or host folder.'}
    (args.output / 'launch.json').write_text(json.dumps(manifest, indent=2) + '\n')
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal_stop)
    result = {'uefi_live_desktop_verified': False, 'serial_facts_collected': False, 'memory_mib': args.memory,
              'scope': 'Actual ARM64 ISO UEFI live boot on virtual hardware only. Installation and physical ARM machines are not tested.'}
    qmp = serial = None
    screenshots = []
    started = time.monotonic()
    with (args.output / 'qemu.log').open('w') as errors:
        process = subprocess.Popen(planned, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors)
        try:
            qmp = QMP(connect(args.runtime / 'qa.qmp', process), args.output)
            serial = SerialInspector(connect(args.runtime / 'qa.serial', process), args.output, args.login)
            print('ARM64 UEFI QEMU started; ISO read-only, %dMiB, two TCG CPUs.' % args.memory, flush=True)
            print('Inspect latest.png; control actions: capture, close-welcome, finish, stop.', flush=True)
            last_capture = -args.screenshot_every
            while not STOP and time.monotonic() - started < args.boot_timeout:
                if process.poll() is not None:
                    raise RuntimeError('QEMU exited during boot; inspect qemu.log and serial.log.')
                elapsed = time.monotonic() - started
                serial.poll()
                if elapsed - last_capture >= args.screenshot_every:
                    name = 'boot-%03d.png' % elapsed
                    qmp.screenshot(name)
                    screenshots.append(name)
                    last_capture = elapsed
                    print('Boot %ds; screenshot=%s; serial=%s.' % (elapsed, name, serial.state), flush=True)
                if control.is_file():
                    instruction = json.loads(control.read_text())
                    control.unlink()
                    action = instruction.get('action')
                    if action == 'capture':
                        name = 'capture-%03d.png' % elapsed
                        qmp.screenshot(name)
                        screenshots.append(name)
                    elif action == 'close-welcome':
                        qmp.screenshot('desktop-first.png')
                        qmp.command('human-monitor-command', {'command-line': 'sendkey alt-f4'})
                    elif action == 'finish':
                        qmp.screenshot('desktop.png')
                        screenshots.append('desktop.png')
                        result['uefi_live_desktop_verified'] = instruction.get('desktop_verified') is True
                        result['visual_review_note'] = instruction.get('note', '')
                        result['completion'] = 'reviewed'
                        break
                    elif action == 'stop':
                        result['completion'] = 'stopped_by_controller'
                        break
                    else:
                        print('Unknown control action ignored: ' + str(action), flush=True)
                time.sleep(.15)
            else:
                result['completion'] = 'signal' if STOP else 'timeout_requires_screenshot_review'
            qmp.screenshot('final.png')
            result['qemu_status'] = qmp.command('query-status')
        except Exception as error:
            result['completion'] = 'error'
            result['error'] = str(error)
            raise
        finally:
            result['elapsed_seconds'] = round(time.monotonic() - started, 1)
            result['screenshots'] = screenshots
            result['serial_facts_collected'] = bool(serial and serial.success)
            (args.output / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
            if qmp and process.poll() is None:
                try:
                    qmp.command('quit')
                except (OSError, ValueError, RuntimeError):
                    pass
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)
            if serial:
                serial.close()
            print(json.dumps(result), flush=True)
    return 0 if result['uefi_live_desktop_verified'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
