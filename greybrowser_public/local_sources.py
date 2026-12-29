"""Index local Bridge surfaces and loose PBR files without loading their textures."""

from collections import defaultdict
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re

from . import library


ROLES = {
    "basecolor": "Base Color", "base_color": "Base Color", "albedo": "Base Color",
    "diffuse": "Base Color", "diff": "Base Color", "color": "Base Color", "col": "Base Color",
    "roughness": "Roughness", "rough": "Roughness",
    "metallic": "Metallic", "metalness": "Metallic", "metal": "Metallic",
    "normal": "Normal", "normalgl": "Normal GL", "normal_gl": "Normal GL", "nor_gl": "Normal GL",
    "normaldx": "Normal DX", "normal_dx": "Normal DX", "nor_dx": "Normal DX",
    "height": "Height", "displacement": "Height", "disp": "Height", "bump": "Bump",
    "opacity": "Alpha", "alpha": "Alpha", "emissive": "Emission Color",
    "emission": "Emission Color", "emission_color": "Emission Color",
    "arm": "Packed", "orm": "Packed", "ao": "AO", "ambientocclusion": "AO",
    "ambient_occlusion": "AO", "preview": "Preview", "thumbnail": "Preview",
}
ROLE = re.compile(r"(?:^|[_. -])(" + "|".join(sorted(ROLES, key=len, reverse=True)) + r")$", re.I)
SIZE = re.compile(r"(?:^|[_. -])(\d+)k(?=$|[_. -])", re.I)
IMAGE_TYPES = library.IMAGE_TYPES | {".tga", ".webp"}
PREVIEW_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
CUSTOM_IMAGE_SECTIONS = ("textures", "hdris", "lightmaps")
DOWNLOAD_STAGING_PREFIX = ".greybrowser-download-"


def custom_image_key(root, asset):
    image = asset.get("image")
    if (root and asset.get("_source") == "PBR" and asset.get("section") in CUSTOM_IMAGE_SECTIONS
            and isinstance(image, str) and image):
        return os.path.normcase(str(root / image))
    return None


def bridge_root(folder):
    return folder.parent if folder.name.casefold() == "downloaded" else folder


def recognize_library_folder(folder):
    bridge = bridge_root(folder)
    try:
        return ("QUIXEL", bridge) if (bridge / "Downloaded" / "assetsData.json").is_file() else None
    except OSError:
        return None


def local_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Asset path points outside the configured library")
    return path


def bridge_path(parts, extensions):
    if (not isinstance(parts, list) or len(parts) < 3 or parts[0] != "surface"
            or any(not isinstance(part, str) or part in {"", ".", ".."}
                   or any(char in part for char in "/\\:\x00") for part in parts)):
        return ""
    return "/".join(("Downloaded", *parts)) if Path(parts[-1]).suffix.lower() in extensions else ""


def bridge_categories(row):
    def walk(tree, parents):
        if isinstance(tree, dict):
            for key, children in tree.items():
                if not parents and key.casefold() == "surface":
                    yield from walk(children, parents)
                else:
                    path = (*parents, key.replace("_", " ").replace("-", " ").title())
                    yield path
                    yield from walk(children, path)

    paths = sorted(set(walk(row.get("assetCategories"), ())))
    categories = row.get("categories")
    if not paths and isinstance(categories, list):
        path = [part.replace("_", " ").title() for part in categories
                if isinstance(part, str) and part.casefold() != "surface"]
        if path:
            paths = [path]
    return paths


def bridge_assets(root):
    index = local_path(root, "Downloaded/assetsData.json")
    rows = json.loads(index.read_text(encoding="utf-8-sig"))
    if not isinstance(rows, list):
        raise ValueError("The Bridge downloaded catalog must contain a list of assets")
    entries = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "surface":
            continue
        ident, name = row.get("id"), row.get("name")
        if not isinstance(ident, str) or not ident or not isinstance(name, str) or not name:
            continue
        sidecar = bridge_path(row.get("jsonPath"), {".json"})
        if not sidecar:
            continue
        preview = bridge_path(row.get("thumb"), PREVIEW_TYPES) or bridge_path(row.get("preview"), PREVIEW_TYPES)
        tags = row.get("semanticTags")
        imperfection = isinstance(tags, dict) and tags.get("asset_type") == "imperfection"
        entries[ident] = {"id": f"quixel:{ident}", "name": name, "section": "textures" if imperfection else "materials",
                          "preview": preview, "sidecar": sidecar, "categories": bridge_categories(row),
                          "meta": {}}
    return list(entries.values())


