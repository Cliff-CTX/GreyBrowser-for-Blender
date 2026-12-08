"""Review and copy older loose Poly Haven assets into the shared library."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from . import local_sources, polyhaven


MAP_EXTENSIONS = {".png", ".jpg", ".jpeg", ".exr", ".tif", ".tiff"}


@dataclass(frozen=True)
class ImportPlan:
    destination: Path
    groups: tuple
    existing: tuple
    conflicts: tuple
    unrecognized: int


def ordinary(path, test):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return test(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def classify(path):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", path.name):
        return None
    label, role, size = local_sources.map_name(path, poly_haven=True)
    size = f"{size}k"
    suffix = path.suffix.casefold()
    slug = label.casefold()
    if size not in polyhaven.DOWNLOAD_RESOLUTIONS or not polyhaven.SLUG.fullmatch(slug):
        return None
    if role and suffix in MAP_EXTENSIONS:
        return Path("Textures", slug, size), role
    if suffix in {".hdr", ".exr"} and path.stem.casefold() == f"{slug}_{size}":
        return Path("HDRIs", slug, size, suffix[1:]), "Image"
    return None


def same_file(left, right):
    if not all(ordinary(path, stat.S_ISREG) for path in (left, right)):
        return False
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as first, right.open("rb") as second:
        for block in iter(lambda: first.read(1024 * 1024), b""):
            if block != second.read(1024 * 1024):
                return False
    return True


def folder_status(root, relative, files):
    folder = root
    for part in relative.parts:
        folder /= part
        if (folder.exists() or folder.is_symlink()) and not ordinary(folder, stat.S_ISDIR):
            return "conflict"
    if folder.exists():
        return "existing" if all(same_file(path, folder / path.name) for path in files) else "conflict"
    if relative.parts[0] == "HDRIs":
        legacy = folder.parent / files[0].name
        if legacy.exists() or legacy.is_symlink():
            return "existing" if same_file(files[0], legacy) else "conflict"
    return "new"


def plan(source, destination):
    source = source.resolve(strict=True)
    if not ordinary(destination, stat.S_ISDIR):
        raise ValueError("Choose an existing Poly Haven library folder")
    destination = destination.resolve(strict=True)
    if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Choose an old download folder separate from the current library")
    candidates = {}
    unrecognized = 0
    for current, dirs, names in os.walk(source, followlinks=False):
        folder = Path(current)
        dirs[:] = [name for name in dirs if ordinary(folder / name, stat.S_ISDIR)
                   and not name.startswith(local_sources.DOWNLOAD_STAGING_PREFIX)]
        for name in names:
            path = folder / name
            result = classify(path) if ordinary(path, stat.S_ISREG) else None
            if not result:
                unrecognized += 1
                continue
            relative, role = result
            candidates.setdefault(relative, []).append((path, role))
    groups, existing, conflicts = [], [], []
    for relative, entries in sorted(candidates.items()):
        if not any(role in {"Base Color", "Image"} for _, role in entries):
            unrecognized += len(entries)
            continue
        unique = {}
        ambiguous = False
        for path, _ in entries:
            previous = unique.setdefault(path.name.casefold(), path)
            if previous != path and not same_file(previous, path):
                ambiguous = True
        files = tuple(unique.values())
        status = "conflict" if ambiguous else folder_status(destination, relative, files)
        if status == "new":
            groups.append((relative, files))
        elif status == "existing":
            existing.append(relative)
        else:
            conflicts.append(relative)
    return ImportPlan(destination, tuple(groups), tuple(existing), tuple(conflicts), unrecognized)


def copy_plan(plan, cancelled):
    copied, skipped, errors = 0, 0, []
    for relative, files in plan.groups:
        if cancelled.is_set():
            break
        try:
            if not ordinary(plan.destination, stat.S_ISDIR):
                raise OSError("Poly Haven library folder changed")
            if folder_status(plan.destination, relative, files) != "new":
                skipped += 1
                continue
            with tempfile.TemporaryDirectory(prefix=local_sources.DOWNLOAD_STAGING_PREFIX,
                                             dir=plan.destination) as temporary:
                staging = Path(temporary) / "files"
                staging.mkdir()
                for source in files:
                    if not ordinary(source, stat.S_ISREG):
                        raise OSError(f"Source file changed: {source.name}")
                    if cancelled.is_set():
                        return copied, skipped, errors
                    shutil.copy2(source, staging / source.name, follow_symlinks=False)
                if cancelled.is_set():
                    break
                if folder_status(plan.destination, relative, files) != "new":
                    skipped += 1
                    continue
                parent = polyhaven.safe_folder(plan.destination, relative.parent)
                staging.rename(parent / relative.name)
                copied += 1
        except (OSError, ValueError) as error:
            errors.append(f"{relative.as_posix()}: {error}")
    return copied, skipped, errors
