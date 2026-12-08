"""Read and export the GreyBrowser generated-tag exchange format."""

import hashlib
import json
import os
from pathlib import Path
from . import local_sources


from .tag_contract import (GROUP_FOR, INPUT_FORMAT as SAMPLE_FORMAT, INDEX_FORMAT, LABELS as TAG_LABELS,
                           TAG_TOKEN, portable_key, read_index)

LABELS = frozenset(TAG_LABELS)


def read(path):
    return {key: frozenset(tags) for key, tags in read_index(path).items()}


def shared_folder():
    root = Path(os.environ["LOCALAPPDATA"]) / "cache" if os.environ.get("LOCALAPPDATA") else Path.home() / ".cache"
    return root / "GreyBrowser"


def read_overrides(path):
    with path.open(encoding="utf-8-sig") as stream:
        document = json.load(stream)
    if (not isinstance(document, dict) or document.get("format") != "GreyBrowser tag overrides 1"
            or not isinstance(document.get("assets"), dict)):
        raise ValueError(f"Invalid GreyBrowser tag override file: {path}")
    result = {}
    for key, edit in document["assets"].items():
        if not isinstance(edit, dict) or edit.keys() - {"add", "remove"}:
            raise ValueError(f"Invalid tag override for {key}")
        values = edit.get("add", []), edit.get("remove", [])
        if any(not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in LABELS for tag in tags)
               for tags in values) or set(values[0]).intersection(values[1]):
            raise ValueError(f"Invalid tags in override for {key}")
        result[key] = tuple(frozenset(tags) for tags in values)
    return result


def keys(asset, root):
    section, source = asset["section"], asset["_source"]
    if source == "QUIXEL":
        return f'quixel:{asset["id"]}', asset["_key"]
    if source == "POLYHAVEN" and asset.get("polyhaven_slug"):
        modo_section = "polyhaven_hdris" if section == "hdris" else "polyhaven_materials"
        return f'{modo_section}:polyhaven:{asset["polyhaven_slug"]}', asset["_key"]
    if source == "PBR" and root:
        if image_key := local_sources.custom_image_key(root, asset):
            path = image_key
            prefix = "pbr_textures:pbr-texture"
        elif color := asset.get("files", {}).get("Base Color"):
            relative = Path(color)
            name, _, _ = local_sources.map_name(relative)
            path = root / relative.parent / (name or relative.parent.name).casefold()
            prefix = "pbr:pbr"
        else:
            return (asset["_key"],)
        digest = hashlib.sha256(os.path.normcase(str(path)).encode()).hexdigest()
        return f"{prefix}:{digest}", asset["_key"]
    return (asset["_key"],)


def asset_tags(asset, root, categories, index, overrides):
    from .tag_metadata import classify

    section = asset["section"]
    meta = asset.get("meta") or {}
    evidence = {
        "kind": "hdri" if section in {"hdris", "lightmaps"} else "texture" if section == "textures" else "material",
        "name": asset["name"], "categories": categories, "tags": asset.get("polyhaven_tags") or meta.get("tags", []),
        "relative_path": asset.get("image") or asset.get("source_file")
                         or asset.get("files", {}).get("Base Color") or asset.get("id", asset["_key"]),
        "sidecar_metadata": meta, "catalog_area_light": bool(asset.get("area_light") or section == "lightmaps"),
        "attributes": asset.get("polyhaven_attributes") or {},
    }
    local = set(classify(evidence))
    if not (index or overrides):
        return frozenset(local)
    groups = {GROUP_FOR[tag] for tag in local}
    aliases = keys(asset, root)
    local.update(tag for alias in aliases for tag in index.get(alias, ()) if GROUP_FOR[tag] not in groups)
    for alias in reversed(aliases):
        if alias in overrides:
            add, remove = overrides[alias]
            local.difference_update(remove)
            local.update(add)
    return frozenset(local)


def filter_terms(search):
    tokens = search.casefold().split()
    tag_terms = {token for token in tokens if TAG_TOKEN.fullmatch(token)}
    sizes = {token for token in tokens if token.endswith("k") and token[:-1].isdigit()}
    return [token for token in tokens if token not in tag_terms and token not in sizes], {token[4:] for token in tag_terms}, sizes
