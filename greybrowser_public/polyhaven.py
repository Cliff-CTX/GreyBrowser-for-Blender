"""Poly Haven API and shared on-disk download layout."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Event, Lock
from time import monotonic
from urllib.parse import unquote, urlsplit
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import library, local_sources


API = "https://api.polyhaven.com"
HOSTS = {"api.polyhaven.com", "cdn.polyhaven.com", "dl.polyhaven.org"}
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
SIZE = re.compile(r"[1-9][0-9]*k")
DOWNLOAD_RESOLUTIONS = ("1k", "2k", "4k", "8k", "16k")
RECOVERED_TEXTURES = "Recovered Textures"
RECOVERY_ROLES = {
    "diffuse", "nor_gl", "nor_dx", "rough", "displacement", "metal", "metalness", "ao", "arm", "bump", "spec",
}


class DownloadProgress:
    def __init__(self):
        self.lock = Lock()
        self.received = self.total = 0
        self.started = monotonic()

    def advance(self, amount):
        with self.lock:
            self.received += amount

    def snapshot(self):
        with self.lock:
            return self.received, self.total, self.received / max(0.1, monotonic() - self.started)


def format_bytes(value):
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024


def checked_url(url):
    target = urlsplit(url)
    if target.scheme != "https" or target.netloc not in HOSTS:
        raise ValueError("Unexpected Poly Haven download host")
    return target


class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        checked_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url):
    checked_url(url)
    return build_opener(Redirect()).open(Request(url, headers={"User-Agent": "GreyBrowser-Blender/1.0"}), timeout=15)


def get_json(url):
    with request(url) as response:
        data = response.read(24 * 1024 * 1024 + 1)
    if len(data) > 24 * 1024 * 1024:
        raise ValueError("Poly Haven response is too large")
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise ValueError("Invalid Poly Haven response")
    return payload


def catalog(cache):
    entries = get_json(API + "/assets")
    cache.parent.mkdir(parents=True, exist_ok=True)
    library.atomic_write(cache.parent, cache, lambda p: p.write_text(json.dumps(entries), encoding="utf-8"))
    return entries


def slug_of(asset):
    if asset.get("polyhaven_slug"):
        return asset["polyhaven_slug"]
    name = Path(asset.get("image") or asset["files"]["Base Color"]).name
    return local_sources.map_name(Path(name), poly_haven=True)[0].casefold()


def local_resolution(asset):
    path = Path(asset.get("image") or asset["files"]["Base Color"])
    match = local_sources.SIZE.search(path.stem)
    return match[1] + "k" if match else next((part for part in reversed(path.parts[:-1])
                                             if SIZE.fullmatch(part)), "")


def merge(local, online, preferred):
    groups = {}
    for asset in local:
        slug = slug_of(asset)
        groups.setdefault((asset["section"], slug), []).append(asset)
    remote = {}
    for slug, info in online.items():
        if isinstance(info, dict) and SLUG.fullmatch(slug) and isinstance(info.get("name"), str):
            kind = info.get("type")
            section = "hdris" if kind == 0 else "materials" if kind == 1 else None
            if section:
                remote[(section, slug)] = info
    entries = []
    for section, slug in groups.keys() | remote.keys():
        variants = groups.get((section, slug), [])
        info = remote.get((section, slug), {})
        if not info and not any(a.get("polyhaven_slug") for a in variants):
            entries.extend(variants)
            continue
        def variant_rank(asset):
            name = asset.get("image") or asset["files"]["Base Color"]
            resolution = local_resolution(asset)
            return (abs(int(resolution[:-1]) - preferred) if resolution else 100,
                    Path(name).suffix.casefold() != ".exr", name)
        variant = min(variants, key=variant_rank) if variants else None
        asset = dict(variant) if variant else {
            "name": info["name"], "meta": {}, "preview": "", "section": section, "categories": [],
        }
        asset.update(polyhaven_slug=slug, remote=not variants, online=bool(info),
                     old_ids=[value for a in variants for value in (a["id"], *a.get("legacy_ids", ()))],
                     id=f"polyhaven:{section}:{slug}")
        if variant:
            asset["import_id"] = variant["id"]
        local_variants = {}
        for item in sorted(variants, key=variant_rank):
            resolution = local_resolution(item)
            if resolution:
                local_variants.setdefault(resolution, item)
        asset["local_variants"] = local_variants
        if info:
            asset["name"] = info["name"]
            asset["polyhaven_tags"] = info.get("tags", [])
            asset["polyhaven_attributes"] = info.get("attributes", {})
            category = info.get("category")
            if isinstance(category, str) and category:
                asset["categories"] = [tuple(part.strip() for part in category.split("/") if part.strip())]
            elif isinstance(info.get("categories"), list):
                asset["categories"] = [(part,) for part in info["categories"] if isinstance(part, str)]
            revision = hashlib.sha256(str(info.get("img_version", "")).encode()).hexdigest()[:12]
            asset["online_preview_name"] = f"{slug}-{revision}.png"
            asset["online_preview_url"] = (f"https://cdn.polyhaven.com/asset_img/thumbs/{slug}.png"
                                           f"?width=256&height=256&format=png&v={revision}")
        entries.append(asset)
    return sorted(entries, key=lambda asset: (asset["name"].casefold(), asset["id"]))


def preview(url, destination):
    with request(url) as response:
        data = response.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Unexpected Poly Haven preview")
    destination.parent.mkdir(parents=True, exist_ok=True)
    library.atomic_write(destination.parent, destination, lambda path: path.write_bytes(data))
    return destination


def manifest(slug):
    if not SLUG.fullmatch(slug):
        raise ValueError("Invalid Poly Haven asset ID")
    return {role.casefold(): value for role, value in get_json(f"{API}/files/{slug}").items()
            if isinstance(value, dict)}


def formats(section):
    return ("exr", "hdr") if section == "hdris" else ("png", "jpg", "exr", "tif")


def resolutions(index, section):
    primary = index.get("hdri" if section == "hdris" else "diffuse", {})
    return sorted((key for key, options in primary.items()
                   if SIZE.fullmatch(key) and isinstance(options, dict)
                   and any(fmt in options for fmt in formats(section))), key=lambda key: int(key[:-1]))


def download_map(record, path, cancelled, stopped, progress):
    size = 0
    digest = hashlib.md5(usedforsecurity=False)
    with request(record["url"]) as response, path.open("xb") as output:
        while not (cancelled.is_set() or stopped.is_set()):
            chunk = response.read(256 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > record["size"]:
                raise ValueError(f"Unexpected size for {path.name}")
            digest.update(chunk)
            output.write(chunk)
            progress.advance(len(chunk))
    if cancelled.is_set() or stopped.is_set():
        raise InterruptedError("Download cancelled")
    if size != record["size"] or digest.hexdigest() != record["md5"]:
        raise ValueError(f"Download verification failed for {path.name}")


def map_records(index, section, resolution):
    primary = "hdri" if section == "hdris" else "diffuse"
    roles = {primary: "Image"} if primary == "hdri" else {
        "diffuse": "Base Color", "nor_gl": "Normal GL", "rough": "Roughness", "displacement": "Height",
        "metal": "Metallic", "metalness": "Metallic", "ao": "AO", "arm": "Packed", "bump": "Bump",
    }
    records = {}
    for key, role in roles.items():
        options = index.get(key, {}).get(resolution, {})
        record = next((options[fmt] for fmt in formats(section) if fmt in options), None)
        if record is None or role in records:
            continue
        target = checked_url(record["url"])
        name = unquote(target.path.rsplit("/", 1)[-1])
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name)
                or Path(name).suffix.casefold().lstrip(".") not in formats(section)):
            raise ValueError("Invalid Poly Haven filename")
        records[role] = name, record
    if roles[primary] not in records:
        raise ValueError("No supported Poly Haven main image")
    return records


def plan_size(records):
    return sum(int(record["size"]) for _, record in records.values())


def exact_texture_request(path):
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name) or not valid_recovery_format(name):
        return None
    slug, role, size = local_sources.map_name(Path(name), poly_haven=True)
    if len(parts) >= 4 and parts[-4].casefold() in {"textures", RECOVERED_TEXTURES.casefold()}:
        slug, resolution = (part.casefold() for part in parts[-3:-1])
        if size and f"{size}k" != resolution:
            return None
    elif role and size:
        resolution = f"{size}k"
    else:
        return None
    slug = slug.casefold()
    if SLUG.fullmatch(slug) and resolution in DOWNLOAD_RESOLUTIONS:
        return slug, resolution, name
    return None


def valid_recovery_format(name):
    return Path(name).suffix.casefold().lstrip(".") in {*formats("materials"), "jpeg", "tiff"}


def exact_texture_plan(root, paths, cancelled):
    if not root.is_dir():
        raise FileNotFoundError("The Poly Haven library folder is unavailable")
    requests = {request for path in paths if (request := exact_texture_request(path))}
    indexes = {}
    plan = []
    for slug, resolution, name in sorted(requests):
        if cancelled.is_set():
            return []
        if slug not in indexes:
            try:
                indexes[slug] = manifest(slug)
            except HTTPError as error:
                if error.code != 404:
                    raise
                indexes[slug] = {}
        candidates = {}
        for role, variants in indexes[slug].items():
            if role not in RECOVERY_ROLES or not isinstance(variants.get(resolution), dict):
                continue
            for record in variants[resolution].values():
                if not isinstance(record, dict):
                    continue
                url, size, digest = record.get("url"), record.get("size"), record.get("md5")
                if not isinstance(url, str) or type(size) is not int or size <= 0 or not isinstance(digest, str):
                    continue
                try:
                    target = checked_url(url)
                except ValueError:
                    continue
                if unquote(target.path.rsplit("/", 1)[-1]) == name and re.fullmatch(r"[a-f0-9]{32}", digest):
                    candidates[url] = {"url": url, "size": size, "md5": digest}
        if len(candidates) == 1:
            plan.append((slug, resolution, name, next(iter(candidates.values()))))
    return plan


def recover_textures(root, plan, cancelled, progress):
    """Publish verified files without replacing an existing texture."""
    completed, failures = [], []
    stopped = Event()
    for slug, resolution, name, record in plan:
        if cancelled.is_set():
            break
        try:
            if (not SLUG.fullmatch(slug) or resolution not in DOWNLOAD_RESOLUTIONS
                    or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name)
                    or not valid_recovery_format(name)):
                raise ValueError("Invalid Poly Haven recovery destination")
            directory = safe_folder(root, Path(RECOVERED_TEXTURES, slug, resolution))
            destination = directory / name
            if not destination.exists():
                with tempfile.TemporaryDirectory(prefix=local_sources.DOWNLOAD_STAGING_PREFIX, dir=directory) as tmp:
                    staged = Path(tmp) / name
                    download_map(record, staged, cancelled, stopped, progress)
                    if cancelled.is_set():
                        break
                    try:
                        if os.name == "nt":
                            staged.rename(destination)
                        else:
                            os.link(staged, destination)
                    except FileExistsError:
                        pass
            if destination.is_symlink() or not destination.is_file() or destination.stat().st_size != record["size"]:
                raise ValueError("A conflicting file already exists")
            with destination.open("rb") as stream:
                if hashlib.file_digest(stream, lambda: hashlib.md5(usedforsecurity=False)).hexdigest() != record["md5"]:
                    raise ValueError("A conflicting file already exists")
        except InterruptedError:
            break
        except (OSError, ValueError) as error:
            failures.append(f"{name}: {error}")
        else:
            completed.append(str(destination))
    return completed, failures


def download_batch(root, asset, preferred, cancelled, index, progress, threads, exact=False):
    completed = []
    try:
        if cancelled.is_set():
            return completed, ""
        index = manifest(asset["polyhaven_slug"]) if index is None else index
        section = asset["section"]
        choices = resolutions(index, section)
        if not choices:
            raise ValueError("No compatible Poly Haven files")
        if preferred == "ALL":
            choices = [size for size in DOWNLOAD_RESOLUTIONS
                       if size in choices and size not in asset.get("local_variants", {})]
        elif exact:
            if preferred not in choices:
                raise ValueError(f"{preferred.upper()} is no longer available for this asset")
            choices = [preferred]
        else:
            choices = [min(choices, key=lambda key: (abs(int(key[:-1]) - int(preferred[:-1])), -int(key[:-1])))]
        plans = {size: map_records(index, section, size) for size in choices}
        with progress.lock:
            progress.total = sum(plan_size(records) for records in plans.values())
            progress.started = monotonic()
        for size, records in plans.items():
            if cancelled.is_set():
                break
            completed.append((download(root, asset, size, cancelled, records, progress, threads), size))
    except InterruptedError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as error:
        return completed, str(error)
    return completed, ""


def download(root, asset, resolution, cancelled, records, progress, threads):
    slug = asset["polyhaven_slug"]
    if not SLUG.fullmatch(slug) or not SIZE.fullmatch(resolution):
        raise ValueError("Invalid Poly Haven asset ID or resolution")
    section = asset["section"]
    if not root.is_dir():
        raise FileNotFoundError(root)
    relative = Path("HDRIs" if section == "hdris" else "Textures") / slug
    relative /= resolution
    if section == "hdris":
        filename = records["Image"][0]
        if not (root / relative / filename).is_file():
            relative /= Path(filename).suffix[1:].lower()
    folder = safe_folder(root, relative.parent)
    destination = folder / relative.name
    files = {role: (relative / name).as_posix() for role, (name, _) in records.items()}
    if destination.exists():
        safe_folder(root, relative)
        for name, record in records.values():
            path = destination / name
            if not path.is_file() or path.stat().st_size != record["size"]:
                raise FileExistsError(f"Existing Poly Haven file is missing or incomplete: {path}")
            digest = hashlib.md5(usedforsecurity=False)
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    if cancelled.is_set():
                        raise InterruptedError("Download cancelled")
                    digest.update(block)
                    progress.advance(len(block))
            if digest.hexdigest() != record["md5"]:
                raise ValueError(f"Existing Poly Haven file failed verification: {path}")
    else:
        stopped = Event()
        with tempfile.TemporaryDirectory(prefix=local_sources.DOWNLOAD_STAGING_PREFIX, dir=folder) as temporary:
            staging = Path(temporary)
            with ThreadPoolExecutor(max_workers=min(threads, len(records))) as workers:
                jobs = [workers.submit(download_map, record, staging / name, cancelled, stopped, progress)
                        for name, record in records.values()]
                try:
                    for job in as_completed(jobs):
                        job.result()
                finally:
                    stopped.set()
            if cancelled.is_set():
                raise InterruptedError("Download cancelled")
            safe_folder(root, relative.parent)
            if destination.exists():
                raise FileExistsError(destination)
            staging.rename(destination)
    result = dict(asset, remote=False)
    if section == "hdris":
        result["image"] = files["Image"]
    else:
        result["files"] = files
    return result


def safe_folder(root, relative):
    folder = root
    for part in relative.parts:
        folder /= part
        if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
            raise ValueError("Poly Haven destination uses a redirected folder")
        folder.mkdir(exist_ok=True)
    return folder
