#!/bin/sh
# SolarOS+ split ISO joiner for Linux and macOS. No installation is performed.
set -eu
SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
MANIFEST="$SCRIPT_DIR/SolarOS-Plus-0.2.0-preview-arm64.manifest.txt"
SPEC=''
OUTPUT_TEMP=''
cleanup() {
    [ -z "$SPEC" ] || rm -f "$SPEC"
    [ -z "$OUTPUT_TEMP" ] || rm -f "$OUTPUT_TEMP"
}
trap cleanup 0
trap 'exit 130' INT
trap 'exit 143' TERM
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[ "$#" -le 1 ] || fail 'Usage: sh join.sh ["/path/to/parts folder"]'
EXPLICIT_DIR=''
if [ "$#" -eq 1 ]; then
    case "$1" in /*) requested=$1 ;; *) requested="$PWD/$1" ;; esac
    EXPLICIT_DIR=$(CDPATH= cd -P "$requested" && pwd) || fail "Parts folder is unavailable: $1"
fi
[ -f "$MANIFEST" ] || fail "Manifest missing: $MANIFEST. Extract the complete joiner ZIP first."
[ "$(wc -c < "$MANIFEST" | tr -d ' ')" -le 65536 ] || fail 'Manifest is unexpectedly large.'
SPEC=$(mktemp "${TMPDIR:-/tmp}/solaros-join-manifest.XXXXXX") || fail 'Could not create a temporary manifest file.'
# Parse data, never shell commands. Restrict filenames to the exact published
# ISO and a contiguous numbered part set before using any path from the file.
awk '
function bad() { exit 1 }
function size_ok(s) { return s ~ /^[1-9][0-9]*$/ && length(s) <= 15 && s + 0 > 0 }
function hash_ok(s) { return length(s) == 64 && s !~ /[^0-9a-fA-F]/ }
{ sub(/\r$/, "") }
NR == 1 { if ($0 != "SOLAROS-ISO-PARTS 1") bad(); next }
NR == 2 {
    if (NF != 4 || $1 != "ISO" || $2 != "SolarOS-Plus-0.2.0-preview-arm64.iso" || !size_ok($3) || !hash_ok($4)) bad()
    iso=$2; expected=$3+0; print $1, $2, $3, tolower($4); next
}
NR > 2 {
    count++
    if (count > 999 || NF != 4 || $1 != "PART" || $2 != sprintf("%s.part%03d",iso,count) || !size_ok($3) || !hash_ok($4)) bad()
    total += $3+0; if (total > expected) bad(); print $1, $2, $3, tolower($4)
}
END { if (NR < 3 || count < 1 || total != expected) exit 1 }
' "$MANIFEST" > "$SPEC" || fail "Malformed manifest: $MANIFEST"
read -r kind ISO_NAME ISO_SIZE ISO_HASH < "$SPEC"
if command -v sha256sum >/dev/null 2>&1; then
    hash_file() { sha256sum "$1" | awk '{print tolower($1)}'; }
elif command -v shasum >/dev/null 2>&1; then
    hash_file() { shasum -a 256 "$1" | awk '{print tolower($1)}'; }
else
    fail 'A SHA-256 tool is required: sha256sum (Linux) or shasum (macOS).'
fi
PART_DIR=''
PARENT_DIR=$(dirname "$SCRIPT_DIR")
DOWNLOAD_DIR="${HOME:-$SCRIPT_DIR}/Downloads"
if [ -n "$EXPLICIT_DIR" ]; then
    set -- "$EXPLICIT_DIR"
else
    set -- "$SCRIPT_DIR" "$PARENT_DIR" "$DOWNLOAD_DIR"
fi
for candidate in "$@"; do
    complete=yes
    while read -r kind name bytes digest; do
        [ "$kind" = PART ] || continue
        if [ ! -f "$candidate/$name" ] || [ -L "$candidate/$name" ]; then
            complete=no
            break
        fi
    done < "$SPEC"
    if [ "$complete" = yes ]; then PART_DIR=$candidate; break; fi
done
if [ -z "$PART_DIR" ]; then
    printf 'ERROR: A complete part set was not found. Put every exact manifest part together.\nChecked:\n' >&2
    for candidate in "$@"; do printf '  %s\n' "$candidate" >&2; done
    exit 1
fi
OUTPUT="$PART_DIR/$ISO_NAME"
[ ! -e "$OUTPUT" ] && [ ! -L "$OUTPUT" ] || fail "Output already exists; it will not be replaced: $OUTPUT"
printf 'Checking all parts in: %s\n' "$PART_DIR"
while read -r kind name bytes digest; do
    [ "$kind" = PART ] || continue
    part="$PART_DIR/$name"
    actual_size=$(wc -c < "$part" | tr -d ' ')
    [ "$actual_size" = "$bytes" ] || fail "Incorrect part size: $part (expected $bytes bytes; found $actual_size). Download this part again."
    actual_hash=$(hash_file "$part") || fail "Could not read part: $part"
    [ "$actual_hash" = "$digest" ] || fail "Checksum mismatch: $part. Download this part again."
done < "$SPEC"
OUTPUT_TEMP=$(mktemp "$PART_DIR/.solaros-join.XXXXXX") || fail "Cannot create output in: $PART_DIR. Check free space and permissions."
printf 'Joining to: %s\n' "$OUTPUT"
while read -r kind name bytes digest; do
    [ "$kind" = PART ] || continue
    cat "$PART_DIR/$name" >> "$OUTPUT_TEMP" || fail "Could not write output in: $PART_DIR. Check free space."
done < "$SPEC"
[ "$(wc -c < "$OUTPUT_TEMP" | tr -d ' ')" = "$ISO_SIZE" ] || fail 'Joined ISO has an incorrect size. Original parts were kept.'
[ "$(hash_file "$OUTPUT_TEMP")" = "$ISO_HASH" ] || fail 'Joined ISO SHA-256 does not match the manifest. Original parts were kept.'
# Hard linking publishes without replacing any path that appeared meanwhile.
# The temporary file is in the same directory/filesystem as the final ISO.
ln "$OUTPUT_TEMP" "$OUTPUT" || fail "Cannot publish ISO without replacing an existing path: $OUTPUT"
# ln treats a racing destination directory specially. Detect that case and
# remove only the extra hard link to our own temporary inode.
if [ ! -f "$OUTPUT" ] || [ ! "$OUTPUT" -ef "$OUTPUT_TEMP" ]; then
    nested="$OUTPUT/$(basename "$OUTPUT_TEMP")"
    if [ -f "$nested" ] && [ "$nested" -ef "$OUTPUT_TEMP" ]; then rm -f "$nested"; fi
    fail "The output path changed while joining: $OUTPUT. Original parts were kept."
fi
rm -f "$OUTPUT_TEMP"
OUTPUT_TEMP=''
printf 'Verified ISO ready: %s\nSHA-256: %s\nOriginal parts were kept.\n' "$OUTPUT" "$ISO_HASH"
