SolarOS+ 0.2.0 Preview - AMD64 ISO joiner

Windows compatibility fix v2: hash cleanup uses .NET 2.0/3.5 Clear().
Use this joiner with the same original nine ISO parts; no new parts needed.

1. Download the joiner ZIP and EVERY numbered .iso.partNNN file.
2. Extract ALL files from the joiner ZIP into a normal folder. Do not run
   the joiner while viewing the ZIP. Keep the .ps1 and manifest with it.
3. Put every numbered part together in that extracted folder. Alternatively,
   leave all parts together in its parent folder or your Downloads folder.
   The scripts use the manifest's exact filenames, sizes, count and hashes.
4. Windows 7 or Windows 10: double-click Join-SolarOS.cmd.
   Linux/macOS: open a terminal in the extracted folder and run sh join.sh.

The verified result is SolarOS-Plus-0.2.0-preview-amd64.iso in the folder
containing the parts. Existing ISO files are never overwritten. Parts are
checked before joining, then the complete ISO is checked again. Parts remain.

Disk space: the parts already occupy the full ISO size. Keep at least one
ADDITIONAL full ISO size free in that same folder's drive, plus a little
working space. Keeping both the parts and ISO uses about twice the ISO size.
Read the manifest's ISO line for the exact size in bytes.

If a part is missing, incomplete or has a checksum error, download that part
again. Error messages show the checked folder or the failing file path.
These are raw numbered pieces: do not unzip, rename or open the parts.

Optional explicit parts folder (paths with spaces are supported):
Windows: Join-SolarOS.cmd -PartsDirectory "D:\My Downloads\SolarOS"
Linux/macOS: sh join.sh "/path/to/My Downloads/SolarOS"

The Windows script uses PowerShell 2.0 and .NET streaming SHA256, available
on Windows 7; it also runs on Windows 10. No extra Windows programs needed.
Linux/macOS require sha256sum or shasum, plus standard shell utilities.
