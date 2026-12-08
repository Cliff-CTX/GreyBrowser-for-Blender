"""Discover and download individual Poly Haven backplate photos."""

import hashlib
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, unquote

from . import library, polyhaven

MAX_PHOTO_BYTES = 256 * 1024 * 1024


def photos(index):
    entries = index.get("backplates")
    result = {}
    for formats in entries.values() if isinstance(entries, dict) else ():
        if not isinstance(formats, dict):
            continue
        for variant in ("jpg_pretty", "jpg_plain"):
            record = formats.get(variant)
            if not isinstance(record, dict):
                continue
            url, digest, size = (record.get(field) for field in ("url", "md5", "size"))
            if (not isinstance(url, str) or not isinstance(digest, str)
                    or not re.fullmatch(r"[a-f0-9]{32}", digest) or type(size) is not int
                    or not 0 < size <= MAX_PHOTO_BYTES):
                continue
            try:
                name = unquote(polyhaven.checked_url(url).path.rsplit("/", 1)[-1])
            except ValueError:
                continue
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,180}\.jpe?g", name, re.I) or Path(name).is_reserved():
                continue
            result[digest] = name, {"url": url, "md5": digest, "size": size}
            break
    return sorted(result.values(), key=lambda entry: entry[0].casefold())


def list_photos(slug, cache, online, cancelled):
    if not polyhaven.SLUG.fullmatch(slug):
        raise ValueError("Invalid Poly Haven asset ID")
    if cancelled.is_set():
        return []
    folder = polyhaven.safe_folder(cache.parent, Path(cache.name, slug))
    index = folder / "photos.json"
    if online:
        try:
            data = polyhaven.manifest(slug)
        except (OSError, ValueError):
            if not index.is_file():
                raise
        else:
            data = {"backplates": data.get("backplates", {})}
            library.atomic_write(folder, index, lambda path: path.write_text(json.dumps(data), encoding="utf-8"))
    if not index.is_file():
        return []
    data = json.loads(index.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return []
    return [(name, record, folder / (record["md5"] + ".png")) for name, record in photos(data)]


def fetch_preview(slug, name, record, path):
    url = (f"https://cdn.polyhaven.com/asset_img/backplates/{slug}/{quote(name)}"
           f"?width=480&height=320&format=png&v={record['md5'][:10]}")
    return polyhaven.preview(url, path)


def download(root, slug, name, record, cancelled, online, progress):
    if (name, record) not in photos({"backplates": {"photo": {"jpg_pretty": record}}}) or not polyhaven.SLUG.fullmatch(slug):
        raise ValueError("Invalid Poly Haven backplate")
    if not root.is_dir():
        raise FileNotFoundError("Set an available Poly Haven library folder in Library Folders")
    parent = polyhaven.safe_folder(root, Path("Backplates", slug))
    relative = Path(record["md5"][:16])
    folder = parent / relative
    path = folder / name
    if folder.exists():
        polyhaven.safe_folder(parent, relative)
        if path.is_file() and not path.is_symlink() and path.stat().st_size == record["size"]:
            digest = hashlib.md5(usedforsecurity=False)
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    if cancelled.is_set():
                        raise InterruptedError("Backplate download cancelled")
                    digest.update(block)
            if digest.hexdigest() == record["md5"]:
                return path
        raise ValueError("The existing backplate differs from Poly Haven’s file")
    if not online:
        raise FileNotFoundError("This backplate is unavailable offline")
    with tempfile.TemporaryDirectory(prefix=".greybrowser-download-", dir=parent) as temporary:
        staging = Path(temporary) / "photo"
        staging.mkdir()
        polyhaven.download_map(record, staging / name, cancelled, cancelled, progress)
        if cancelled.is_set():
            raise InterruptedError("Backplate download cancelled")
        # A nonempty destination makes rename fail without overwriting an existing photo.
        if folder.exists():
            raise FileExistsError("A backplate was already downloaded. Reopen the picker")
        staging.rename(folder)
    return path
