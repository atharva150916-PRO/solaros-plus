#!/usr/bin/python3
"""Read-only UEFI smoke boot of the completed SolarOS+ ISO.

Run inside the existing builder:
  docker exec solaros-plus-builder python3 /work/build/boot-qa/smoke.py

The optical image is read-only; all firmware writes use a private RAM copy.
No host audio device, KVM, network, shared folder, or writable guest disk is used.
"""
import argparse
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import time

ISO = Path('/work/dist/SolarOS-Plus-0.2.0-preview-amd64.iso')
LOG = Path('/work/build/image-build.log')
OUTPUT = Path('/work/build/boot-qa')
RAM = Path('/image-build')


def wait_for_build(timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        log = LOG.read_text(errors='replace') if LOG.exists() else ''
        if re.search(r'^BUILT\s+' + re.escape(str(ISO)) + r'\s', log, re.M) and ISO.is_file():
            return
        if any(marker in log for marker in ('Traceback (most recent call last):', 'subprocess.CalledProcessError:', 'RuntimeError:')):
            raise RuntimeError('Image build failed; QEMU was not started. See image-build.log.')
        time.sleep(3)
    raise TimeoutError('ISO build did not finish before the smoke-test wait expired.')


def connect(path, process, timeout=30):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited before its sockets became available.')
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.connect(str(path))
            connection.settimeout(2)
            return connection
        except (FileNotFoundError, ConnectionRefusedError):
            connection.close()
            time.sleep(.1)
    raise TimeoutError('QEMU socket was not ready: ' + str(path))


class QMP:
    def __init__(self, connection):
        self.connection = connection
        self.stream = connection.makefile('rb')
        self.greeting = json.loads(self.stream.readline())
        self.command('qmp_capabilities')

    def command(self, name, arguments=None):
        command = {'execute': name}
        if arguments is not None:
            command['arguments'] = arguments
        self.connection.sendall(json.dumps(command).encode() + b'\r\n')
        while True:
            response = json.loads(self.stream.readline())
            if 'return' in response:
                return response['return']
            if 'error' in response:
                raise RuntimeError(response['error'])

    def screenshot(self, filename):
        return self.command('screendump', {'filename': str(OUTPUT / filename), 'format': 'png'})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--memory', type=int, default=2048)
    parser.add_argument('--wait-build', type=int, default=1200)
    parser.add_argument('--boot-timeout', type=int, default=420)
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    print('Waiting for completed ISO build marker.', flush=True)
    wait_for_build(args.wait_build)
    print('Completed ISO found; starting AMD64 UEFI QEMU smoke boot.', flush=True)
    variables = RAM / 'qa-vars.fd'
    shutil.copyfile('/usr/share/OVMF/OVMF_VARS_4M.fd', variables)
    qmp_path, serial_path = RAM / 'qa.qmp', RAM / 'qa.serial'
    for path in (qmp_path, serial_path):
        path.unlink(missing_ok=True)
    command = ['qemu-system-x86_64', '-name', 'SolarOS-plus-readonly-UEFI-QA',
               '-machine', 'q35', '-accel', 'tcg,tb-size=64', '-cpu', 'max',
               '-smp', '2', '-m', str(args.memory),
               '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
               '-drive', 'if=pflash,format=raw,file=' + str(variables),
               '-drive', 'file=' + str(ISO) + ',media=cdrom,format=raw,readonly=on',
               '-boot', 'order=d', '-vga', 'none', '-device', 'virtio-vga',
               '-audiodev', 'none,id=qa_audio', '-device', 'ich9-intel-hda',
               '-device', 'hda-duplex,audiodev=qa_audio',
               '-display', 'none', '-nic', 'none', '-no-reboot',
               '-qmp', 'unix:' + str(qmp_path) + ',server=on,wait=off',
               '-chardev', 'socket,id=serial0,path=' + str(serial_path) + ',server=on,wait=off,logfile=' + str(OUTPUT / 'qemu-serial.log'),
               '-serial', 'chardev:serial0', '-pidfile', str(RAM / 'qa.pid')]
    (OUTPUT / 'launch.json').write_text(json.dumps({'iso': str(ISO), 'memory_mib': args.memory,
                                                  'firmware_code': '/usr/share/OVMF/OVMF_CODE_4M.fd',
                                                  'qemu': command}, indent=2) + '\n')
    with (OUTPUT / 'qemu.log').open('w') as errors, (OUTPUT / 'serial.log').open('wb') as terminal:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors)
        qmp = None
        serial = None
        started = time.monotonic()
        state = 'login'
        tail = ''
        facts_sent = False
        capture_at = None
        success = False
        try:
            qmp = QMP(connect(qmp_path, process))
            serial = connect(serial_path, process)
            serial.setblocking(False)
            print('QEMU running with private 4M OVMF variables and emulated HDA audio.', flush=True)
            last_capture = -60
            while time.monotonic() - started < args.boot_timeout:
                if process.poll() is not None:
                    raise RuntimeError('QEMU exited during boot; inspect qemu.log.')
                elapsed = time.monotonic() - started
                ready, _, _ = select.select([serial], [], [], .4)
                if ready:
                    data = serial.recv(65536)
                    if data:
                        terminal.write(data)
                        terminal.flush()
                        if b'\x1b[6n' in data:
                            serial.sendall(b'\x1b[24;80R')
                        text = data.decode('utf-8', 'replace')
                        tail = (tail + text)[-32000:]
                        if state in ('login', 'password', 'shell') and re.search(r'login:\s*$', tail):
                            serial.sendall(b'solaros\r')
                            tail = ''
                            state = 'password'
                            print('Serial login prompt reached.', flush=True)
                        elif state == 'password' and re.search(r'Password:\s*$', tail):
                            serial.sendall(b'live\r')
                            tail = ''
                            state = 'shell'
                        elif state in ('shell', 'password') and re.search(r'[$#]\s*$', tail):
                            guest = """printf '\\nQA_BEGIN\\n'; cat /etc/os-release; uname -m; id; cat /usr/lib/originos/originos/__init__.py; systemctl is-active lightdm; loginctl list-sessions --no-legend; ps -eo user,args | grep -E '[o]riginos|[o]penbox|[X]org|[p]icom|[p]ipewire|[w]ireplumber'; export XDG_RUNTIME_DIR=/run/user/$(id -u); export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus; systemctl --user --no-pager is-active pipewire.service wireplumber.service pipewire-pulse.service; wpctl status; cat $XDG_RUNTIME_DIR/solaros/audio-status.json; cat /proc/asound/cards; printf '\\nQA_END\\n'\n"""
                            serial.sendall(guest.encode())
                            facts_sent = True
                            state = 'facts'
                            print('Live user login succeeded; collecting desktop and audio facts.', flush=True)
                        elif state == 'facts' and re.search(r'\r?\nQA_END\r?\n', tail):
                            (OUTPUT / 'guest-facts.txt').write_text(tail)
                            capture_at = elapsed + 8
                            state = 'capture'
                            print('Guest service facts collected; waiting for desktop paint.', flush=True)
                if elapsed - last_capture >= 60:
                    try:
                        qmp.screenshot('boot-%03d.png' % elapsed)
                    except RuntimeError as error:
                        print('Intermediate screenshot unavailable:', error, flush=True)
                    last_capture = elapsed
                    print('Boot elapsed %ds; serial state %s.' % (elapsed, state), flush=True)
                if state == 'capture' and elapsed >= capture_at:
                    qmp.screenshot('desktop-first.png')
                    qmp.command('human-monitor-command', {'command-line': 'sendkey alt-f4'})
                    time.sleep(2)
                    qmp.screenshot('desktop.png')
                    success = True
                    break
            if not success:
                if qmp:
                    qmp.screenshot('timeout.png')
                raise TimeoutError('Guest did not reach serial login and desktop facts in time. State: ' + state)
            status = qmp.command('query-status')
            result = {'serial_login': True, 'guest_facts_collected': facts_sent,
                      'memory_mib': args.memory, 'elapsed_seconds': round(time.monotonic() - started, 1),
                      'qemu_status': status, 'screenshots': ['desktop-first.png', 'desktop.png'],
                      'limits': 'UEFI live boot and virtual-device smoke only; no installation or real hardware claim.'}
            (OUTPUT / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
            print('Boot smoke complete; screenshot and serial evidence saved.', flush=True)
        finally:
            if qmp and process.poll() is None:
                try:
                    qmp.command('quit')
                except (OSError, ValueError, RuntimeError):
                    pass
            if process.poll() is None:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=10)
            if serial:
                serial.close()


if __name__ == '__main__':
    main()