def map_name(path, *, poly_haven=False):
    size_match = SIZE.search(path.stem)
    size = int(size_match[1]) if size_match else 0
    stem = SIZE.sub("", path.stem)
    if poly_haven:
        stem = re.sub(r"([_. -]col)[_. -]\d+$", r"\1", stem, flags=re.I)
    match = ROLE.search(stem)
    if match:
        return stem[:match.start()].strip("_. -"), ROLES[match[1].casefold()], size
    return stem, "", size


def file_rank(path, size, target):
    return (abs(size - target) if size else 100, size,
            path.suffix.lower() not in {".exr", ".tif", ".tiff"}, path.name.casefold())


def pbr_assets(root, *, poly_haven=False, mode="AUTO", excluded=()):
    directory = root / "Textures" if poly_haven else root
    if not directory.is_dir():
        if poly_haven and not directory.exists():
            return
        raise FileNotFoundError(directory)

    def scan_error(error):
        raise error

    for current, dirs, names in os.walk(directory, onerror=scan_error):
        folder = Path(current)
        dirs[:] = [name for name in dirs
                   if not name.startswith(DOWNLOAD_STAGING_PREFIX)
                   and folder / name not in excluded
                   and not (folder / name).is_symlink()
                   and not getattr(folder / name, "is_junction", lambda: False)()]
        relative = folder.relative_to(root)
        categories = [relative.parts] if relative.parts and not poly_haven else []
        classified = {"TEXTURES": "textures", "HDRIS": "hdris", "LIGHTMAPS": "lightmaps"}.get(mode)
        if not poly_haven and mode == "AUTO":
            markers = {part.casefold().replace(" ", "") for part in (root.name, *relative.parts)}
            if markers & {"lightmaps", "alm"}:
                classified = "lightmaps"
            elif markers & {"hdri", "hdris", "environment", "environments"}:
                classified = "hdris"
        if classified:
            for name in sorted(names):
                path = Path(name)
                if (path.suffix.lower() not in IMAGE_TYPES or path.stem.casefold() in {"preview", "thumbnail"}
                        or (folder / path).is_symlink()):
                    continue
                location = (relative / path).as_posix()
                ident = hashlib.sha256(location.casefold().encode()).hexdigest()
                prefix = {"textures": "pbr-texture:", "lightmaps": "pbr-lightmap:", "hdris": "pbr-hdri:"}[classified]
                asset = {"id": prefix + ident, "name": path.stem.replace("_", " "), "section": classified,
                         "meta": {}, "categories": categories, "image": location,
                         "preview": location if path.suffix.lower() in PREVIEW_TYPES else ""}
                if classified == "textures":
                    asset["role"] = map_name(path)[1]
                elif classified == "lightmaps":
                    asset["area_light"] = True
                yield asset
            continue
        sets = {}
        for name in sorted(names):
            path = Path(name)
            if path.suffix.lower() not in IMAGE_TYPES or (folder / path).is_symlink():
                continue
            prefix, role, size = map_name(path, poly_haven=poly_haven)
            if not role:
                continue
            prefix = prefix or folder.name
            key = (prefix.casefold(), size) if poly_haven else prefix.casefold()
            label, choices = sets.setdefault(key, (prefix, {}))
            rank = file_rank(path, size, 4)
            if role not in choices or rank < choices[role][0]:
                choices[role] = (rank, (relative / path).as_posix())
        materials = len({label.casefold() for label, choices in sets.values() if "Base Color" in choices})
        standalone_preview = next(((relative / name).as_posix() for name in sorted(names)
                                   if Path(name).stem.casefold() in {"preview", "thumbnail"}
                                   and Path(name).suffix.casefold() in PREVIEW_TYPES), "")
        for key, (label, choices) in sets.items():
            if poly_haven and key[1] and "Base Color" in choices and (key[0], 0) in sets:
                choices = {**sets[(key[0], 0)][1], **choices}
            files = {role: item[1] for role, item in choices.items()}
            preview = files.pop("Preview", "")
            if "Base Color" in files:
                if not preview and materials == 1:
                    preview = standalone_preview
                ident = hashlib.sha256(f"{relative.as_posix()}/{key}".encode()).hexdigest()
                label = label.replace("_", " ")
                asset = {"id": ("polyhaven:" if poly_haven else "pbr:") + ident,
                       "name": label.title() if poly_haven else label, "section": "materials",
                       "meta": {}, "categories": categories, "preview": preview, "files": files}
                if (poly_haven and len(relative.parts) == 3 and re.fullmatch(r"[1-9][0-9]*k", relative.name)
                        and relative.parent.name.casefold() == label.replace(" ", "_").casefold()):
                    asset["polyhaven_slug"] = relative.parent.name.casefold()
                if poly_haven:
                    legacy_hash = hashlib.sha256(f"{relative.as_posix()}/{key[0]}".encode()).hexdigest()
                    asset["legacy_ids"] = ["polyhaven:" + legacy_hash]
                yield asset
            elif not poly_haven and mode == "AUTO":
                for role, path in files.items():
                    ident = hashlib.sha256(path.casefold().encode()).hexdigest()
                    yield {"id": "pbr-texture:" + ident, "name": Path(path).stem, "section": "textures",
                           "meta": {}, "categories": categories, "preview": preview, "image": path,
                           "role": role}


