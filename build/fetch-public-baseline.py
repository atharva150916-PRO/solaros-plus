#!/usr/bin/python3
"""Recover the pinned public baseline into the disposable image tmpfs."""
import hashlib
import json
from pathlib import Path
import urllib.request

target = Path('/image-build/base-0.2.3-amd64.iso')
temporary = target.with_name(target.name + '.building')
if target.exists() or temporary.exists():
    raise RuntimeError('Refusing to replace a baseline input')
parts = json.loads(Path('/work/build/BASELINE-PUBLIC-PARTS.json').read_text())
assert len(parts) == 10 and sum(item['size'] for item in parts) == 946470912
whole = hashlib.sha256()
with temporary.open('xb') as output:
    for item in parts:
        url = 'https://solaros-desktop-guide.cosmic-explorer.chatgpt.site' + item['path']
        request = urllib.request.Request(url, headers={'User-Agent': 'SolarOS-Release-Recovery/0.2.3'})
        digest = hashlib.sha256()
        size = 0
        with urllib.request.urlopen(request, timeout=90) as response:
            if response.status != 200:
                raise RuntimeError('Public baseline part unavailable')
            while block := response.read(1048576):
                output.write(block)
                digest.update(block)
                whole.update(block)
                size += len(block)
        if size != item['size'] or digest.hexdigest() != item['sha256']:
            raise RuntimeError('Public baseline part verification failed')
        print('Verified baseline ' + item['path'].rsplit('.', 1)[-1], flush=True)
if whole.hexdigest() != '1d4ae08a64c0f6666f9fee92462bfd80b4f8ffda3b2e65b76e30d739e79e0c29':
    raise RuntimeError('Pinned baseline ISO verification failed')
temporary.rename(target)
print('Recovered pinned clean baseline', flush=True)
