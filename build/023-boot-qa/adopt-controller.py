#!/usr/bin/python3
"""Adopt the same running, verified QA VM after its first controller exits."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('qa_support_adopt', HERE / 'qa_support.py')
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)
ISO_SHA256 = '1d4ae08a64c0f6666f9fee92462bfd80b4f8ffda3b2e65b76e30d739e79e0c29'
STOP = False


def write(path, data):
    temporary = path.with_name(path.name + '.new')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


class ExistingProcess:
    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        try:
            os.kill(self.pid, 0)
            return None
        except ProcessLookupError:
            return 1


def type_text(qmp, text):
    if not isinstance(text, str) or not 1 <= len(text) <= 512 or any(not 32 <= ord(c) <= 126 for c in text):
        raise ValueError('Text must contain 1–512 printable ASCII characters.')
    plain = {' ': 'spc', '.': 'dot', ',': 'comma', '-': 'minus', '=': 'equal', '/': 'slash',
             ';': 'semicolon', "'": 'apostrophe', '\\': 'backslash', '[': 'bracket_left',
             ']': 'bracket_right', '`': 'grave_accent'}
    shifted = dict(zip('!@#$%^&*()', '1234567890'))
    shifted.update({'_': 'minus', '+': 'equal', '?': 'slash', ':': 'semicolon', '"': 'apostrophe',
                    '|': 'backslash', '{': 'bracket_left', '}': 'bracket_right', '~': 'grave_accent',
                    '<': 'comma', '>': 'dot'})
    for character in text:
        shift = character.isupper() or character in shifted
        code = (character.lower() if character.isalnum() else
                shifted[character] if character in shifted else plain.get(character))
        if code is None:
            raise ValueError('Unsupported keyboard character.')
        def key(name, down):
            return {'type': 'key', 'data': {'down': down, 'key': {'type': 'qcode', 'data': name}}}
        def send(name, down, pause=.015):
            # USB keyboards can coalesce a whole press/release batch into its
            # final state. Give the guest a separate report for each edge,
            # especially modifier transitions, so Shift cannot remain stuck.
            qmp.command('input-send-event', {'events': [key(name, down)]})
            time.sleep(pause)
        if shift:
            send('shift', True, .02)
        try:
            send(code, True)
            send(code, False)
        finally:
            if shift:
                send('shift', False, .02)


def stop(_signal, _frame):
    global STOP
    STOP = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args()
    output, runtime = args.output.resolve(), args.runtime.resolve()
    launch_path = output / 'launch.json'
    launch = json.loads(launch_path.read_text())
    if launch.get('architecture') != 'amd64' or launch.get('iso_sha256') != ISO_SHA256:
        raise ValueError('Only the exact published AMD64 0.2.3 launch may be adopted.')
    iso = Path(launch['iso'])
    if not iso.is_file() or support.sha256(iso) != ISO_SHA256:
        raise ValueError('The original verified ISO is unavailable or changed.')
    pid = int((runtime / 'qa.pid').read_text().strip())
    argv = Path('/proc/%d/cmdline' % pid).read_bytes().rstrip(b'\0').decode().split('\0')
    if Path(argv[0]).name != 'qemu-system-x86_64' or not any(
            token.startswith('file=') and token.split('=', 1)[1] == str(iso)
            for argument in argv for token in argument.split(',')):
        raise ValueError('The existing process is not QEMU running the exact recorded ISO.')
    if not any(argument.startswith('unix:' + str(runtime / 'qa.qmp') + ',') for argument in argv):
        raise ValueError('QEMU socket does not match the requested runtime.')
    if (output / 'result.json').exists():
        raise ValueError('A previous result exists; preserve it rather than overwrite it.')
    if not 1 <= args.timeout <= 1800:
        raise ValueError('Use a bounded timeout of 1–1800 seconds.')
    process = ExistingProcess(pid)
    qmp = support.QMP(support.connect(runtime / 'qa.qmp', process), output)
    started = time.monotonic()
    prior_images = [path for path in sorted(output.glob('boot-*.png')) if path.is_file()]
    if (output / 'terminal-version-services.png').is_file():
        prior_images.append(output / 'terminal-version-services.png')
    write(output / 'controller-handoff.json', {'kind': 'same_vm_controller_adoption', 'qemu_pid': pid,
          'iso_sha256': ISO_SHA256, 'original_launch_sha256': support.sha256(launch_path),
          'preserved_before_adoption': [{'name': path.name, 'sha256': support.sha256(path)} for path in prior_images],
          'reason': 'Interactive capture control added without restarting or changing the verified VM.'})
    result = {'architecture': 'amd64', 'target_component_version': '0.2.3', 'iso_sha256': ISO_SHA256,
              'uefi_live_desktop_verified': False, 'component_version_verified': False,
              'serial_facts_collected': (output / 'guest-facts.txt').exists(),
              'scope': 'Actual ISO UEFI live boot on virtual hardware only; installation and physical machines are not tested.',
              'controller_handoff': 'controller-handoff.json', 'original_launch': 'launch.json',
              'same_vm_not_restarted': True, 'prior_screenshots': [path.name for path in prior_images], 'screenshots': []}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    last = -20
    print('Adopted existing verified QEMU PID %d; no VM restart.' % pid, flush=True)
    try:
        while not STOP and time.monotonic() - started < args.timeout:
            if process.poll() is not None:
                raise RuntimeError('The existing QEMU process exited.')
            elapsed = time.monotonic() - started
            if elapsed - last >= 20:
                name = 'adopt-%03d.png' % elapsed
                qmp.screenshot(name)
                result['screenshots'].append(name)
                last = elapsed
            control = output / 'control.json'
            if control.is_file():
                instruction = json.loads(control.read_text())
                control.unlink()
                action = instruction.get('action')
                ack = {'id': instruction.get('id'), 'action': action, 'success': False}
                finished = False
                try:
                    if action == 'keys':
                        keys = instruction.get('keys', '')
                        if not isinstance(keys, str) or not re.fullmatch(r'[a-z0-9_-]{1,80}', keys):
                            raise ValueError('Invalid key sequence.')
                        qmp.command('human-monitor-command', {'command-line': 'sendkey ' + keys + ' 80'})
                    elif action == 'text':
                        type_text(qmp, instruction.get('text'))
                    elif action == 'click':
                        x, y = instruction.get('x'), instruction.get('y')
                        if type(x) is not int or type(y) is not int or not 0 <= x <= 32767 or not 0 <= y <= 32767:
                            raise ValueError('Click coordinates must be absolute 0–32767 integers.')
                        qmp.command('input-send-event', {'events': [
                            {'type': 'abs', 'data': {'axis': 'x', 'value': x}},
                            {'type': 'abs', 'data': {'axis': 'y', 'value': y}}]})
                        # Separate USB tablet reports so a complete click is
                        # not coalesced into the final released state.
                        time.sleep(.12)
                        qmp.command('input-send-event', {'events': [
                            {'type': 'btn', 'data': {'down': True, 'button': 'left'}}]})
                        time.sleep(.15)
                        qmp.command('input-send-event', {'events': [
                            {'type': 'btn', 'data': {'down': False, 'button': 'left'}}]})
                    elif action == 'capture':
                        name = instruction.get('name', 'capture-adopt-%03d.png' % elapsed)
                        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.png', name):
                            raise ValueError('Use a safe PNG basename.')
                        if (output / name).exists():
                            raise ValueError('Capture already exists.')
                        qmp.screenshot(name)
                        result['screenshots'].append(name)
                        ack['screenshot'] = name
                    elif action == 'terminal-check':
                        terminal_spec = importlib.util.spec_from_file_location('qa_terminal_adopt', HERE / 'smoke.py')
                        terminal = importlib.util.module_from_spec(terminal_spec)
                        terminal_spec.loader.exec_module(terminal)
                        result['terminal_check'] = terminal.terminal_check(qmp, output)
                    elif action in ('finish', 'stop'):
                        qmp.screenshot('desktop.png' if action == 'finish' else 'stopped.png')
                        result['uefi_live_desktop_verified'] = action == 'finish' and instruction.get('desktop_verified') is True
                        result['component_version_verified'] = action == 'finish' and instruction.get('version_verified') is True
                        result['visual_review_note'] = str(instruction.get('note', ''))[:4000]
                        result['completion'] = 'reviewed' if action == 'finish' else 'stopped_by_controller'
                        finished = True
                    else:
                        raise ValueError('Unsupported control action.')
                    ack['success'] = True
                except (ValueError, RuntimeError) as error:
                    ack['error'] = str(error)[:500]
                write(output / 'ack.json', ack)
                if finished:
                    break
            time.sleep(.1)
        else:
            result['completion'] = 'signal' if STOP else 'timeout_requires_review'
        result['qemu_status'] = qmp.command('query-status')
        qmp.screenshot('final.png')
    except Exception as error:
        result['completion'] = 'error'
        result['error'] = str(error)
        raise
    finally:
        result['adopted_elapsed_seconds'] = round(time.monotonic() - started, 3)
        write(output / 'result.json', result)
        try:
            qmp.command('quit')
        except Exception:
            pass
        qmp.connection.close()
    print(json.dumps(result), flush=True)
    return 0 if result['uefi_live_desktop_verified'] and result['component_version_verified'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
