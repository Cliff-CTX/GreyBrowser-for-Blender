"""Shared catalog identity, search, and file resolution for browser assets."""

from concurrent.futures import Future
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import lru_cache
import json
from pathlib import Path

from . import generated_tags, library, local_sources
from .local_sources import custom_image_key
from .tag_contract import group_filters, matches_filters, matches_text

ENVIRONMENT_SECTIONS = frozenset({"hdris", "lightmaps"})


@dataclass
class SourceCatalog:
    source: str
    root: Path | None
    cache: Path | None = None
    job: Future | None = None
    entries: list = field(default_factory=list)
    reachable: bool = False
    error: str = ""
    has_index: bool = False
    requested_scan: bool = False
    scan_pending: bool = False
    downloads: list = field(default_factory=list)
    mode: str = "AUTO"
    excluded: tuple = ()
    refresh_signature: object = None
    refresh_observed: tuple | None = None
    refresh_due: float = 0.0

    def set_availability(self, reachable, error=""):
        error = error or ("" if reachable else "Files Unreachable")
        changed = (self.reachable, self.error) != (reachable, error)
        self.reachable, self.error = reachable, error
        return changed

    def check_root(self):
        try:
            reachable = self.root is not None and self.root.is_dir()
        except OSError:
            reachable = False
        return self.set_availability(reachable)

    def restore_index(self, slot):
        rows = library.read_index(self.cache)
        if rows is None:
            return False
        self.entries = attach_source(self.source, rows, slot)
        self.has_index = True
        return self.source != "POLYHAVEN" or all("legacy_ids" in row for row in rows)


def load_snapshot(source, root, cache, slot):
    catalog = SourceCatalog(source, root, cache)
    ready = catalog.restore_index(slot)
    catalog.check_root()
    return ready, catalog


@dataclass
class AssetFiles:
    folder: Path
    images: list
    maps: dict = field(default_factory=dict)
    channels: dict = field(default_factory=dict)
    spaces: dict = field(default_factory=dict)
    note: str = ""

    def paths(self):
        return [*self.images, *self.maps.values()]


def attach_source(source, entries, slot=""):
    slot = slot or source
    return [dict(asset, section="lightmaps" if asset.get("area_light") else asset["section"],
                 _source=source, _catalog=slot, _key=f"{slot}:{asset['id']}") for asset in entries]


def custom_image_view(catalog, overrides):
    for asset in catalog.entries:
        section = overrides.get(custom_image_key(catalog.root, asset))
        if section:
            asset = dict(asset, section=section, _detected_section=asset["section"],
                         area_light=section == "lightmaps")
            if section == "textures" and "role" not in asset:
                asset["role"] = local_sources.map_name(Path(asset["image"]))[1]
        yield asset


def exact_variant(asset, resolution):
    if not asset or not resolution:
        return asset
    chosen = asset.get("local_variants", {}).get(resolution)
    if not chosen:
        return None
    fields = {field: chosen[field] for field in ("files", "image") if field in chosen}
    return dict(asset, import_id=chosen["id"], **fields)


def environment_path(catalog, asset):
    return local_sources.local_path(catalog.root, asset["image"])


def resolve_files(catalog, asset, resolution, *, for_import=False):
    root = catalog.root
    if catalog.source == "QUIXEL":
        folder = local_sources.local_path(root, asset["sidecar"]).parent
        images, maps, channels, spaces, note = local_sources.resolve_bridge(root, asset, resolution)
        files = AssetFiles(folder, images, maps, channels, spaces, note)
    elif for_import:
        images, maps, channels, spaces, note = local_sources.resolve_pbr(root, asset)
        files = AssetFiles(root, images, maps, channels, spaces, note)
    else:
        names = [asset["image"]] if "image" in asset else list(asset.get("files", {}).values())
        paths = [local_sources.local_path(root, name) for name in names]
        return AssetFiles(paths[0].parent if paths else root, paths)
    if for_import and any(not path.is_file() for path in files.paths()):
        raise FileNotFoundError("An image is missing")
    return files


def category_path(category, members):
    if not category:
        return ()
    if category.startswith("["):
        try:
            parts = tuple(json.loads(category))
            if parts in members:
                return parts
        except (TypeError, ValueError):
            pass
    return next((path for path in members if "_".join(path).casefold() == category.casefold()), ())