def poly_haven_hdris(root):
    folder = root / "HDRIs"
    if not folder.is_dir():
        return
    variants = {}
    for path in folder.rglob("*"):
        if path.suffix.casefold() not in {".exr", ".hdr"} or path.is_symlink() or not path.is_file():
            continue
        if any(part.startswith(DOWNLOAD_STAGING_PREFIX)
               for part in path.relative_to(folder).parts):
            continue
        size = SIZE.search(path.stem)
        label = SIZE.sub("", path.stem)
        relative = path.parent.relative_to(root)
        identity = (relative / (path.stem.casefold() if size else label.casefold())).as_posix()
        rank = (*file_rank(path, int(size[1]) if size else 0, 4)[:2],
                path.suffix.casefold() != ".exr", path.name.casefold())
        if identity not in variants or rank < variants[identity][0]:
            variants[identity] = (rank, path, label, relative)
    for identity, (_, path, label, relative) in variants.items():
        preview = next((path.with_name(stem + ext) for stem in (label + "_preview", label + "_thumbnail",
                                                               path.stem, label)
                        for ext in (".jpg", ".png", ".jpeg", ".webp")
                        if path.with_name(stem + ext).is_file()), None)
        asset = {"id": "polyhaven-hdri:" + identity, "name": label.replace("_", " ").title(),
               "section": "hdris", "meta": {}, "categories": [relative.parts[1:]] if len(relative.parts) > 1 else [],
               "image": path.relative_to(root).as_posix(), "preview": preview.relative_to(root).as_posix() if preview else ""}
        asset["legacy_ids"] = ["polyhaven-hdri:" + (relative / label.casefold()).as_posix()]
        variant_folder = relative.parent if relative.name in {"exr", "hdr"} else relative
        if (len(variant_folder.parts) == 3 and re.fullmatch(r"[1-9][0-9]*k", variant_folder.name)
                and variant_folder.parent.name.casefold() == label.casefold()):
            asset["polyhaven_slug"] = label.casefold()
        yield asset


