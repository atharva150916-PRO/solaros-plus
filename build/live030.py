from pathlib import Path
from release030 import load,VERSION,REVISION
qa=load('023-fix1-qa/run-live')
qa.PACKAGE_VERSION=REVISION
qa.MODULE_VERSION=VERSION
qa.TERMINAL_COMMAND="clear; uname -m; dpkg-query -W solaros-desktop; free -m; cat /proc/swaps; systemctl --user is-active pipewire pipewire-pulse wireplumber"
original=qa.command
def command(args,code,variables):
    cmd=original(args,code,variables)
    fixture=Path('/image-build/qa-volumes030.raw')
    if fixture.is_file() and not fixture.is_symlink():
        cmd+=['-drive',f'file={fixture},if=none,id=volumes,format=raw,readonly=on','-device','virtio-blk-pci,drive=volumes,serial=StorageFixture']
    return cmd
qa.command=command
if __name__=='__main__':
    raise SystemExit(qa.main())