def category_key(path):
    return json.dumps(path, ensure_ascii=False) if path else ""


def category_index(entries, categories_for, source_labels=None):
    members = {}
    for asset in entries:
        paths = categories_for(asset)
        if source_labels:
            source = (source_labels[asset["_source"]],)
            paths = [source + path for path in paths] or [source]
        for prefix in {path[:length] for path in paths for length in range(1, len(path) + 1)}:
            members.setdefault(prefix, []).append(asset)
    return members


def search_chips(query):
    _, tags, sizes = generated_tags.filter_terms(query)
    labels = {size: size.upper() for size in sizes}
    labels.update({f"tag:{tag}": generated_tags.TAG_LABELS.get(tag, tag.replace("-", " ").capitalize()) for tag in tags})
    return [(token, labels[token]) for token in dict.fromkeys(query.casefold().split()) if token in labels]


def remove_search_chip(query, token):
    return " ".join(word for word in query.split() if word.casefold() != token)


class CatalogSearch:
    def __init__(self, categories_for, catalog_for):
        self.categories_for = categories_for
        self.catalog_for = catalog_for
        self.set_tags({}, set())
        self.replace([], None)

    def set_tags(self, tags, excluded, overrides=None):
        if tags is not getattr(self, "tags", None) or overrides != getattr(self, "overrides", None):
            self.asset_tags = {}
        self.tags, self.excluded = tags, excluded
        self.overrides = overrides
        self.filtered.cache_clear()

    def replace(self, entries, labels):
        self.entries, self.labels = entries, labels
        self.names = {asset["_key"]: asset["name"].casefold() for asset in entries}
        self.asset_tags.clear()
        self.section.cache_clear()
        self.filtered.cache_clear()

    @lru_cache(maxsize=4)
    def section(self, section):
        entries = [asset for asset in self.entries if asset["section"] == section]
        return entries, category_index(entries, self.categories_for, self.labels)

    @lru_cache(maxsize=8)
    def filtered(self, section, category, query, hide_rules="", favorite_ids=None, local_only=False):
        entries, members = self.section(section)
        path = category_path(category, members)
        return search(members[path] if path else entries, query, hide_rules, favorite_ids,
                      local_only, self.tags, self.excluded, self.catalog_for,
                      names=self.names, tag_cache=self.asset_tags,
                      categories_for=self.categories_for, overrides=self.overrides)


def search(entries, query, hide_rules, favorites, local_only, tags, excluded_tags, catalog_for,
           *, names=None, tag_cache=None, categories_for=lambda asset: asset.get("categories", ()), overrides=None):
    tokens, exact_tags, sizes = generated_tags.filter_terms(query)
    groups = group_filters(exact_tags)
    rules = [line.strip() for line in hide_rules.casefold().replace(",", "\n").splitlines() if line.strip()]
    phrases = [rule for rule in rules if "*" not in rule and "?" not in rule]
    globs = [rule for rule in rules if "*" in rule or "?" in rule]
    matches = []
    for asset in entries:
        if local_only and asset.get("remote"):
            continue
        if favorites is not None and asset["_key"] not in favorites:
            continue
        key = asset["_key"]
        name = names[key] if names is not None else asset["name"].casefold()
        if sizes and not all(size in asset.get("local_variants", ())
                             or size in name for size in sizes):
            continue
        asset_tags = frozenset()
        if tokens or exact_tags:
            asset_tags = tag_cache.get(key) if tag_cache is not None else None
            if asset_tags is None:
                catalog = catalog_for(asset)
                asset_tags = generated_tags.asset_tags(asset, catalog.root if catalog else None, categories_for(asset),
                                                       tags, overrides or {})
                if tag_cache is not None:
                    tag_cache[key] = asset_tags
        if not matches_filters(groups, asset_tags):
            continue
        searchable = asset_tags - excluded_tags
        if (all(token in name or matches_text(token, searchable) for token in tokens)
                and not any(phrase in name for phrase in phrases)
                and not any(fnmatchcase(name, pattern) for pattern in globs)):
            matches.append(asset)
    return matches