def scan(root, cache, source, mode="AUTO", excluded=()):
    if cache.resolve().is_relative_to(root.resolve()):
        raise ValueError("The GreyBrowser cache must be outside the asset library")
    if source == "QUIXEL":
        entries = bridge_assets(root)
    elif source == "POLYHAVEN":
        if not root.is_dir():
            raise FileNotFoundError(root)
        entries = [*pbr_assets(root, poly_haven=True), *poly_haven_hdris(root)]
    else:
        entries = list(pbr_assets(root, mode=mode, excluded=excluded))
    entries.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    cache.mkdir(parents=True, exist_ok=True)
    library.atomic_write(cache, cache / "index.json",
                         lambda temp: temp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8"))
    return entries


def bridge_map_metadata(data):
    if not isinstance(data, dict):
        raise ValueError("The Bridge surface metadata must be a JSON object")

    def objects(parent, key):
        entries = parent.get(key)
        if isinstance(entries, list):
            yield from (entry for entry in entries if isinstance(entry, dict))

    result = {}
    for entry in objects(data, "maps"):
        if isinstance(entry.get("uri"), str):
            result[entry["uri"].casefold()] = entry.get("type"), entry.get("colorSpace")
    for component in objects(data, "components"):
        for uri in objects(component, "uris"):
            for resolution in objects(uri, "resolutions"):
                for variant in objects(resolution, "formats"):
                    if isinstance(variant.get("uri"), str):
                        result[variant["uri"].casefold()] = component.get("type"), component.get("colorSpace")
    return result


def resolve_bridge(root, asset, requested, *, source_maps=False):
    sidecar = local_path(root, asset["sidecar"])
    metadata = bridge_map_metadata(json.loads(sidecar.read_text(encoding="utf-8-sig")))
    choices = defaultdict(list)
    for path in sidecar.parent.iterdir():
        if path.suffix.lower() not in IMAGE_TYPES or not path.is_file() or path.is_symlink():
            continue
        _, filename_role, size = map_name(path)
        meta_role, space = metadata.get(path.name.casefold(), (None, None))
        role = ROLES.get(str(meta_role).casefold(), filename_role)
        if role and role != "Preview":
            choices[role].append((path, size, space))
    primary = choices.get("Base Color")
    if not primary and asset["section"] == "textures":
        for role in ("Roughness", "AO", "Height", "Normal", "Normal GL", "Alpha"):
            if role in choices:
                primary = choices[role]
                break
    if not primary:
        raise ValueError("No downloaded image maps found for this Quixel asset")
    main, size, _ = min(primary, key=lambda item: file_rank(item[0], item[1], requested))
    note = f"{size}K" if size else ""
    if size and size != requested:
        note += f" (requested {requested}K)"
    if asset["section"] == "textures":
        return [main], {}, {}, {}, note
    resolved = {role: min(items, key=lambda item: file_rank(item[0], item[1], size or requested))
                for role, items in choices.items()}
    other_sizes = sorted({value[1] for value in resolved.values() if value[1] and value[1] != size})
    if other_sizes:
        note = ", ".join(filter(None, (note, "some maps " + "/".join(f"{size}K" for size in other_sizes))))
    spaces = {role: space for role, (_, _, space) in resolved.items() if isinstance(space, str)}
    maps = {role: entry[0] for role, entry in resolved.items()}
    if source_maps:
        return [], maps, {}, spaces, note
    return material_maps(maps, spaces, note)


def material_maps(maps, spaces=None, note=""):
    maps = dict(maps)
    if "Normal GL" in maps:
        maps["Normal"] = maps.pop("Normal GL")
    if maps.pop("Normal DX", None) and "Normal" not in maps:
        note = ", ".join(filter(None, (note, "DirectX normal skipped; use OpenGL normal")))
    packed = maps.pop("Packed", None)
    channels = {}
    if packed:
        for role, channel in (("Roughness", "Green"), ("Metallic", "Blue")):
            if role not in maps:
                maps[role] = packed
                channels[role] = channel
    maps.pop("AO", None)
    return [], maps, channels, spaces or {}, note


def resolve_pbr(root, asset):
    if asset["section"] == "textures":
        return [local_path(root, asset["image"])], {}, {}, {}, ""
    paths = {role: local_path(root, path) for role, path in asset["files"].items()}
    return material_maps(paths)
