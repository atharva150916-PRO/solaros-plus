# SolarOS+ 0.2.3 desktop upgrade

This small package upgrades an **installed SolarOS or legacy OriginOS 0.1.1+
desktop** to SolarOS+ 0.2.3. It is a desktop component update, not an operating
system installer. It does not repartition disks, format drives, or install a
bootloader. Keep a backup and save your work before upgrading.

Installed SolarOS+ 0.2.0, 0.2.1 and 0.2.2 desktops can use this upgrade too.
The installer also recognizes the affected SolarOS+ 0.2.0 ISO installations
that retained Debian release metadata, using the installed desktop and session
files to distinguish them from plain Debian.

## Unzip and upgrade

1. Download the upgrade ZIP from a publisher you trust and extract it to a
   regular folder. Keep the `.deb`, `.deb.sha256`, installer and launcher together.
2. Open **Upgrade-SolarOS-plus.desktop**. If the file manager asks, allow the
   launcher to run. A terminal opens with progress and administrator authentication.
3. Let installation finish, then restart the computer when convenient.

If the launcher is blocked, open a terminal in the extracted folder and run:

```sh
python3 ./upgrade-solaros-plus --interactive
```

The installer checks the adjacent SHA256, copies the package into private
temporary storage, validates its exact Debian metadata, refreshes the system's
signed APT repositories, and installs required dependencies. Internet access and
free disk space are required. It refuses live ISO sessions, unsupported systems,
reinstalls, downgrades, and unexpected package removals. Legacy
`originos-desktop` may be replaced by `solaros-desktop`; its simulated package
plan must contain that exact rename and no other removal.

The checksum checks integrity, not publisher identity. Trust the source of the
entire ZIP before running its installer: a malicious publisher could replace
both the package and its checksum. Debian package scripts run with administrator
privileges after authorization.

## Included improvements

- Fix valid Debian Trixie dependency-plan parsing in system and feature updates.
- Add the full configured authenticated Debian package catalogue, Trash and free-storage views, and USB browse/scan/format controls.
- Add local account/profile/recovery settings and the SolarOS installer account wizard. Configure recovery or explicitly decline it after reading the warning; see `SolarOS-0.2.3-fixes-README.txt` for the one-time legacy login behavior.
- Fix upgrade admission for Debian-branded SolarOS+ 0.2.0 installations and
  repair their SolarOS release identity.
- Discover standard application launchers, including newly installed VLC.

- Light and dark appearance choices, four accent colors, three space wallpapers,
  and graphical application icons.
- Archive creation and extraction, a task manager, and an application center
  for configured APT and Flatpak sources.
- Desktop and audio startup improvements, graphics package coverage, and a
  separate SolarOS+ feature-update window with download and verification progress.

No public SolarOS+ update endpoint exists yet. The feature updater truthfully
shows **No update channel configured** until an administrator provisions an
HTTPS manifest and trusted Ed25519 public key. Local `.deb` installation with a
companion checksum remains available. Debian security updates continue through
the normal system updater.

## Experimental limits

The component package uses `Architecture: all` and supports Debian AMD64 and
ARM64 installations with matching dependencies. This does not establish that an
ARM64 ISO boots or that ARM hardware has been tested. Drivers, VM audio, graphics
acceleration, display settings and Flatpak availability depend on the machine,
session and configured repositories. No new public update hosting is included.

This is an experimental desktop upgrade. Installation does not provide snapshot
rollback; a failing package script may leave packages partially installed. The
installer reports failure instead of reporting success. Review
`/var/log/apt/term.log` and repair the Debian package state before retrying. Do not
interrupt the terminal while installation is running.

The source ZIP includes the desktop filesystem overlay, packaging files, upgrade
scripts, documentation and tests. It intentionally excludes ISOs, old release
archives, build logs, package binaries, caches, credentials and signing keys.
