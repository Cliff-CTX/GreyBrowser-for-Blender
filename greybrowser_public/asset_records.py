"""Shared catalog identity, search, and file resolution for browser assets."""

from concurrent.futures import Future
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import lru_cache
import json
from pathlib import Path
from time import monotonic

from . import generated_tags, library, local_sources
from .local_sources import custom_image_key
from .tag_contract import LABELS, group_filters, matches_filters, matches_text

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


def resolve_files(catalog, asset, resolution, *, for_import=False, source_maps=False):
    root = catalog.root
    if catalog.source == "QUIXEL":
        folder = local_sources.local_path(root, asset["sidecar"]).parent
        images, maps, channels, spaces, note = local_sources.resolve_bridge(root, asset, resolution, source_maps=source_maps)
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
            # Saved Poly Haven filters may still point at a third-level description.
            parent = parts[:-1]
            if members.get(parent) and members[parent][0].get("_source") == "POLYHAVEN":
                return parent
        except (TypeError, ValueError):
            pass
    return next((path for path in members if "_".join(path).casefold() == category.casefold()), ())


def category_key(path):
    return json.dumps(path, ensure_ascii=False) if path else ""


def category_index(entries, categories_for, source_labels=None):
    members = {}
    for asset in entries:
        paths = categories_for(asset)
        if asset.get("_source") == "POLYHAVEN":
            paths = [path[:2] for path in paths]
        if source_labels:
            source = (source_labels[asset["_source"]],)
            paths = [source + path for path in paths] or [source]
        for prefix in {path[:length] for path in paths for length in range(1, len(path) + 1)}:
            members.setdefault(prefix, []).append(asset)
    return members


def search_chips(query, *, duplicates=False):
    _, tags, sizes = generated_tags.filter_terms(query)
    labels = {size: size.upper() for size in sizes}
    labels.update({f"tag:{tag}": generated_tags.TAG_LABELS.get(tag, tag.replace("-", " ").capitalize()) for tag in tags})
    if duplicates:
        labels["dupe"] = "Duplicates"
    return [(token, labels[token]) for token in dict.fromkeys(query.casefold().split()) if token in labels]


def remove_search_chip(query, token):
    return " ".join(word for word in query.split() if word.casefold() != token)


def duplicate_query(section, query):
    return section == "materials" and "dupe" in query.casefold().split()


def visible_keys(keys, replacements):
    if not replacements:
        return keys
    return {key for key in keys if replacements.get(key) not in keys}


class CatalogSearch:
    def __init__(self, categories_for, catalog_for):
        self.categories_for = categories_for
        self.catalog_for = catalog_for
        self.set_tags({}, set())
        self.replace([], None, {})

    def set_tags(self, tags, excluded, overrides=None):
        if tags is not getattr(self, "tags", None) or overrides != getattr(self, "overrides", None):
            self.asset_tags = {}
            self.warmed = {}
        self.tags, self.excluded = tags, excluded
        self.overrides = overrides
        self.filtered.cache_clear()

    def replace(self, entries, labels, replacements):
        self.entries, self.labels, self.replacements = entries, labels, replacements
        self.names = {asset["_key"]: asset["name"].casefold() for asset in entries}
        self.descriptions = {
            asset["_key"]: " ".join(part for path in self.categories_for(asset) for part in path).casefold()
            for asset in entries if asset.get("_source") == "POLYHAVEN"}
        self.asset_tags.clear()
        self.warmed.clear()
        self.duplicates = replacements.keys() | set(replacements.values())
        self.section.cache_clear()
        self.filtered.cache_clear()

    @lru_cache(maxsize=4)
    def section(self, section):
        entries = [asset for asset in self.entries if asset["section"] == section]
        return entries, category_index(entries, self.categories_for, self.labels)

    def tags_for(self, asset):
        key = asset["_key"]
        if key not in self.asset_tags:
            catalog = self.catalog_for(asset) if self.tags or self.overrides else None
            self.asset_tags[key] = generated_tags.asset_tags(
                asset, catalog.root if catalog else None, self.categories_for(asset), self.tags, self.overrides or {})
        return self.asset_tags[key]

    def warm_tags(self, section, budget=.002):
        """Bound indexing to a short main-thread slice while the grid is open."""
        entries, _ = self.section(section)
        stop = monotonic() + budget
        index = self.warmed.get(section, 0)
        while index < len(entries):
            self.tags_for(entries[index])
            index += 1
            if monotonic() >= stop:
                break
        self.warmed[section] = index
        return index < len(entries)

    @lru_cache(maxsize=8)
    def filtered(self, section, category, query, hide_rules="", favorite_ids=None, local_only=False,
                 include_replaced=False):
        entries, members = self.section(section)
        path = category_path(category, members)
        duplicate_search = self.labels is not None and duplicate_query(section, query)
        if duplicate_search:
            query = " ".join(term for term in query.split() if term.casefold() != "dupe")
        matches = self.search(members[path] if path else entries, query, hide_rules, favorite_ids, local_only)
        if duplicate_search:
            return [asset for asset in matches if asset["_key"] in self.duplicates]
        if include_replaced or not self.replacements:
            return matches
        visible = visible_keys({asset["_key"] for asset in matches}, self.replacements)
        return [asset for asset in matches if asset["_key"] in visible]

    def search(self, entries, query, hide_rules, favorites, local_only):
        tokens, exact_tags, sizes = generated_tags.filter_terms(query)
        groups = group_filters(exact_tags)
        # Match each text token against the small vocabulary once per query.
        candidates = [(token, {tag for tag in LABELS if tag not in self.excluded and matches_text(token, (tag,))})
                      for token in tokens]
        rules = [line.strip() for line in hide_rules.casefold().replace(",", "\n").splitlines() if line.strip()]
        phrases = [rule for rule in rules if "*" not in rule and "?" not in rule]
        globs = [rule for rule in rules if "*" in rule or "?" in rule]
        matches = []
        for asset in entries:
            if local_only and asset.get("remote"):
                continue
            key = asset["_key"]
            if favorites is not None and key not in favorites:
                continue
            name = self.names[key]
            if sizes and not all(size in asset.get("local_variants", ())
                                 or size in name for size in sizes):
                continue
            if phrases and any(phrase in name for phrase in phrases):
                continue
            if globs and any(fnmatchcase(name, pattern) for pattern in globs):
                continue
            if groups and not matches_filters(groups, self.tags_for(asset)):
                continue
            description = self.descriptions.get(key, "")
            for token, possible in candidates:
                if token in name or token in description:
                    continue
                if not possible or possible.isdisjoint(self.tags_for(asset)):
                    break
            else:
                matches.append(asset)
        return matches
