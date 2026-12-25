#!/bin/bash
# Run from the host with:
# docker exec solaros-plus-builder bash /work/tests/integration_audio_container.sh
# Only the disposable builder userland is changed; /image-build/root is untouched.
set -euo pipefail
test -f /.dockerenv || { echo 'This test must run inside the disposable builder container.' >&2; exit 2; }
test "$(id -u)" = 0 || { echo 'Run as root inside the disposable container.' >&2; exit 2; }
test ! -e /dev/snd || { echo 'Refusing to test where physical audio devices are exposed.' >&2; exit 2; }
if test "${SOLAROS_AUDIO_PROOF_SUBREAPER:-}" != 1; then
    # The builder's PID 1 is sleep, so it cannot reap orphaned test daemons.
    # Adopt/reap this test's descendants without changing the container init.
    exec /usr/bin/python3 - "$0" <<'PY'
import ctypes
import os
import subprocess
import sys
if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):
    raise OSError(ctypes.get_errno(), "Could not enable isolated test subreaper")
environment = dict(os.environ, SOLAROS_AUDIO_PROOF_SUBREAPER="1")
code = subprocess.call(["/bin/bash", sys.argv[1]], env=environment)
while True:
    try:
        os.waitpid(-1, 0)
    except ChildProcessError:
        break
sys.exit(code)
PY
fi
proof_source=/work/rootfs/usr/lib/originos
proof_results=/work/build/audio-integration
proof_root=$(mktemp -d /tmp/solaros-audio-proof.XXXXXX)
proof_user="solarosproof$$"
proof_created=false
proof_uid=30000
while getent passwd "$proof_uid" >/dev/null || ps -eo uid= | awk -v selected="$proof_uid" '$1==selected {found=1} END {exit !found}'; do
    proof_uid=$((proof_uid + 1))
done
cleanup() {
    if "$proof_created"; then
        pkill -TERM -u "$proof_user" 2>/dev/null || true
        userdel "$proof_user" 2>/dev/null || true
    fi
    mkdir -p "$proof_results"
    cp "$proof_root/runtime/solaros/audio-services.log" "$proof_root/proof/daemon.log" 2>/dev/null || true
    cp "$proof_root/runtime/solaros/audio-status.json" "$proof_root/proof/audio-status.json" 2>/dev/null || true
    cp -a "$proof_root"/proof/. "$proof_results"/ 2>/dev/null || true
    chmod -R u=rwX,go=rX "$proof_results"
    chown -R --reference=/work/build "$proof_results"
    rm -rf "$proof_root"
}
trap cleanup EXIT

# Stage the real installed entry point and its package into builder userland.
# Neither a host path nor the image filesystem is used as an audio runtime.
install -d -m 0755 /usr/lib/originos/originos
install -m 0644 "$proof_source/originos/__init__.py" /usr/lib/originos/originos/
install -m 0644 "$proof_source/originos/audio_session.py" /usr/lib/originos/originos/
install -m 0755 "$proof_source/solaros-audio-session" /usr/lib/originos/
install -m 0755 "$proof_source/solaros-audio-defaults" /usr/lib/originos/

useradd --uid "$proof_uid" --no-create-home --home-dir "$proof_root/home" --shell /bin/bash "$proof_user"
proof_created=true
mkdir -p "$proof_root"/{home,config/pipewire/pipewire.conf.d,state,runtime,proof}
sha256sum /usr/lib/originos/originos/audio_session.py /usr/lib/originos/solaros-audio-session \
    > "$proof_root/proof/source-sha256.txt"
chmod 0700 "$proof_root" "$proof_root"/{home,config,state,runtime,proof}
cat > "$proof_root/config/pipewire/pipewire.conf.d/90-solaros-proof.conf" <<'CONF'
context.objects = [
    { factory = adapter
      args = {
        factory.name = support.null-audio-sink
        node.name = solaros_proof_output
        node.description = "SolarOS isolated virtual test output"
        media.class = Audio/Sink
        audio.position = [ FL FR ]
        adapter.auto-port-config = { mode = dsp monitor = true position = preserve }
      }
    }
]
CONF
cp /work/tests/integration_audio_session.py "$proof_root/proof/check.py"
chown -R "$proof_user:$proof_user" "$proof_root"
runuser -u "$proof_user" -- env -i \
    PATH=/usr/bin:/bin HOME="$proof_root/home" USER="$proof_user" LOGNAME="$proof_user" \
    LANG=C.UTF-8 XDG_RUNTIME_DIR="$proof_root/runtime" \
    XDG_CONFIG_HOME="$proof_root/config" XDG_STATE_HOME="$proof_root/state" \
    PULSE_SERVER="unix:$proof_root/runtime/pulse/native" PIPEWIRE_REMOTE=pipewire-0 \
    SOLAROS_AUDIO_PROOF_DIR="$proof_root/proof" \
    dbus-run-session -- /usr/bin/python3 "$proof_root/proof/check.py" \
    > "$proof_root/proof/session.log" 2>&1
cat "$proof_root/proof/session.log"
