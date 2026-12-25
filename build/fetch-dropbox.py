#!/usr/bin/python3
"""Consume single-use Dropbox URLs on hidden stdin, validating each content hash."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import termios
import urllib.request

parser=argparse.ArgumentParser()
parser.add_argument('--output',required=True)
parser.add_argument('--sha256')
parser.add_argument('--size',type=int)
parser.add_argument('--parts-prefix')
args=parser.parse_args()
if sys.stdin.isatty():
    mode=termios.tcgetattr(sys.stdin)
    mode[3]&=~(termios.ECHO|termios.ICANON)
    termios.tcsetattr(sys.stdin,termios.TCSANOW,mode)
print('Ready for temporary download input (hidden).',flush=True)
entries=json.loads(sys.stdin.readline())['entries']
output=Path(args.output);output.parent.mkdir(parents=True,exist_ok=True)
if output.exists():raise RuntimeError('Refusing to replace an existing download')
partial=output.with_name(output.name+'.download')
whole=hashlib.sha256();total=0
with partial.open('xb') as target:
    for index,item in enumerate(entries,1):
        if args.parts_prefix and item['name']!=args.parts_prefix+str(index).zfill(3):
            raise RuntimeError('Parts not in exact expected order')
        chunk_hashes=[];pending=b'';count=0
        with urllib.request.urlopen(item['download_url'],timeout=90) as source:
            while data:=source.read(1024*1024):
                count+=len(data);total+=len(data)
                if count>item['size']:raise RuntimeError('Unexpected part size')
                target.write(data);whole.update(data);pending+=data
                if len(pending)==4194304:
                    chunk_hashes.append(hashlib.sha256(pending).digest());pending=b''
        if pending:chunk_hashes.append(hashlib.sha256(pending).digest())
        if count!=item['size']:raise RuntimeError('Incomplete file')
        if hashlib.sha256(b''.join(chunk_hashes)).hexdigest()!=item['content_hash']:
            raise RuntimeError('Dropbox content hash mismatch')
        print('Verified file %d/%d: %s'%(index,len(entries),item['name']),flush=True)
digest=whole.hexdigest()
if args.size is not None and total!=args.size:raise RuntimeError('Total size mismatch')
if args.sha256 and digest!=args.sha256:raise RuntimeError('Whole-file SHA256 mismatch')
os.link(partial,output);partial.unlink();output.chmod(0o644)
print(json.dumps({'output':str(output),'bytes':total,'sha256':digest}),flush=True)
