"""Pair the verified numbered parts into two standard ZIPs under 512 MiB."""
from pathlib import Path
import argparse, hashlib, shutil, tempfile, zipfile
from release030 import DIST, VERSION, load

def bundle(arch,dist=DIST):
    splitter=load('split-023-proplus-release')
    splitter.VERSION=VERSION
    source=dist/VERSION/(arch+'-parts')
    iso=splitter.iso_name(arch)
    stem=Path(iso).stem
    digest=splitter.expected_checksum(source/iso)
    manifest_name=stem+'.manifest.txt'
    with zipfile.ZipFile(source/(stem+'-joiner.zip')) as z:
        extra={k:z.read(k) for k in ('Join-SolarOS.cmd','Join-SolarOS.ps1','join.sh',manifest_name)}
    manifest=extra[manifest_name].decode('ascii').splitlines()
    if manifest!=(source/manifest_name).read_text('ascii').splitlines() or manifest[0]!='SOLAROS-ISO-PARTS 1':
        raise ValueError('Bad manifest')
    kind,name,size,sha=manifest[1].split()
    if (kind,name,sha)!=('ISO',iso,digest):
        raise ValueError('Wrong ISO')
    parts=[]
    for i,line in enumerate(manifest[2:],1):
        kind,path,length,checksum=line.split()
        if kind!='PART' or path!=f'{iso}.part{i:03d}' or (source/path).is_symlink():
            raise ValueError('Unexpected part')
        parts.append((path,int(length),checksum))
    if not 2<=len(parts)<=10:
        raise ValueError('Expected 2 to 10 parts')
    extra['README.txt']=f"""SolarOS+ {VERSION}   /   {arch.upper()}

1. Download both ZIPs for the same architecture. Allow 3 GB free space.
2. Extract BOTH ZIPs into the same folder. If your archive utility makes
   separate folders, move the contents of the second into the first.
   All {len(parts)} numbered parts and join.sh must be together.
3. Windows users should double-click Join-SolarOS.cmd after extraction.
   On Linux or macOS open Terminal in that folder and run sh join.sh
4. Wait while the joiner checks each file and the final ISO using SHA-256.

   {iso}
   {digest}

Do not rename the parts or mix releases. Save your files before installing.
Try the live session first. Writing an image to a USB drive erases it.
""".replace('\n','\r\n').encode('ascii')
    half=(len(parts)+1)//2
    total=0
    data=hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=dist) as td:
        for num,group in enumerate((parts[:half],parts[half:]),1):
            target=Path(td)/f'{stem}-{num}-of-2.zip'
            def info(key):
                i=zipfile.ZipInfo(key)
                i.external_attr=(0o100755 if key.endswith(('.sh','.cmd')) else 0o100644)<<16
                return i
            with zipfile.ZipFile(target,'x') as z:
                if num==1:
                    for key,payload in extra.items():
                        z.writestr(info(key),payload)
                for name,_,_ in group:
                    with (source/name).open('rb') as f,z.open(info(name),'w') as out:
                        shutil.copyfileobj(f,out,1024*1024)
            if target.stat().st_size>=536870912:
                raise ValueError('ZIP exceeds size limit')
            with zipfile.ZipFile(target) as z:
                if num==1 and any(z.read(key)!=payload for key,payload in extra.items()):
                    raise ValueError('Joiner content changed')
                for name,length,checksum in group:
                    h=hashlib.sha256()
                    with z.open(name) as f:
                        for chunk in iter(lambda:f.read(1024*1024),b''):
                            total+=len(chunk)
                            data.update(chunk)
                            h.update(chunk)
                    if z.getinfo(name).file_size!=length or h.hexdigest()!=checksum:
                        raise ValueError('Incorrect part '+name)
            target.with_name(target.name+'.sha256').write_text(splitter.digest(target)+'  '+target.name+'\n')
            print(target.name,target.stat().st_size,flush=True)
        if total!=int(size) or data.hexdigest()!=sha:
            raise ValueError('Full ISO mismatch')
        if any((dist/p.name).exists() for p in Path(td).iterdir()):
            raise FileExistsError('Bundle already present')
        for p in Path(td).iterdir():
            p.rename(dist/p.name)
        print(iso,total,sha)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('arch',choices=['amd64','arm64'])
    bundle(parser.parse_args().arch)
