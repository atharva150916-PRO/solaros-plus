"""Create a regular-file-only test disk for the VM, from a staged AMD64 tree."""
import os, struct, subprocess, tempfile, sys
from pathlib import Path
destination=Path('/image-build/qa-volumes030.raw')
root=Path(sys.argv[1])
libs=root/'usr/lib/x86_64-linux-gnu'
mib=1<<20
parts=[(0xef,40,'mkfs.fat','-F','32','-n','EFI'),
       (7,64,'mkntfs','-Q','-F','-L','WindowsData'),
       (0x83,64,'mke2fs','-t','ext4','-F','-L','LinuxData')]
if not destination.parent.is_mount():
    raise RuntimeError("Use an isolated builder")
with tempfile.TemporaryDirectory(dir=destination.parent) as td:
    with (Path(td)/'disk.raw').open('xb') as disk:
        mbr,start=bytearray(512),1
        for index,(code,size,tool,*args) in enumerate(parts):
            im=Path(td)/str(index)
            with im.open('xb') as f:
                f.truncate(size*mib)
            subprocess.run([libs/'ld-linux-x86-64.so.2','--library-path',libs,root/'usr/sbin'/tool,*args,im],check=True,env=dict(os.environ,MKE2FS_CONFIG=str(root/'etc/mke2fs.conf')))
            struct.pack_into('<B3sB3sII',mbr,446+index*16,0,b'\xfe\xff\xff',code,b'\xfe\xff\xff',start*2048,size*2048)
            disk.seek(start*mib)
            with im.open('rb') as f:
                while data:=f.read(65536):
                    if data.strip(b'\0'):
                        disk.write(data)
                    else:
                        disk.seek(len(data),os.SEEK_CUR)
            start+=size
        disk.truncate((start+1)*mib)
        mbr[-2:]=b'\x55\xaa'
        disk.seek(0)
        disk.write(mbr)
    os.link(disk.name,destination)
