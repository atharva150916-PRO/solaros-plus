# SolarOS+ 0.3.0

Lightweight, sub-1 GB **Debian 13 ("Trixie")** Linux desktop engineered for legacy 64-bit PCs, low-RAM systems, and virtual machines across **AMD64** and **ARM64**.

## What's New in 0.3.0

✅ **Storage & disk health:** Multi-OS partition viewer (NTFS, ext4/btrfs, EFI/boot, and external drives), NVMe/HDD SMART temperature and wear telemetry, and safe read-only disk/partition scanning (with optional ClamAV scan on mounted files).
✅ **Two-way Local Wi-Fi Drop:** Built-in LAN QR file sharing between phones and PCs (`64 MiB` single-file limit, auto-expiring 5-minute token, and explicit `Save as...` / `Discard` confirmation).
✅ **System Logs:** Categorized graphical log inspector (`Kernel & Hardware`, `Desktop & Apps`, `Security & Auth`, and `Package History`) with severity filters and 1-click diagnostic export.
✅ **Solar Cleaner:** Preview-first cleanup for thumbnail caches, old temporary files, `apt` download caches, and orphaned packages.
✅ **Settings -> Comfort:** Night Light screen-warmth control, Legacy PC Turbo Mode (disables compositor shadows/fades and tunes ZRAM `vm.swappiness`), and a graphical Openbox keyboard shortcut editor.
✅ **On-demand `.exe` App Support (Wine):** Optional quick setup inside **Software Center** so the base image stays under 1 GB (full x86/x64 support on `AMD64`; ARM64 Windows apps only on `ARM64` without x86 emulation).
✅ **Core desktop:** Custom Python/Qt shell on Openbox, **Space-Dark** and **Daylight Orbit** themes, custom login greeter with offline recovery options, USB Manager with ClamAV, ~612 MiB idle RAM, and `zstd` ZRAM enabled out of the box.

## Upgrading from SolarOS+ 0.2.3 Pro+ (Desktop Patch)

On Debian 13, the previous graphical updater can stop when applying local patch files. Use the bundled `Install-SolarOS.sh` script once for the `0.2.3 Pro+` -> `0.3.0` transition (`Architecture: all`, compatible with both `AMD64` and `ARM64`):

1. Download the `0.3.0` desktop update archive and keep its `.sha256` file in the same folder.
2. Close **SolarOS Updater** if it is open.
3. Extract the archive (right-click -> **Extract Here**, or run `python3 -m zipfile -e *.zip .` in Terminal).
4. Open Terminal (`Ctrl + Alt + T`) inside the extracted folder and run:

```bash
sh Install-SolarOS.sh
```

5. Review and approve the upgrade plan when prompted, wait for `update-initramfs` to finish, and restart (`sudo reboot`). Future patches can be installed directly through **Settings -> Updates -> SolarOS Updater**.

## Verifying Downloads

Verify checksums before installing:

```bash
sha256sum -c *.sha256
```

## Notes & Known Items

- Root and active partitions are skipped for `fsck` checks while mounted; run filesystem checks when unmounted (for example, from a live USB).
- In `Local Wi-Fi Drop`, verify the filename extension in `Save as...` when receiving smartphone formats such as `.heic`.
- License: Open Source (MIT). Base repositories track Debian 13 (`trixie`).

