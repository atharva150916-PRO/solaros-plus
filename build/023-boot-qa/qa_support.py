"""Bounded read-only QEMU support for SolarOS 0.2.3 boot review."""

import hashlib
import json
from pathlib import Path
import re
import select
import shutil
import socket
import time

MIB = 1024 * 1024

ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)')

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
