#!/usr/bin/env python3
"""Package the recovered desktop plus SolarOS+ changes; no host install."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
VERSION='0.2.3'
DEPENDENCIES=('python3 (>= 3.11), python3-pyqt5, python3-pyqt5.qtsvg, apt, dpkg, '
              'python3-apt, python3-yaml, python3-gi, gir1.2-gtk-3.0, gir1.2-lightdm-1, '
              'lightdm, lightdm-gtk-greeter, lxpolkit, '
              'systemd, systemd-timesyncd | time-daemon, pkexec, polkitd, dbus, dbus-user-session, libpam-systemd, '
              'openbox, picom, xterm, x11-utils, plymouth, plymouth-themes, plymouth-label, '
              'fonts-dejavu-core, fonts-inter, initramfs-tools, network-manager, '
              'pipewire, pipewire-pulse, pipewire-alsa, wireplumber, alsa-utils, pulseaudio-utils, '
              'zram-tools, unzip, zip, p7zip-full, tar, openssl, ca-certificates, flatpak, '
              'libgl1-mesa-dri, libegl-mesa0, libglx-mesa0, mesa-vulkan-drivers, mesa-va-drivers, spice-vdagent, os-prober, '
              'udisks2, libglib2.0-bin, dosfstools, exfatprogs, clamav, clamav-freshclam')


def build(root=ROOT):
    root=Path(root)
    output=root/('dist/solaros-desktop_'+VERSION+'_all.deb')
    companion=output.with_name(output.name+'.sha256')
    for path in (output,companion):
        if path.exists() or path.is_symlink():
            raise RuntimeError('Package artifact already exists; refusing to overwrite: '+str(path))
    with tempfile.TemporaryDirectory(prefix='.solaros-plus-package-',dir=output.parent) as temporary:
        stage=Path(temporary)/'root'
        shutil.copytree(root/'rootfs',stage,symlinks=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        for path in stage.rglob('*'):
            if path.is_symlink():continue
            executable=(path.parent==stage/'usr/bin' or path.parent==stage/'usr/lib/solaros-plus'
                        or (path.parent==stage/'usr/lib/originos' and path.is_file()))
            path.chmod(0o755 if path.is_dir() or executable else 0o644)
        stage.chmod(0o755)
        control=stage/'DEBIAN';control.mkdir();control.chmod(0o755)
        for name in ('preinst','postinst','prerm','postrm'):
            shutil.copyfile(root/'packaging'/name,control/name);(control/name).chmod(0o755)
        size=sum(p.stat().st_size for p in stage.rglob('*') if p.is_file())//1024+1
        (control/'control').write_text('Package: solaros-desktop\nVersion: '+VERSION+'\nArchitecture: all\nSection: x11\nPriority: optional\nMaintainer: SolarOS contributors\nProvides: originos-desktop (= '+VERSION+')\nReplaces: originos-desktop\nConflicts: originos-desktop\nInstalled-Size: '+str(size)+'\nDepends: '+DEPENDENCIES+'\nRecommends: open-vm-tools-desktop, firmware-linux-free, firmware-misc-nonfree, firmware-amd-graphics, firmware-intel-graphics\nDescription: SolarOS+ desktop, audio startup, utilities and verified feature updates\n Refined light/dark themes, graphical icons, archives, system monitor,\n software center, signed feature-update support and automatic user audio.\n')
        (control/'control').chmod(0o644)
        built=Path(temporary)/output.name
        subprocess.run(['dpkg-deb','--root-owner-group','--build',str(stage),str(built)],check=True)
        digest=hashlib.sha256(built.read_bytes()).hexdigest()
        checksum=Path(temporary)/(output.name+'.sha256')
        checksum.write_text(digest+'  '+output.name+'\n')
        os.link(built,output)
        try:
            os.link(checksum,companion)
        except BaseException:
            output.unlink()
            raise
    print(output,output.stat().st_size,digest)
    return output


def main():
    return build()


if __name__=='__main__':main()
