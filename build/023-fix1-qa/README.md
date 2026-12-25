# Disposable installed-login check

`make-installed-disk.py` is **plan only** unless `--prepare` is supplied. It
never runs QEMU or mounts an image. Preparation requires container root, a
source SolarOS root under `/image-build`, and a separate otherwise-empty
output directory with this root-owned0600 marker:

```sh
mkdir -m0700 /image-build/installed-login-qa
umask 077
printf 'SOLAROS_DISPOSABLE_INSTALLED_QA_V1\n' > /image-build/installed-login-qa/.disposable-installed-qa
python3 /work/build/023-fix1-qa/make-installed-disk.py \
  --root /image-build/rebuild-023-fix1-amd64/root \
  --output /image-build/installed-login-qa --prepare
```

Seed test accounts/passwords/profile pictures in the **disposable source
root** first; this helper creates none. Use a private0700 home when testing
the public login-avatar fallback. Protect any password fixture file, never
print credentials or put them in QEMU argv. Original source files are not
changed. LightDM autologin is disabled only inside the private ext4 image;
the disk boots with an ordinary `/dev/vda` root and no `boot=live` argument.

The JSON result includes the QEMU argument array; execute it separately after
checking RAM headroom. It uses2GiB RAM,2virtualCPUs, no network, no host folder,
private disk/serial/QMP paths, and direct kernel/initrd boot. Consequently it
tests normal-root login/PAM and desktop behavior, **not** Calamares disk
partitioning, GRUB/UEFI or physical hardware. Keep a separate live-ISO UEFI
boot result for the release ISO.

Allow enough temporary space for both the extracted root and the sparse4GiB
image (only used ext4 blocks consume tmpfs RAM). After verifying the image,
the caller may remove its own extracted source cache to release RAM before
launching QEMU. Kernel/initrd are already copied into the QA directory. Keep
the preparation JSON and reviewed screenshots; never record a login/recovery
pass from emulator startup alone.

## Installed-root controller

`run-installed.py` prints a plan by default. `--start` verifies the disk,
kernel and initrd SHA256 values plus the installed `solaros-desktop` package
version `0.2.3+pro1` from the disk's dpkg database before starting QEMU:

```sh
python3 /work/build/023-fix1-qa/run-installed.py \
  --preparation /image-build/installed-login-qa/installed-disk-preparation.json \
  --output /work/build/023-fix1-qa/installed-20261207 \
  --iso-sha256 THE_ASSOCIATED_RELEASE_ISO_SHA256 --start
```

Run the host `qa-control.py` with one JSON action/list through stdin. The
default container is `solaros-023-fix1-builder`; `--container` and `--output`
can select the matching owned test instance/evidence directory. Actions are
`keys` (`keys:"alt-f4"`), `text` (`text:"fixture input"`), `click` (absolute
`x,y`0–32767), `capture` (`name:"login.png"`), `privacy` (`enabled:true/false`),
`finish`, and `stop`. Optional per-action `pause` is0–20seconds. Keyboard text
goes only through stdin and0600 requests, never argv/logs; acknowledgements
contain only id/action/success. Use one writer at a time.

**Enable privacy before a recovery key is displayed.** Privacy suppresses
automatic and manual screenshots until explicitly disabled. Do not include
passwords, keys or security answers in review notes or screenshot filenames.

`finish` requires four explicit reviewed boolean fields:
`installed_login_verified`, `profile_picture_verified`,
`forgot_password_visible`, and `trash_verified`. Optional
`recovery_verified`, `add_account_verified`, and `package_version_verified`
default to false and require explicit booleans when supplied. For example,
send all four required values as true **only after actual screenshot review**.
The controller writes `result.json` and exits0 only when all four required
checks were explicitly reviewed true; a stopped, timed-out or partial test
does not become a pass.
