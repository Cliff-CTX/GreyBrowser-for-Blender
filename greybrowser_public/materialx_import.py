"""Import one Standard Surface or OpenPBR material from a local .mtlx document."""

import hashlib
import math
from pathlib import Path
from xml.etree import ElementTree as ET

import bpy
from bpy.props import EnumProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from . import asset_actions, asset_records, local_sources, octane_shader, shader

MAX_DOCUMENT = 8 * 1024 * 1024
COLOR_ROLES = shader.COLOR_MAPS
SRGB = {"srgb", "srgb_texture"}
LINEAR = {"", "none", "lin_rec709", "linear", "data", "raw"}
STANDARD = {**shader.STANDARD, "base": "Base Weight", "specular": "Specular IOR Level"}
OPENPBR = {**shader.OPEN_PBR, "base_weight": "Base Weight", "specular_weight": "Specular IOR Level"}
SURFACES = {
    "standard_surface": ("standard_surface", "STANDARD", STANDARD, .2),
    "open_pbr_surface": ("openpbr_surface", "OPENPBR", OPENPBR, .3),
}
SCALAR_ONLY = {"Base Weight", "Specular IOR Level", "Subsurface Radius", "Subsurface Scale"}


class DocumentBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("MaterialX document types and entity declarations are unsupported")


def colorspace(element, *parents):
    return next((node.attrib["colorspace"].strip().casefold() for node in (element, *parents)
                 if "colorspace" in node.attrib), "")


def literal(entry, role, space):
    kind, text = entry.get("type"), entry.get("value", "")
    if kind in {"float", "integer"} and role not in COLOR_ROLES and role != "Subsurface Radius":
        value = float(text)
        if math.isfinite(value) and (kind != "integer" or value.is_integer()):
            return value
    elif kind in {"color3", "vector3"} and (role in COLOR_ROLES or role in {"Alpha", "Subsurface Radius"}):
        values = tuple(float(part) for part in text.split(","))
        if len(values) == 3 and all(math.isfinite(part) for part in values):
            if role == "Alpha":
                if values[0] == values[1] == values[2]:
                    return values[0]
                raise ValueError("Colored opacity cannot be represented by one alpha value")
            return tuple(srgb_to_linear(value) for value in values) if space in SRGB else values
    raise ValueError(f"Unsupported or invalid {kind} value")


def srgb_to_linear(value):
    return value / 12.92 if value <= .04045 else ((value + .055) / 1.055)**2.4


def direct_image(node, input_type, role, doc, directory):
    if node is None or node.tag != "image" or len(node) != 1:
        raise ValueError("Expected a direct Image node with a literal filename")
    file = node[0]
    if (file.tag != "input" or file.get("name") != "file" or file.get("type") != "filename"
            or not file.get("value") or set(file.attrib) - {"name", "type", "value", "colorspace"}):
        raise ValueError("Expected a direct Image node with a literal filename")
    color = role in COLOR_ROLES
    if node.get("type") != ("color3" if color else "float"):
        raise ValueError("Expected a color3 image" if color else "Expected a float image")
    if node.get("type") != input_type:
        raise ValueError("The image output type must match the surface input")
    space = colorspace(file, node, doc)
    if space not in (LINEAR | SRGB if color else LINEAR):
        raise ValueError(f"Unsupported image color space {space}")
    parts = (doc.get("fileprefix", ""), node.get("fileprefix", ""), file.get("value"))
    if any("://" in part or part.startswith(("//", "\\\\")) or any(char in part for char in "<>") for part in parts):
        raise ValueError("Choose local image files with literal filenames")
    image = directory.joinpath(*parts).resolve()
    if image.suffix.casefold() not in local_sources.IMAGE_TYPES:
        raise ValueError(f"Unsupported image format for {image.name}")
    if not image.is_file():
        raise FileNotFoundError(f"Missing image {image.name}")
    if not color:
        treatment = "data"
    else:
        treatment = ("srgb" if space in SRGB else "linear" if space or image.suffix.lower() in {".hdr", ".exr"}
                     else "srgb")
    return image, treatment


