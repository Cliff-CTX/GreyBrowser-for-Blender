"""Generate GreyBrowser tags offline from an explicitly exported sample."""

from pathlib import Path
import re

from . import tag_contract


FAMILY_TERMS = {
    "brick": r"bricks?",
    "concrete": r"concrete|cement",
    "plaster": r"plaster|drywall|stucco",
    "asphalt": r"asphalt|tarmac|bitumen",
    "soil": r"soil|dirt|mud|topsoil",
    "gravel": r"gravel",
    "metal": r"metal|alumin(?:um|ium)|steel|brass|copper|iron|bronze|chrome",
    "plastic": r"plastic|polystyrene|polypropylene|pvc",
    "rubber": r"rubber",
    "leather": r"leather|suede",
    "fabric": r"fabric|cloth|cotton|linen|denim|wool|gingham",
    "ceramic": r"ceramic|porcelain|terracotta|fired clay|clay roof tiles?",
    "glass": r"glass|aluminosilicate",
    "paper": r"paper|cardstock|cardboard",
    "wood": r"wood|veneer|parquet|oak|walnut|rosewood|plywood|pine",
    "stone": r"stone|rock|marble|limestone|granite|travertine|slate|flagstone|basalt",
    "paint": r"paint",
}
ENVIRONMENT_TERMS = {
    "indoor": r"interiors?|indoors?|cafe|pub|bakery|billiard hall|games room|workshop|restaurant|lounge|chapel",
    "outdoor": r"exteriors?|outdoors?|beach|field|forest|meadow|hills?|bridge|putt putt|religious ruins",
    "studio": r"studio lighting|photo studio|controlled studio|product studio",
}
FINISH_TERMS = {
    "matte": r"matt(?:e)?",
    "glossy": r"glossy?|high gloss|shiny",
    "polished": r"polished",
}
TIME_TERMS = {
    "day": r"day(?:time|light)?|morning|noon|midday|afternoon",
    "sunset": r"sunset|sundown",
    "night": r"night(?:time|fall)?|midnight",
}
PATTERN_TERMS = {"patterned": r"patterned|herring ?bone|chevron|basket ?weave|gingham|plaid|tartan|"
                              r"pinstripes?|striped|mosaic tiles?|checkerboard|checkered"}
TEXTURE_TERMS = {"surface-imperfection": r"surface imperfections?|surface defects?",
                 "gobo": r"gobos?"}
SHARED_ASSETS = {
    "material": ("materials:", "quixel:quixel:", "polyhaven_materials:polyhaven:", "pbr:"),
    "hdri": ("hdris:", "lightmaps:", "polyhaven_hdris:polyhaven:",
             "pbr_hdris:", "pbr_light_maps:"),
    "texture": ("textures:", "pbr_textures:"),
}
COLOR_WORDS = re.compile(r"\b(?:" + "|".join((*tag_contract.GROUPS["color"], "grey")) + r")\b")
COLOR_SPECIES = re.compile(r"\b(?:black walnut|(?:red|white) (?:oak|cedar)|(?:white|yellow) pine|blue spruce)\b")


def normalized(value):
    if isinstance(value, (tuple, list)):
        value = " / ".join(str(part) for part in value)
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(value or ""))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


_PATTERNS = {terms: re.compile(rf"\b(?:{terms})\b")
             for vocabulary in (FAMILY_TERMS, ENVIRONMENT_TERMS, FINISH_TERMS,
                                TIME_TERMS, PATTERN_TERMS, TEXTURE_TERMS)
             for terms in vocabulary.values()}


def matches(text, vocabulary):
    if not text:
        return {}
    return {tag: match.group() for tag, terms in vocabulary.items()
            if (match := _PATTERNS[terms].search(text))}


def explicit_tag(fields, field_names, vocabulary):
    for field in field_names:
        found = matches(fields[field], vocabulary)
        if found:
            if len(found) == 1:
                tag, term = next(iter(found.items()))
                return {tag: {"field": field, "match": term}}
            break
    return {}


def family_matches(text, *, named=False):
    found = matches(text, FAMILY_TERMS)
    if len(found) > 1:
        found.pop("paint", None)
    if {"leather", "paper"} <= found.keys() and "leather paper" in text:
        return {"paper": "leather paper"}
    if "plastic" in found and ("3 d printed" in text or "3d printed" in text):
        return {"plastic": "3D printed plastic"}
    if named and "asphalt concrete" in text:
        return {"asphalt": "asphalt concrete"}
    if named and "ceramic mud" in text:
        found.pop("soil", None)
    return found


def classify(asset):
    """Return proposed tags and the evidence field for each one."""
    sidecar = asset.get("sidecar_metadata") or {}
    path = asset.get("relative_path") or ""
    if isinstance(path, (tuple, list)):
        path = "/".join(path)
    path = path.replace("\\", "/")
    filename = Path(path).stem
    name = normalized(asset.get("name"))
    categories = normalized(asset.get("categories"))
    fields = {
        "categories": categories,
        "sidecar": normalized([sidecar[key] for key in ("category", "subtype") if sidecar.get(key)]),
        "name": name,
        "filename": normalized(asset.get("filename") or filename),
        "time_of_day": normalized((asset.get("attributes") or {}).get("time_of_day")),
        "library_path": normalized(path.rpartition("/")[0]),
        "tags": normalized(asset.get("tags") or sidecar.get("tags")),
    }
    kind = asset["kind"]
    if kind == "hdri":
        if asset.get("catalog_area_light", "area light maps" in categories):
            return {"area-light": {"field": "catalog_area_light", "match": True}}
        vocabulary = ENVIRONMENT_TERMS
    elif kind == "material":
        vocabulary = FAMILY_TERMS
    else:
        return explicit_tag(fields, ("name", "filename", "categories", "sidecar", "tags"), TEXTURE_TERMS)

    labels = {}
    if kind == "material":
        for field in ("name", "filename"):
            for term in COLOR_WORDS.findall(COLOR_SPECIES.sub(" ", fields[field])):
                labels.setdefault("gray" if term == "grey" else term, {"field": field, "match": term})
            if labels:
                break
        labels.update(explicit_tag(fields, ("name", "filename", "sidecar", "categories"), FINISH_TERMS))
        labels.update(explicit_tag(fields, ("name", "filename", "categories"), PATTERN_TERMS))
        if re.search(r"\bgravel (?:on|and|with) soil\b", name):
            labels.update({tag: {"field": "name", "match": tag} for tag in ("gravel", "soil")})
            return labels

    for field in ("categories", "sidecar", "name", "filename", "library_path", "tags"):
        text = fields[field]
        found = (family_matches(text, named=field in {"name", "filename"})
                 if kind == "material" else matches(text, vocabulary))
        if kind == "hdri" and not found and field in {"name", "filename"} and re.search(r"\bstudio\b", text):
            found = {"studio": "studio"}
        if kind == "material" and len(found) > 1 and {"plaster", "asphalt", "soil", "gravel"}.intersection(found):
            for clue in ("name", "filename", "library_path"):
                terms = family_matches(fields[clue], named=clue != "library_path")
                narrowed = {tag: term for tag, term in terms.items() if tag in found}
                if len(narrowed) == 1:
                    field, found = clue, narrowed
                    break
        if len(found) == 1:
            tag, term = next(iter(found.items()))
            labels[tag] = {"field": field, "match": term}
            break
        if found:
            break
    if kind == "hdri" and "studio" not in labels:
        fields_for_time = ("time_of_day",) if fields["time_of_day"] else ("name", "filename")
        labels.update(explicit_tag(fields, fields_for_time, TIME_TERMS))
    return labels
