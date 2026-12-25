#!/usr/bin/python3
"""Build the fixed Pro+ image and immediately persist its verified parts."""
import subprocess
import sys
from pathlib import Path

if not Path('/.dockerenv').is_file():
    raise RuntimeError('Run only in the disposable image builder')
if not Path('/image-build/base-0.2.3-amd64.iso').exists():
    subprocess.run([sys.executable, '/work/build/fetch-public-baseline.py'], check=True)
subprocess.run([sys.executable, '/work/build/rebuild-023-fix1-image.py', '--arch', 'amd64', '--keep-root'], check=True)
subprocess.run([sys.executable, '/work/build/split-023-proplus-release.py', '--arch', 'amd64',
                '--iso', '/image-build/SolarOS-Plus-0.2.3-Pro+-amd64.iso',
                '--output', '/work/dist/0.2.3-pro-plus/amd64-parts'], check=True)
print('Verified Pro+ release parts are saved on persistent storage.', flush=True)
