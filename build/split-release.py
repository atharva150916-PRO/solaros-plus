#!/usr/bin/python3
"""Split the finished ISO into verified 100 MiB parts and a small joiner ZIP."""
import hashlib
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parents[1]
ISO=ROOT/'dist/SolarOS-Plus-0.2.0-preview-amd64.iso'
PART_SIZE=100*1024*1024


def digest(path):
    result=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):result.update(block)
    return result.hexdigest()


def main():
    expected=ISO.with_name(ISO.name+'.sha256').read_text().split()[0]
    if digest(ISO)!=expected:raise RuntimeError('ISO checksum failed')
    out=ROOT/'dist/amd64-parts'
    out.mkdir(mode=0o755,exist_ok=False)
    full=hashlib.sha256();parts=[]
    with ISO.open('rb') as source:
        index=1
        while True:
            data=source.read(PART_SIZE)
            if not data:break
            target=out/(ISO.name+'.part%03d'%index)
            with target.open('xb') as stream:stream.write(data)
            target.chmod(0o644)
            part_hash=digest(target)
            if part_hash!=hashlib.sha256(data).hexdigest():raise RuntimeError('Part write mismatch')
            full.update(data);parts.append((target.name,len(data),part_hash));index+=1
    if full.hexdigest()!=expected:raise RuntimeError('Reconstructed ISO checksum mismatch')
    manifest_name=ISO.stem+'.manifest.txt'
    manifest='SOLAROS-ISO-PARTS 1\nISO %s %d %s\n'%(ISO.name,ISO.stat().st_size,expected)
    manifest+=''.join('PART %s %d %s\n'%p for p in parts)
    (out/manifest_name).write_text(manifest,encoding='ascii')
    (out/(ISO.name+'.sha256')).write_text(expected+'  '+ISO.name+'\n')
    joiners=ROOT/'scripts/joiner'
    required=('Join-SolarOS.cmd','Join-SolarOS.ps1','join.sh','README.txt')
    bundle=out/(ISO.stem+'-joiner.zip')
    with zipfile.ZipFile(bundle,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for name in required:
            path=joiners/name
            if not path.is_file():raise RuntimeError('Missing joiner file '+name)
            info=zipfile.ZipInfo(name)
            info.create_system=3
            info.external_attr=((0o100755 if name.endswith(('.cmd','.sh')) else 0o100644)<<16)
            info.compress_type=zipfile.ZIP_DEFLATED
            data=path.read_bytes()
            if name.endswith(('.cmd','.ps1','.txt')):data=data.replace(b'\r\n',b'\n').replace(b'\n',b'\r\n')
            archive.writestr(info,data)
        archive.writestr(manifest_name,manifest.replace('\n','\r\n'))
    bundle.chmod(0o644)
    (out/(bundle.name+'.sha256')).write_text(digest(bundle)+'  '+bundle.name+'\n')
    print('Verified',len(parts),'parts,',ISO.stat().st_size,'bytes; reconstructed SHA256',expected)
    print('Joiner',bundle)


if __name__=='__main__':main()
