SolarOS+ 0.2.3 read-only boot review

This directory contains only the review scripts. Evidence from earlier
releases stays in its original directory. No VM or image build has been run
by preparing these scripts.

Preview a VM command without execution:
  python3 /work/build/023-boot-qa/smoke.py --arch amd64 \
    --iso /image-build/SolarOS-Plus-0.2.3-preview-amd64.iso \
    --sha256 COMPLETED_ISO_SHA256

After the completed ISO and checksum pass build verification and the builder
has released enough RAM, add --start (and optionally --login for serial facts).
Both AMD64 and ARM64 support UEFI review. ARM64 requires Debian's complete
64 MiB AAVMF firmware pair; AMD64 uses OVMF 4M. Keep separate output/runtime
paths per architecture. The default output is /work/build/023-boot-qa/ARCH.

The ISO is a read-only optical disk. Only private firmware variables are
writable. The VM has no installation disk, network, host folders or host audio.
It cannot test a physical disk installation, USB formatting, password recovery
on an installed system, or other installed operating systems.

Inspect output/latest.png. Send one JSON object in output/control.json:
  {"action":"capture"}
  {"action":"close-welcome"}
  {"action":"terminal-check"}
  {"action":"finish","desktop_verified":true,"version_verified":true,
   "note":"Describe the actual reviewed screenshots and version evidence."}
  {"action":"stop"}

Never mark a desktop/version pass without reviewing the evidence. A running
emulator or elapsed boot time does not count. Unknown/unreviewed results stay
false. A timeout saves evidence and exits with a nonzero result.
