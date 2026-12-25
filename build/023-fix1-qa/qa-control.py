#!/usr/bin/python3
"""Send sequential fixture UI actions to the installed-root QA controller.

Input is a JSON action or list on stdin (one line when using a TTY). Fixture
passwords/keys must never be argv values. Output and acknowledgements contain
only request id/action/success, never action payloads. Use one writer at a time.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import termios
import time
import uuid

ACTIONS = {'keys', 'text', 'click', 'capture', 'privacy', 'finish', 'stop'}
DOCKER = ['env', '-u', 'DOCKER_HOST', '-u', 'DOCKER_CONTEXT', '-u', 'DOCKER_TLS',
          '-u', 'DOCKER_TLS_VERIFY', '-u', 'DOCKER_CERT_PATH',
          'docker', '--host=unix:///var/run/docker.sock']
REMOTE_WRITE = '''import fcntl,json,os,stat,sys,uuid
from pathlib import Path
directory=Path(sys.argv[1])
path=directory/'control.json'
data=sys.stdin.buffer.read(65537)
if not 0<len(data)<=65536: raise SystemExit(2)
value=json.loads(data)
lockfd=os.open(directory/'.qa-control.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
with os.fdopen(lockfd,'r+b') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX)
 if path.exists() or path.is_symlink(): raise SystemExit(2)
 temporary=directory/('.control-'+uuid.uuid4().hex+'.new')
 try:
  fd=os.open(temporary,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
  with os.fdopen(fd,'wb') as stream:
   stream.write(data);stream.flush();os.fsync(stream.fileno())
  temporary.replace(path)
 finally:
  temporary.unlink(missing_ok=True)
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='solaros-023-fix1-builder')
    parser.add_argument('--output', type=Path, default=Path('/workspace/SolarOS-plus/build/023-fix1-qa/installed-20261207'))
    parser.add_argument('--guest-output', type=Path)
    parser.add_argument('--timeout', type=int, default=45)
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', args.container) or not 5 <= args.timeout <= 180:
        parser.error('Use a valid owned container and bounded timeout5–180s.')
    output = args.output.resolve()
    project = Path(__file__).resolve().parents[2]
    if not output.is_relative_to(project / 'build/023-fix1-qa'):
        parser.error('Use the installed-QA evidence directory under this project.')
    guest_output = args.guest_output or Path('/work') / output.relative_to(project)
    if not guest_output.is_absolute() or '..' in guest_output.parts or not guest_output.is_relative_to('/work/build/023-fix1-qa'):
        parser.error('Use the matching /work/build/023-fix1-qa guest evidence path.')
    allowed_actions = ACTIONS | ({'close-welcome', 'terminal-check'} if output.name.startswith('live') else set())
    if sys.stdin.isatty():
        settings = termios.tcgetattr(sys.stdin); settings[3] &= ~termios.ECHO
        termios.tcsetattr(sys.stdin, termios.TCSANOW, settings)
        print('Ready for QA action JSON on stdin (input hidden).', flush=True)
        raw = sys.stdin.readline(262145)
    else:
        raw = sys.stdin.read(262145)
    if len(raw) > 262144:
        raise ValueError('QA action batch is too large.')
    data = json.loads(raw)
    actions = data if isinstance(data, list) else [data]
    if not 1 <= len(actions) <= 100:
        raise ValueError('Use1–100 sequential QA actions.')
    for value in actions:
        if not isinstance(value, dict) or value.get('action') not in allowed_actions:
            raise ValueError('Unsupported QA action.')
        value = dict(value)
        pause = value.pop('pause', .35)
        if isinstance(pause, bool) or not isinstance(pause, (int, float)) or not 0 <= pause <= 20:
            raise ValueError('Use a bounded pause of0–20seconds.')
        value['id'] = uuid.uuid4().hex
        encoded = json.dumps(value).encode()
        if len(encoded) > 65536:
            raise ValueError('QA request is too large.')
        result = subprocess.run(DOCKER + ['exec', '-i', args.container, 'python3', '-c', REMOTE_WRITE, str(guest_output)],
                                input=encoded, capture_output=True, timeout=15, check=False)
        if result.returncode:
            raise RuntimeError('The private QA request could not be written; inspect controller state.')
        deadline = time.monotonic() + args.timeout
        expected_id, action = value['id'], value['action']
        value.clear(); encoded = b''
        while time.monotonic() < deadline:
            try:
                with (output / 'ack.json').open() as source:
                    ack = json.loads(source.read(4097))
            except (OSError, ValueError):
                ack = {}
            if ack.get('id') == expected_id:
                public = {'id': expected_id, 'action': action, 'success': ack.get('success') is True}
                print(json.dumps(public), flush=True)
                if not public['success']:
                    raise RuntimeError('The QA action was rejected without logging its private payload.')
                time.sleep(pause)
                break
            time.sleep(.1)
        else:
            raise TimeoutError('The QA controller did not acknowledge this request.')


if __name__ == '__main__':
    try: main()
    except Exception as error:
        print(type(error).__name__ + ': QA operation did not complete; private payload withheld.', file=sys.stderr)
        raise SystemExit(1)
