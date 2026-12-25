FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d && \
    apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=30 update && \
    apt-get install -y --no-install-recommends python3 python3-pyqt5 python3-pyqt5.qtsvg \
      ca-certificates curl openssl dbus dbus-user-session pipewire pipewire-pulse pipewire-alsa \
      wireplumber alsa-utils pulseaudio-utils unzip zip p7zip-full tar \
      xorriso squashfs-tools squashfs-tools-ng qemu-system-x86 qemu-system-arm qemu-utils ovmf qemu-efi-aarch64 \
      xauth xvfb openbox xterm fonts-dejavu-core dosfstools mtools e2fsprogs \
      proot qemu-user-static build-essential libtalloc-dev pkg-config git && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace/SolarOS-plus
