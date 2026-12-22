"""Private atomic result files, reserved before invoking side effects."""
import json
import os
from pathlib import Path
import tempfile


def reserve_output(path, protected=(), registry=None):
    if not path:
        return None
    path = Path(path).expanduser().absolute()
    protected = list(protected)
    if registry:
        db = str(Path(registry).expanduser().resolve())
        protected.extend(db + suffix for suffix in ('', '-wal', '-shm', '-journal'))
    for item in protected:
        if not item or item == '-':
            continue
        original = Path(item).expanduser().absolute()
        if path.resolve() == original.resolve() or (
                path.exists() and original.exists() and os.path.samefile(path, original)):
            raise ValueError('output must not replace the registry, its journal, or the source input')
    if path.exists():
        if not path.is_file():
            raise ValueError('output must be a file')
        with path.open('rb') as handle:
            if handle.read(16) == b'SQLite format 3\x00':
                raise ValueError('output must not replace a SQLite database')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    os.close(fd)
    return Path(name)


def save_output(value, path, reserved):
    if reserved is None:
        raise ValueError('output destination was not checked before execution')
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n'
    # r+ will not recreate a lost reservation with less restrictive permissions.
    with reserved.open('r+', encoding='utf-8') as handle:
        handle.write(data)
        handle.truncate()
    os.replace(reserved, Path(path).expanduser())
