"""Read and write local library snapshots."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".exr", ".hdr"}


def cache_folder(base, root):
    key = hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:20]
    return base / key


def read_index(folder):
    try:
        rows = json.loads((folder / "index.json").read_text(encoding="utf-8"))
        if isinstance(rows, list) and all(isinstance(row, dict) and isinstance(row.get("meta"), dict)
                and isinstance(row.get("preview"), str) and all(
                isinstance(row.get(key), str) and row[key] for key in ("id", "name", "section"))
                for row in rows):
            return rows
    except (OSError, ValueError):
        pass
    return None


def atomic_write(folder, destination, write):
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        temp = Path(stream.name)
    try:
        write(temp)
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)