def read(path, renderer):
    path = Path(path).resolve()
    if path.suffix.casefold() != ".mtlx":
        raise ValueError("Choose a .mtlx file")
    with path.open("rb") as stream:
        content = stream.read(MAX_DOCUMENT + 1)
    if len(content) > MAX_DOCUMENT:
        raise ValueError("MaterialX documents up to 8 MiB are supported")
    try:
        doc = ET.fromstring(content, parser=ET.XMLParser(target=DocumentBuilder()))
    except ET.ParseError as error:
        raise ValueError(f"Invalid MaterialX XML: {error}") from error
    if doc.tag != "materialx" or any(node.tag.endswith("}include") for node in doc.iter()):
        raise ValueError("Choose a self-contained MaterialX document")
    named = {}
    for node in doc:
        if name := node.get("name"):
            if name in named:
                raise ValueError(f"Duplicate MaterialX node name: {name}")
            named[name] = node
    materials = doc.findall("surfacematerial")
    if len(materials) != 1 or len(materials[0]) != 1:
        raise ValueError("Expected one surface material with one surface shader")
    binding = materials[0][0]
    surface = named.get(binding.get("nodename"))
    if (binding.tag != "input" or binding.get("name") != "surfaceshader" or
            set(binding.attrib) - {"name", "type", "nodename"} or
            surface is None or surface.tag not in SURFACES or surface.get("type") != "surfaceshader"):
        raise ValueError("Expected a direct Standard Surface or OpenPBR shader binding")
    default_definition = f"ND_{surface.tag}_surfaceshader"
    if (surface.get("nodedef") not in {None, default_definition} or default_definition in named
            or surface.get("version")):
        raise ValueError("Custom shader definitions and version overrides are unsupported")
    model, octane_model, fields, roughness = SURFACES[surface.tag]
    values, maps, spaces, errors = {}, {}, {}, []
    seen = set()
    for entry in surface:
        key = entry.get("name", "(unnamed)")
        try:
            if entry.tag != "input" or key in seen or key not in fields:
                raise ValueError("Unsupported or duplicate surface input")
            seen.add(key)
            role = fields[key]
            if set(entry.attrib) - {"name", "type", "value", "nodename", "colorspace"}:
                raise ValueError("Unsupported connection or unit override")
            if "nodename" in entry.attrib:
                if role in SCALAR_ONLY or "value" in entry.attrib:
                    raise ValueError("Expected a literal value for this input")
                if renderer == "OCTANE" and role not in octane_shader.native_sockets(octane_model):
                    raise ValueError("This input has no direct Octane image connection")
                maps[role], spaces[role] = direct_image(named.get(entry.get("nodename")), entry.get("type"),
                                                       role, doc, path.parent)
            else:
                space = colorspace(entry, surface, doc) if role in COLOR_ROLES else ""
                if space not in LINEAR | SRGB:
                    raise ValueError(f"Unsupported literal color space {space}")
                value = literal(entry, role, space)
                if renderer == "CYCLES" and role == "Base Weight" and value != 1:
                    raise ValueError("This base weight has no direct Principled input")
                if renderer == "OCTANE" and role == "Anisotropic Rotation" and octane_model == "OPENPBR":
                    raise ValueError("Octane OpenPBR needs a tangent input for rotation")
                values[key] = value
        except (ValueError, OSError, OverflowError) as error:
            errors.append(f"{key} — {error}")
    if errors:
        raise ValueError("\n".join(errors))
    if not values and not maps:
        raise ValueError("The surface has no authored inputs")
    values.setdefault("base_color", (.8, .8, .8))
    values.setdefault("base" if octane_model == "STANDARD" else "base_weight", 1)
    values.setdefault("specular_roughness", roughness)
    if "Emission Color" in maps and "Emission Strength" not in maps:
        values.setdefault("emission" if octane_model == "STANDARD" else "emission_luminance", 0)
    digest = hashlib.sha256(content).hexdigest()
    asset = {"id": f"materialx:{path.name}:{digest}", "_source": "MATERIALX", "section": "materials",
             "name": materials[0].get("name") or path.stem, "meta": {"params": {model: values}}}
    return asset, asset_records.AssetFiles(path.parent, [], maps, spaces=spaces), octane_model


class GREYBROWSER_OT_ImportMaterialX(bpy.types.Operator, ImportHelper):
    bl_idname = "greybrowser.import_materialx"
    bl_label = "Import MaterialX…"
    bl_description = "Import a Standard Surface or OpenPBR .mtlx material into editable shader nodes"
    bl_options = {"UNDO"}

    filename_ext = ".mtlx"
    filter_glob: StringProperty(default="*.mtlx", options={"HIDDEN"})
    mode: EnumProperty(name="Import Action", items=(
        ("APPLY", "Apply", "Assign to the active object or selected mesh faces"),
        ("ADD", "Add Material", "Keep a material in the file for later assignment"),
    ), default="APPLY")

    def invoke(self, context, event):
        if not context.object or not hasattr(context.object.data, "materials"):
            self.mode = "ADD"
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        from . import material_renderer

        renderer = material_renderer(context)
        try:
            asset, files, model = read(self.filepath, renderer)
            actual = asset_actions.import_asset(context, files.folder, asset, files, self.mode, "UV", renderer, model,
                                                use_browser_mapping=False)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, OverflowError) as error:
            for message in str(error).splitlines():
                self.report({"ERROR"}, message)
            return {"CANCELLED"}
        shader_name = octane_shader.MODELS[actual][0] if actual else "Principled BSDF"
        self.report({"INFO"}, f"{asset['name']} · {shader_name}")
        return {"FINISHED"}


def draw_import_menu(menu, _context):
    menu.layout.operator(GREYBROWSER_OT_ImportMaterialX.bl_idname, text="MaterialX (.mtlx)")
