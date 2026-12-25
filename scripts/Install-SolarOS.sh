#!/bin/sh
# One-time bootstrap for Debian 13 desktops whose previous local updater cannot
# complete the final APT transaction on a local .deb.
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd -P "$(dirname "$0")"
deb=solaros-desktop_0.3.0-3_all.deb
stop() { printf '%s\n' "$*" >&2; exit 1; }
[ "$(id -u)" != 0 ] || stop "Run sh Install-SolarOS.sh as your regular desktop user."
[ -f "$deb" ] && [ ! -L "$deb" ] || stop "Extract the whole ZIP into one folder first."
[ -f "$deb.sha256" ] && [ ! -L "$deb.sha256" ] || stop "Missing checksum in the extracted folder."
[ "$(wc -l < "$deb.sha256")" -eq 1 ] && grep -Eq '^[a-f0-9]{64}  solaros-desktop_0\.3\.0-3_all\.deb$' "$deb.sha256" || stop "Invalid checksum file."
sha256sum -c "$deb.sha256" || stop "Checksum failed. Do not install this copy."
[ "$(dpkg-deb -f "$deb" Package)" = solaros-desktop ] && [ "$(dpkg-deb -f "$deb" Version)" = 0.3.0-3 ] || stop "Unexpected package."
case " $(cat /proc/cmdline) " in *" boot=live "*) stop "Use this update on an installed system." ;; esac
if [ -d /run/live/medium ] || [ -d /lib/live/mount/medium ]; then stop "Use this update on an installed system."; fi
audit=$(dpkg --audit) || stop "Cannot read the package state."
[ -z "$audit" ] || { printf '%s\n' "$audit"; stop "There are unfinished package operations. Review /var/log/apt/term.log before continuing."; }
[ "$(dpkg-query -W -f='${db:Status-Status}' solaros-desktop)" = installed ] || stop "This upgrade needs the installed SolarOS+ desktop."
version=$(dpkg-query -W -f='${Version}' solaros-desktop)
dpkg --compare-versions "$version" ge 0.2.3 || stop "This updater targets SolarOS+ 0.2.3 Pro+ and 0.3.0."
if dpkg --compare-versions "$version" ge 0.3.0-3; then echo "This update or a later version is already installed."; exit 0; fi
printf '%s\n' "Ready to upgrade SolarOS+ from $version to 0.3.0-3. Back up your files and close other updaters." "Press Enter to continue or Ctrl+C to cancel."
read -r reply
sudo apt-get -o APT::Update::Error-Mode=any update
sha256sum -c "$deb.sha256"
sudo apt-get --no-remove --no-install-recommends install "./$deb"
[ "$(dpkg-query -W -f='${db:Status-Status} ${Version}' solaros-desktop)" = 'installed 0.3.0-3' ] || stop "Installation did not complete. Check /var/log/apt/term.log."
echo "SolarOS+ 0.3.0-3 is installed. Save your work and restart to load the new desktop."
