"""Assemble pinned ISO parts on a mounted Drive; preserve existing files."""
import hashlib
from pathlib import Path
import shutil
import tempfile

ISO_NAME = 'SolarOS-Plus-0.2.0-preview-amd64.iso'
ISO_SIZE = 927399936
ISO_SHA256 = 'ad2be46d9f3e404eeb8d080c62936e51527ed1422406d159fd4fcbca35c5c325'
PARTS = ()  # Populated by the notebook generator from the verified manifest.


def file_sha256(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def verify_file(path, size, checksum):
    path = Path(path)
    if path.stat().st_size != size or file_sha256(path) != checksum:
        raise ValueError('Size or SHA-256 mismatch: ' + str(path))


def assemble(folder, work_dir, *, parts=None, name=ISO_NAME,
             size=ISO_SIZE, checksum=ISO_SHA256, progress=print):
    folder, work_dir = Path(folder), Path(work_dir)
    records = PARTS if parts is None else parts
    if not records or Path(name).name != name:
        raise ValueError('Missing part records or invalid output name')
    if not folder.is_dir():
        raise FileNotFoundError('AMD64 folder not found: ' + str(folder))
    final = folder / name
    if final.exists() or final.is_symlink():
        verify_file(final, size, checksum)
        progress('An existing full ISO passed verification: ' + str(final))
        return final
    for part_name, part_size, part_sha in records:
        if Path(part_name).name != part_name or part_size <= 0 or not (folder / part_name).is_file():
            raise ValueError('Missing or invalid part: ' + part_name)
    if sum(part[1] for part in records) != size:
        raise ValueError('The pinned part sizes do not add up to the ISO size')
    if shutil.disk_usage(work_dir).free < size + 16 * 1024 * 1024:
        raise OSError('Not enough temporary runtime disk space')
    with tempfile.TemporaryDirectory(prefix='solaros-full-iso-', dir=work_dir) as temporary:
        local = Path(temporary) / name
        whole = hashlib.sha256()
        total = 0
        with local.open('xb') as output:
            for index, (part_name, part_size, part_sha) in enumerate(records, 1):
                part = folder / part_name
                if part.stat().st_size != part_size:
                    raise ValueError('Incorrect part size: ' + part_name)
                current = hashlib.sha256()
                count = 0
                with part.open('rb') as source:
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        count += len(block)
                        if count > part_size:
                            raise ValueError('Part changed during joining: ' + part_name)
                        output.write(block)
                        current.update(block)
                        whole.update(block)
                        total += len(block)
                if count != part_size or current.hexdigest() != part_sha:
                    raise ValueError('Part SHA-256 mismatch: ' + part_name)
                progress('Verified part %d/%d: %s' % (index, len(records), part_name))
        if total != size or whole.hexdigest() != checksum:
            raise ValueError('The assembled ISO failed its full SHA-256 check')
        progress('Full ISO verified. Writing it to Google Drive...')
        created = False
        try:
            with final.open('xb') as target:
                created = True
                with local.open('rb') as source:
                    shutil.copyfileobj(source, target, length=8 * 1024 * 1024)
                target.flush()
            verify_file(final, size, checksum)
        except BaseException:
            if created:
                final.unlink(missing_ok=True)
            raise
        progress('Verified full ISO created: ' + str(final))
        return final
