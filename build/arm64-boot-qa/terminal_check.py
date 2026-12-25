"""Bounded GUI inspection for an existing QA QMP connection.

This module never connects to or launches QEMU. Call run(qmp, output) only
once the desktop has been visually verified. It opens/maximizes xterm and
captures read-only live user audio/compositor status for separate review.
"""
from pathlib import Path
import time

COMMAND = 'id; systemctl --user is-active pipewire pipewire-pulse wireplumber; wpctl status; pgrep -a picom'
QCODE = {' ': 'spc', '-': 'minus', ';': 'semicolon', '.': 'dot', '/': 'slash'}


def _type(qmp, text):
    for character in text:
        code = QCODE.get(character, character)
        if not (character.islower() or character.isdigit() or character in QCODE):
            raise ValueError('Unsupported QA keyboard character: ' + repr(character))
        qmp.command('input-send-event', {'events': [
            {'type': 'key', 'data': {'down': True, 'key': {'type': 'qcode', 'data': code}}},
            {'type': 'key', 'data': {'down': False, 'key': {'type': 'qcode', 'data': code}}},
        ]})
        time.sleep(.018)


def run(qmp, output, *, open_key='meta_l-r'):
    """Open xterm, type read-only status commands, save evidence; ~9 seconds.

    Shipped RC binds xterm to Super+r. If the running RC instead binds
    Super+Return, pass open_key='meta_l-ret'. No screenshot pass is inferred.
    """
    started = time.monotonic()
    output = Path(output)
    qmp.command('human-monitor-command', {'command-line': 'sendkey ' + open_key + ' 80'})
    time.sleep(3)
    qmp.command('human-monitor-command', {'command-line': 'sendkey meta_l-up 80'})
    time.sleep(.4)
    _type(qmp, COMMAND)
    qmp.command('human-monitor-command', {'command-line': 'sendkey ret 80'})
    time.sleep(3)
    path = output / 'terminal-audio-picom.png'
    qmp.command('screendump', {'filename': str(path), 'format': 'png'})
    return {'screenshot': str(path), 'command': COMMAND,
            'open_key': open_key, 'elapsed_seconds': round(time.monotonic() - started, 2),
            'status': 'captured_requires_visual_review'}
