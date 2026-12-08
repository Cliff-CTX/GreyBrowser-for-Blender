"""Check library metadata without loading maps or publishing catalog entries."""

import hashlib
import os
from pathlib import Path
import stat
from time import monotonic

from . import local_sources

POLL_SECONDS = 30
QUIET_SECONDS = 3
TRACKED = local_sources.IMAGE_TYPES | local_sources.PREVIEW_TYPES


def branches(source, root):
    if source == "POLYHAVEN":
        yield from (root / kind for kind in ("Textures", "HDRIs"))
    else:
        yield root


def fingerprint(source, root, excluded, cancelled):
    latest = root.stat().st_mtime_ns
    digest = hashlib.sha256()
    if source == "QUIXEL":
        index = root / "Downloaded" / "assetsData.json"
        info = index.stat()
        return (info.st_mtime_ns, info.st_size), info.st_mtime_ns
    for branch in branches(source, root):
        stack = [branch]
        while stack:
            if cancelled.is_set():
                raise InterruptedError
            folder = stack.pop()
            try:
                info = folder.stat()
                with os.scandir(folder) as rows:
                    entries = sorted(rows, key=lambda row: row.name)
            except FileNotFoundError:
                if folder != branch or folder == root:
                    raise
                digest.update(repr((str(branch), "absent")).encode())
                continue
            latest = max(latest, info.st_mtime_ns)
            names = []
            for entry in entries:
                if entry.name.startswith(local_sources.DOWNLOAD_STAGING_PREFIX) or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    child = Path(entry.path)
                    flags = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                    if child not in excluded and not flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        names.append((entry.name,))
                        stack.append(child)
                elif Path(entry.name).suffix.casefold() in TRACKED:
                    info = entry.stat(follow_symlinks=False)
                    names.append((entry.name, info.st_size, info.st_mtime_ns))
                    latest = max(latest, info.st_mtime_ns)
            digest.update(repr((str(folder), names)).encode())
    return digest.digest(), latest


def probe(source, root, excluded, cache, cancelled):
    started = monotonic()
    signature, modified = fingerprint(source, root, excluded, cancelled)
    try:
        index = cache / "index.json"
        indexed = index.stat().st_mtime_ns
        stale = modified > indexed
    except FileNotFoundError:
        indexed = 0
        stale = True
    pause = min(180, max(POLL_SECONDS, (monotonic() - started) * 15))
    return signature, stale, indexed, pause


def stable_change(signature, observed, now):
    if observed and observed[0] == signature:
        return now - observed[1] >= QUIET_SECONDS, observed
    return False, (signature, now)
