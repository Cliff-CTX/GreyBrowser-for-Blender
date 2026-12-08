"""GreyBrowser's shared tag vocabulary and matching rules. Ship with both kits."""

import json
import re


GROUPS = {
    "environment": ("indoor", "outdoor", "studio"),
    "time_of_day": ("day", "sunset", "night"),
    "material": ("wood", "stone", "concrete", "metal", "glass", "plastic", "fabric", "ceramic", "paper",
                 "leather", "rubber", "paint", "brick", "plaster", "asphalt", "soil", "gravel"),
    "finish": ("matte", "glossy", "polished"),
    "color": ("black", "white", "gray", "red", "orange", "yellow", "green", "blue", "purple", "pink", "brown",
              "beige", "amber"),
    "condition": ("clean", "weathered", "damaged"),
    "pattern": ("patterned", "plain"),
    "texture": ("surface-imperfection", "gobo", "area-light"),
}
GROUP_FOR = {tag: group for group, values in GROUPS.items() for tag in values}
LABELS = {tag: tag.replace("-", " ").capitalize() for tag in GROUP_FOR}
INDEX_FORMAT = "GreyBrowser generated tags 1"
INPUT_FORMAT = "GreyBrowser tagging sample 1"
TAG_TERM = r"tag:[a-z][a-z-]*"
TAG_TOKEN = re.compile(TAG_TERM)


def group_filters(tags):
    """Match any selected tag within a group and every selected group."""
    groups = {}
    for tag in tags:
        groups.setdefault(GROUP_FOR.get(tag, (tag,)), set()).add(tag)
    return tuple(groups.values())


def matches_filters(groups, tags):
    return all(not group.isdisjoint(tags) for group in groups)


def matches_text(word, tags):
    return any(word in tag or word in LABELS[tag].casefold() for tag in tags if tag in LABELS)


def read_index(path):
    with path.open(encoding="utf-8-sig") as stream:
        document = json.load(stream)
    if not isinstance(document, dict) or document.get("format") != INDEX_FORMAT:
        raise ValueError("This file is not a GreyBrowser generated tag index.")
    assets = document.get("assets")
    if not isinstance(assets, dict):
        raise ValueError("The generated tag index is missing its assets.")
    result = {}
    for key, tags in assets.items():
        if not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in GROUP_FOR for tag in tags):
            raise ValueError(f"The generated tag index has invalid tags for {key}.")
        result[key] = tuple(dict.fromkeys(tags))
    return result


def portable_key(key):
    section, _, identifier = key.partition(":")
    if section == "quixel" and identifier.startswith("quixel:") and identifier[7:]:
        return key
    if section in {"polyhaven_materials", "polyhaven_hdris"} and identifier.startswith("polyhaven:") and identifier[10:]:
        return key
    return None
