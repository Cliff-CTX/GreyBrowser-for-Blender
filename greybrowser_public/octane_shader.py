"""Build native Octane Universal materials using GreyBrowser's resolved asset maps."""

from math import degrees, log, radians, sqrt

import bpy

from . import shader, world_edit
from .control_binding import ChoiceControl, Control, VectorControl

SOCKETS = {
    "Base Color": "Albedo", "Metallic": "Metallic", "Roughness": "Roughness",
    "IOR": "Dielectric IOR", "Alpha": "Opacity", "Normal": "Normal", "Bump": "Bump",
    "Coat Normal": "Coating normal", "Coat Weight": "Coating", "Coat IOR": "Coating IOR",
    "Coat Roughness": "Coating roughness", "Transmission Weight": "Transmission",
    "Specular IOR Level": "Specular", "Anisotropic": "Anisotropy",
    "Anisotropic Rotation": "Rotation", "Sheen Weight": "Sheen", "Sheen Roughness": "Sheen roughness",
    "Height": "Displacement",
}
MODELS = {
    "UNIVERSAL": ("Universal", "OctaneUniversalMaterial"),
    "STANDARD": ("Standard Surface", "OctaneStandardSurfaceMaterial"),
    "OPENPBR": ("OpenPBR", "OctaneOpenPBRSurfaceMaterial"),
}
MODEL_ITEMS = (
    ("UNIVERSAL", "Universal", "Use Octane Universal"),
    ("SOURCE", "Match Source", "Use the material model in the source metadata where supported"),
    ("STANDARD", "Standard Surface", "Use Octane Standard Surface"),
    ("OPENPBR", "OpenPBR", "Use Octane OpenPBR"),
)
NATIVE_SOCKETS = {
    "Base Color": "Base color", "Metallic": "Metalness", "Roughness": "Specular roughness",
    "IOR": "Specular IOR", "Alpha": "Opacity", "Normal": "Normal", "Bump": "Bump",
    "Coat Normal": "Coating normal", "Coat Weight": "Coating weight", "Coat IOR": "Coating IOR",
    "Coat Roughness": "Coating roughness", "Coat Tint": "Coating color",
    "Transmission Weight": "Transmission weight", "Specular IOR Level": "Specular weight",
    "Specular Tint": "Specular color", "Anisotropic": "Specular anisotropy",
    "Anisotropic Rotation": "Specular rotation", "Height": "Displacement",
    "Subsurface Weight": "Subsurface weight", "Subsurface Scale": "Subsurface scale",
    "Subsurface Radius": "Subsurface radius", "Emission Color": "Emission color",
}
NATIVE_PARAMETERS = {
    "base": "Base weight", "base_weight": "Base weight", "diffuse_roughness": "Diffuse roughness",
    "base_diffuse_roughness": "Diffuse roughness", "specular": "Specular weight",
    "specular_weight": "Specular weight", "transmission_color": "Transmission color",
    "transmission_depth": "Transmission depth", "transmission_scatter": "Scatter",
    "transmission_scatter_anisotropy": "Scatter anisotropy", "transmission_extra_roughness": "Extra roughness",
    "transmission_dispersion_scale": "Dispersion Scale", "caustics": "Allow caustics",
    "dielectric_priority": "Dielectric priority", "thin_walled": "Thin wall", "geometry_thin_walled": "Thin wall",
    "subsurface_color": "Subsurface color", "subsurface_anisotropy": "Subsurface anisotropy",
    "subsurface_radius": "Subsurface radius", "subsurface_radius_scale": "Subsurface scale",
    "coat_anisotropy": "Coating anisotropy", "coat_rotation": "Coating rotation", "coat_darkening": "Coat darkening",
}
SCATTER_LIMIT = 0.01
EMISSION_ROLES = {"Emission Color", "Emission Strength"}
EXTRA_MAP_ROLES = {
    "puzzlematte": "Puzzle Matte", "scatteringdistance": "Subsurface Distance",
    "scatteringcolor": "Subsurface Color", "normal-wrinkle": "Wrinkle Normal",
}
SUBSURFACE_MAPS = {"Subsurface Weight", "Subsurface Scale", "Subsurface Distance", "Subsurface Color"}
VECTOR_MAPS = shader.COLOR_MAPS | {"Normal", "Coat Normal", "Puzzle Matte", "Wrinkle Normal"}
WRINKLE_ROLES = {"Normal", "Wrinkle Normal"}
WRINKLE_TAG = "greybrowser_octane_wrinkle"
PATTERN_DEFAULTS = {
    "baseColor": (0.694, 0.694, 0.694),
    "layer1Color": (0, 0.078, 0.133),
    "layer2Color": (0.509, 0.392, 0.246),
    "layer3Color": (1, 0.15, 0.102),
}
IMAGE_NODES = {"OctaneRGBImage", "OctaneGreyscaleImage"}
MAP_ROW_HEIGHT = 410
TEXTURE_DISPLACEMENT = "OctaneTextureDisplacement"
VERTEX_DISPLACEMENT = "OctaneVertexDisplacement"
DISPLACEMENT_NODES = {TEXTURE_DISPLACEMENT, VERTEX_DISPLACEMENT}
ADDITIONAL_PROJECTIONS = (
    ("CUBIC", "Cubic", "Box projection on the object's axes"),
    ("PLANAR", "Planar", "Project on a plane in object space"),
    ("CYLINDRICAL", "Cylindrical", "Wrap around a cylinder in object space"),
    ("SPHERICAL", "Spherical", "Wrap around a sphere in object space"),
)
PROJECTION_NODES = {
    "CUBIC": "OctaneBox", "PLANAR": "OctaneXYZToUVW",
    "CYLINDRICAL": "OctaneCylindrical", "SPHERICAL": "OctaneSpherical",
}
TRIPLANAR = {"OBJECT", "SHARED"}
WRINKLE_PROJECTIONS = {"UV"} | TRIPLANAR
BORDERS = (
    ("KEEP", "Keep Current", ""), ("REPEAT", "Wrap Around", ""),
    ("MIRROR", "Mirror", ""), ("EXTEND", "Clamp Value", ""),
    ("BLACK", "Black Color", ""), ("WHITE", "White Color", ""),
)
BORDER_VALUES = {
    "REPEAT": "Wrap around", "MIRROR": "Mirror", "EXTEND": "Clamp value",
    "BLACK": "Black color", "WHITE": "White color",
}


def size_mapping(tree, *, allow_driven=False):
    transforms = [node for node in tree.nodes if node.bl_idname == "Octane3DTransformation"
                  and node.label == "Texture Size" and node.parent and node.parent.type == "FRAME"
                  and node.outputs[0].is_linked and (allow_driven or not transform_control(node, "Scale").driven)]
    return transforms[0] if len(transforms) == 1 else None


def transform_control(mapping, field):
    if field == "Rotation":
        return VectorControl(mapping.inputs[field], decode_component=radians, encode_component=degrees)
    return VectorControl(mapping.inputs["Translation" if field == "Location" else field])


def mapping_images(mapping):
    return [edge.to_node for edge in mapping.outputs[0].links
            if edge.to_node.bl_idname in IMAGE_NODES and edge.to_node.parent == mapping.parent
            and edge.to_socket.name == "UV transform"]


def mapping_border_controls(mapping, axis):
    return [ChoiceControl(image.inputs[f"Border mode ({axis})"], "default_value")
            for image in mapping_images(mapping)]


def set_image(node, bitmap):
    node.image = bitmap
    node.inputs["Legacy gamma"].default_value = 2.2 if bitmap.colorspace_settings.name == "sRGB" else 1


def axis_textures(blend):
    return [socket for socket in blend.inputs if socket.name.endswith("axis texture")]


def triplanar_routes(image):
    return {edge.to_node for edge in image.outputs[0].links
            if edge.to_node.bl_idname == "OctaneTriplanarMap" and edge.to_node.parent == image.parent}


def projection_mode(mapping):
    modes = set()
    for image in mapping_images(mapping):
        source = image.inputs["Projection"].links
        if not source or source[0].from_node.bl_idname == "OctaneMeshUVProjection":
            modes.add("UV")
            continue
        kind = source[0].from_node.bl_idname
        direct = next((mode for mode, node in PROJECTION_NODES.items() if node == kind), None)
        if direct:
            modes.add(direct)
            continue
        blends = triplanar_routes(image)
        if source[0].from_node.bl_idname != "OctaneTriplanar" or len(blends) != 1:
            return None
        blend = next(iter(blends))
        mode = blend.inputs["Coordinate space"].default_value
        modes.add("SHARED" if mode == "World space" else "OBJECT")
    return next(iter(modes)) if len(modes) == 1 else None


def projection_plan(mapping, destination):
    images = mapping_images(mapping)
    mode = projection_mode(mapping)
    if not mode or len(images) != len(mapping.outputs[0].links):
        raise ValueError("Projection needs an intact GreyBrowser Octane mapping frame")
    for image in images:
        source = image.inputs["Projection"].links
        if source and (mode == "UV" or source[0].from_node.parent != mapping.parent):
            raise ValueError("Projection uses a custom projection node")
        if source and mode in PROJECTION_NODES:
            node = source[0].from_node
            if (node.inputs["Coordinate space"].default_value != "Object space"
                    or any(socket.is_linked for socket in node.inputs)):
                raise ValueError("Projection uses customized projection settings")
        for blend in triplanar_routes(image):
            sockets = axis_textures(blend)
            if (not all(socket.is_linked and socket.links[0].from_node == image for socket in sockets)
                    or any(edge.to_node != blend or edge.to_socket not in sockets for edge in image.outputs[0].links)
                    or any(socket.is_linked for socket in blend.inputs if socket not in sockets)):
                raise ValueError("Projection would affect custom triplanar wiring")
    height_sources = {source for image in images for source in (image, *triplanar_routes(image))}
    for node in displacement_nodes(mapping):
        if node.bl_idname == displacement_type(destination):
            continue
        texture = node.inputs["Texture"].links
        outputs = list(node.outputs[0].links)
        if (len(texture) != 1 or texture[0].from_node not in height_sources or len(outputs) != 1
                or outputs[0].to_node.bl_idname not in {node_type for _, node_type in MODELS.values()}
                or outputs[0].to_node.parent != mapping.parent or outputs[0].to_socket.name != "Displacement"
                or any(socket.is_linked for socket in node.inputs if socket.name != "Texture")
                or (node.bl_idname == VERTEX_DISPLACEMENT and node.inputs["Map type"].default_value != "Height")):
            raise ValueError("Projection would affect custom Octane displacement wiring")
    return images, mode


def displacement_type(mapping):
    return TEXTURE_DISPLACEMENT if mapping == "UV" else VERTEX_DISPLACEMENT


def mapping_scalar_controls(mapping, field):
    if field == "Blend":
        return [Control(route.inputs["Blend angle"], factor=90)
                for image in mapping_images(mapping) for route in triplanar_routes(image)]
    return [Control(node.inputs["Height"], factor=.001) for node in displacement_nodes(mapping)]


def displacement_nodes(mapping):
    return [node for node in mapping.id_data.nodes if node.parent == mapping.parent
            and node.bl_idname in DISPLACEMENT_NODES and node.outputs[0].is_linked]


def switch_displacement(mapping, destination):
    tree = mapping.id_data
    kind = displacement_type(destination)
    for node in displacement_nodes(mapping):
        if node.bl_idname == kind:
            continue
        texture_link = node.inputs["Texture"].links[0]
        texture = texture_link.from_socket
        surface = node.outputs[0].links[0].to_socket
        alternate_name = node.get("greybrowser_alternate_displacement", "")
        alternate = tree.nodes.get(alternate_name)
        if (not alternate or alternate.bl_idname != kind or alternate.parent != node.parent
                or any(socket.is_linked for socket in (*alternate.inputs, *alternate.outputs))):
            alternate = tree.nodes.new(kind)
            alternate.parent = node.parent
            alternate.location = node.location
            alternate.label = "Height"
            if kind == VERTEX_DISPLACEMENT:
                alternate.inputs["Subdivision level"].default_value = 3
        for field in ("Height", "Mid level"):
            alternate.inputs[field].default_value = node.inputs[field].default_value
        node["greybrowser_alternate_displacement"] = alternate.name
        alternate["greybrowser_alternate_displacement"] = node.name
        node.hide = True
        alternate.hide = False
        tree.links.remove(texture_link)
        tree.links.new(texture, alternate.inputs["Texture"])
        tree.links.new(alternate.outputs[0], surface)


def set_triplanar(blend, image, mode, angle):
    blend.inputs["Coordinate space"].default_value = "World space" if mode == "SHARED" else "Object space"
    blend.inputs["Blend angle"].default_value = angle
    for socket in axis_textures(blend):
        blend.id_data.links.new(image.outputs[0], socket)


def new_triplanar(tree, image, mode, angle):
    blend = tree.nodes.new("OctaneTriplanarMap")
    blend.parent = image.parent
    blend.location = (image.location.x + 240, image.location.y)
    blend.label = f"{image.label or 'Texture'} Triplanar"
    blend.hide = True
    set_triplanar(blend, image, mode, angle)
    return blend


def new_projection(tree, mapping, mode):
    if mode == "UV":
        return None
    kind = "OctaneTriplanar" if mode in TRIPLANAR else PROJECTION_NODES[mode]
    projection = tree.nodes.new(kind)
    projection.parent = mapping.parent
    projection.label = "Texture Projection"
    projection.location = (mapping.location.x, mapping.location.y - 250)
    if mode in PROJECTION_NODES:
        projection.inputs["Coordinate space"].default_value = "Object space"
    return projection


def apply_projection(mapping, destination):
    images, source = projection_plan(mapping, destination)
    tree = mapping.id_data
    old_projections = {edge.from_node for image in images for edge in image.inputs["Projection"].links}
    source_tri, target_tri = source in TRIPLANAR, destination in TRIPLANAR
    projection = None if source_tri and target_tri else new_projection(tree, mapping, destination)
    for image in images:
        if source_tri and target_tri:
            blend = next(iter(triplanar_routes(image)))
            blend.inputs["Coordinate space"].default_value = (
                "World space" if destination == "SHARED" else "Object space")
            continue
        output = image.outputs[0]
        if source_tri:
            blend = next(iter(triplanar_routes(image)))
            image["greybrowser_blend_angle"] = blend.inputs["Blend angle"].default_value
            destinations = [edge.to_socket for edge in blend.outputs[0].links]
            tree.nodes.remove(blend)
        else:
            destinations = [edge.to_socket for edge in output.links]
        for edge in list(image.inputs["Projection"].links):
            tree.links.remove(edge)
        if projection:
            tree.links.new(projection.outputs[0], image.inputs["Projection"])
        if target_tri:
            blend = new_triplanar(tree, image, destination, image.get("greybrowser_blend_angle", 18.0))
            output = blend.outputs[0]
        for socket in destinations:
            tree.links.new(output, socket)
    for node in old_projections:
        if not any(socket.is_linked for socket in node.outputs):
            tree.nodes.remove(node)
    switch_displacement(mapping, destination)
    for node in tree.nodes:
        if (node.parent == mapping.parent and node.bl_idname == "OctaneMixTexture"
                and node.get(WRINKLE_TAG) and not node.inputs["Amount"].is_linked):
            node.inputs["Amount"].default_value = float(destination in WRINKLE_PROJECTIONS)


def rgb(value):
    if isinstance(value, dict):
        keys = "rgb" if all(key in value for key in "rgb") else "xyz"
        value = [value[key] for key in keys]
    return tuple(value[:3]) if isinstance(value, (tuple, list)) else (float(value),) * 3


def medium_color(value):
    channels = rgb(value)
    if isinstance(value, (int, float)):
        return channels
    return tuple(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)


def pattern_palette(asset):
    settings = ((asset.get("meta", {}).get("standardsurface") or {}).get("base") or {}).get("puzzlemattecolors") or {}
    if not settings.get("enabled", True):
        return ()
    # Palette RGB nodes receive scene-linear values directly.
    return tuple(rgb(settings[key]) if settings.get(key) is not None else default
                 for key, default in PATTERN_DEFAULTS.items())


def pattern_texture(add, link, mask, base, palette, y):
    def swatch(index, y):
        color = add("OctaneRGBColor", 460, y, f"Pattern Swatch {index}")
        color.a_value = palette[index]
        return color.outputs[0]

    color = swatch(0, y + 230)
    for index in range(1, 4):
        channel = add("OctaneChannelPicker", 460, y - 440 * index, f"Pattern Mask {index}")
        channel.inputs["Channel"].default_value = str(index)
        link(mask, channel.inputs["Input"])
        mix = add("OctaneMixTexture", 690, y - 440 * index, f"Pattern Layer {index}")
        link(channel.outputs[0], mix.inputs["Amount"])
        link(color, mix.inputs["First texture"])
        link(swatch(index, y - 440 * index - 210), mix.inputs["Second texture"])
        color = mix.outputs[0]
    product = add("OctaneMultiplyTexture", 890, y - 440 * 3, "Pattern × Base Color")
    link(base, product.inputs["Texture 1"])
    link(color, product.inputs["Texture 2"])
    return product.outputs[0]


def wrinkle_texture(add, link, base, detail, projection, y):
    def constant(value, x, y, label):
        node = add("OctaneRGBColor", x, y, label)
        node.a_value = value
        return node.outputs[0]

    def binary(kind, left, right, x, y, label):
        node = add(kind, x, y, label)
        link(left, node.inputs["Texture 1"])
        link(right, node.inputs["Texture 2"])
        return node.outputs[0]

    def weighted_delta(left, right, y, label):
        difference = binary("OctaneSubtractTexture", left, right, 440, y, label)
        clamp = add("OctaneClampTexture", 640, y)
        link(difference, clamp.inputs["Input texture"])
        return binary("OctaneMultiplyTexture", clamp.outputs[0], strength, 840, y, "Scale " + label)

    # Keep the encoded flat normal at zero contribution. Split the signed
    # offset before adding it so the blue channel cannot clip prematurely.
    neutral = constant((0.5, 0.5, 1.0), 240, y, "Flat Normal")
    strength = constant((0.5, 0.5, 0.5), 640, y - 440, "Wrinkle Strength")
    positive = weighted_delta(detail, neutral, y, "Positive Offset")
    negative = weighted_delta(neutral, detail, y - 220, "Negative Offset")
    total = binary("OctaneAddTexture", base, positive, 1040, y, "Add Wrinkle Offset")
    combined = binary("OctaneSubtractTexture", total, negative, 1240, y, "Combined Normal")
    route = add("OctaneMixTexture", 1440, y, "Wrinkle Normal by Projection")
    route[WRINKLE_TAG] = True
    route.inputs["Amount"].default_value = float(projection in WRINKLE_PROJECTIONS)
    link(base, route.inputs["First texture"])
    link(combined, route.inputs["Second texture"])
    return route.outputs[0]


def medium_parameters(asset):
    params = asset.get("meta", {}).get("params") or {}
    source = params.get("openpbr_surface") or params.get("standard_surface") or {}
    scatter = medium_color(source.get("transmission_scatter") or 0)
    return source, scatter


def subsurface_weight(source):
    return source.get("subsurface_weight", source.get("subsurface")) or 0


def subsurface_radius(source):
    radius = rgb(source.get("subsurface_radius", 1))
    scale = rgb(source.get("subsurface_radius_scale", source.get("subsurface_scale", 0.01)))
    return tuple(max(1e-6, r * s) for r, s in zip(radius, scale))


def scattering_medium(add, link, tint, depth, scatter, anisotropy):
    absorption = tuple(-log(min(1, max(1e-6, c))) / depth for c in tint)
    scattering = tuple(max(0, c) / depth for c in scatter)
    density = max(*absorption, *scattering)
    node = add("OctaneScattering", 650, 920, "Transmission Scattering")
    node.inputs["Density"].default_value = density
    node.inputs["Absorption"].default_value = tuple(c / density for c in absorption)
    node.inputs["Scattering"].default_value = tuple(c / density for c in scattering)
    node.inputs["Invert absorption"].default_value = False
    if anisotropy:
        phase = add("OctaneSchlick", 430, 920, "Transmission Phase")
        phase.inputs["Scattering direction"].default_value = anisotropy
        link(phase.outputs[0], node.inputs["Phase"])
    return node


def resolve_model(asset, choice):
    params = asset.get("meta", {}).get("params") or {}
    automatic = choice == "SOURCE"
    if automatic:
        choice = "OPENPBR" if params.get("openpbr_surface") else "STANDARD" if params.get("standard_surface") else "UNIVERSAL"
    if bpy.types.Node.bl_rna_get_subclass_py(MODELS[choice][1]):
        return choice
    if automatic and bpy.types.Node.bl_rna_get_subclass_py(MODELS["UNIVERSAL"][1]):
        return "UNIVERSAL"
    raise ValueError(f"{MODELS[choice][0]} is unavailable in the installed Octane plug-in")


def native_sockets(model):
    layer = "Fuzz" if model == "OPENPBR" else "Sheen"
    sockets = dict(NATIVE_SOCKETS, **{
        "Sheen Weight": f"{layer} weight", "Sheen Tint": f"{layer} color", "Sheen Roughness": f"{layer} roughness",
        "Emission Strength": "Emission luminance" if model == "OPENPBR" else "Emission weight",
    })
    if model == "OPENPBR":
        sockets.pop("Anisotropic Rotation")
    return sockets


def set_native_parameters(surface, asset, maps, model, sockets):
    params = asset.get("meta", {}).get("params") or {}
    authored = {}
    for source, fields in (("standard_surface", shader.STANDARD), ("openpbr_surface", shader.OPEN_PBR)):
        for key, value in (params.get(source) or {}).items():
            role = fields.get(key)
            target = NATIVE_PARAMETERS.get(key) or sockets.get(role)
            if target and role not in maps:
                authored[target] = value
    weight, tint, thin, abbe, _, _ = transmission_parameters(asset)
    source, scatter = medium_parameters(asset)
    if weight > 0 or "Transmission Weight" in maps:
        if thin or max(scatter) <= SCATTER_LIMIT or not (authored.get("Transmission depth") or 0) > 0:
            authored["Transmission depth"] = 0
            authored.pop("Scatter", None)
            authored.pop("Scatter anisotropy", None)
        else:
            authored["Transmission color"] = medium_color(tint)
            authored["Scatter"] = scatter
    if subsurface_weight(source) > 0:
        if source.get("subsurface_color") is not None:
            authored["Subsurface color"] = medium_color(source["subsurface_color"])
        radius = subsurface_radius(source)
        if model == "OPENPBR":
            average = sum(radius) / 3
            authored["Subsurface radius"] = average
            authored["Subsurface scale"] = tuple(value / average for value in radius)
        else:
            authored["Subsurface radius"] = radius
            authored["Subsurface scale"] = 1
    if abbe and abbe > 0:
        authored["Dispersion mode"] = "Abbe number"
        pin = "Dispersion Abbe Number" if model == "OPENPBR" else "Dispersion Coefficient"
        authored[pin] = abbe
        if model == "OPENPBR":
            authored.setdefault("Dispersion Scale", 1)
    for name, value in authored.items():
        socket = surface.inputs.get(name)
        if socket is None or value is None or not hasattr(socket, "default_value"):
            continue
        current = socket.default_value
        if isinstance(current, str):
            if name == "Dispersion mode":
                socket.default_value = value
        elif isinstance(current, bool):
            socket.default_value = bool(value)
        elif isinstance(current, int):
            socket.default_value = int(value)
        elif isinstance(current, float):
            socket.default_value = rgb(value)[0]
        else:
            socket.default_value = rgb(value)
    if model == "OPENPBR":
        surface.inputs["Emission weight"].default_value = 1
    if "Emission Color" in maps and "Emission Strength" not in maps and emission_parameters(asset)[1] is None:
        surface.inputs[sockets["Emission Strength"]].default_value = 1


def transmission_parameters(asset):
    params = asset.get("meta", {}).get("params") or {}
    standard = params.get("standard_surface") or {}
    open_pbr = params.get("openpbr_surface") or {}
    return (
        open_pbr.get("transmission_weight", standard.get("transmission", 0)),
        open_pbr.get("transmission_color", standard.get("transmission_color", 1)),
        open_pbr.get("geometry_thin_walled", standard.get("thin_walled", False)),
        open_pbr.get("transmission_dispersion_abbe_number", standard.get("transmission_dispersion", 0)),
        open_pbr.get("base_weight", standard.get("base", 1)),
        open_pbr.get("caustics", standard.get("caustics")),
    )


def emission_parameters(asset):
    params = asset.get("meta", {}).get("params") or {}
    standard = params.get("standard_surface") or {}
    open_pbr = params.get("openpbr_surface") or {}
    return (open_pbr.get("emission_color", standard.get("emission_color", 1)),
            open_pbr.get("emission_luminance", standard.get("emission")))


def has_mapped_subsurface(asset, maps):
    weight, _, _, _, _, _ = transmission_parameters(asset)
    if weight > 0 or "Transmission Weight" in maps:
        return False
    source, _ = medium_parameters(asset)
    return "Subsurface Weight" in maps or (
        subsurface_weight(source) > 0 and bool(SUBSURFACE_MAPS.intersection(maps)))


def required_material_tags(asset, maps, model="UNIVERSAL"):
    tags = []
    if transmission_parameters(asset)[0] > 0 or "Transmission Weight" in maps:
        tags.append("greybrowser_octane_transmission")
    _, strength = emission_parameters(asset)
    if EMISSION_ROLES.intersection(maps) or (strength is not None and strength > 0):
        tags.append("greybrowser_octane_emission")
    if "Height" in maps:
        tags.append("greybrowser_octane_displacement")
    source, scatter = medium_parameters(asset)
    if subsurface_weight(source) > 0 or max(scatter) > SCATTER_LIMIT:
        tags.append("greybrowser_octane_media")
    if "Puzzle Matte" in maps and "Base Color" in maps and pattern_palette(asset):
        tags.append("greybrowser_octane_pattern")
    if model == "UNIVERSAL" and has_mapped_subsurface(asset, maps):
        tags.append("greybrowser_octane_mapped_subsurface")
    if WRINKLE_ROLES.issubset(maps):
        tags.append(WRINKLE_TAG)
    return tags


def set_universal_parameters(surface, asset, maps, add, link):
    params = asset.get("meta", {}).get("params") or {}
    for model, fields in (("standard_surface", shader.STANDARD), ("openpbr_surface", shader.OPEN_PBR)):
        data = params.get(model) or {}
        for key, role in fields.items():
            value = data.get(key)
            if value is None or role not in SOCKETS or role in maps or role == "Transmission Weight":
                continue
            target = surface.inputs[SOCKETS[role]]
            if role in {"Base Color", "Sheen Weight", "Coat Weight"}:
                target.default_value = rgb(value)
            elif isinstance(value, (int, float)):
                target.default_value = value
            elif role == "Alpha":
                target.default_value = rgb(value)[0]
    weight, tint, thin, abbe, base, caustics = transmission_parameters(asset)
    source, scatter = medium_parameters(asset)
    depth = source.get("transmission_depth") or 0
    if weight > 0 or "Transmission Weight" in maps:
        surface.inputs["Transmission type"].default_value = "Thin wall" if thin else "Specular"
        if abbe and abbe > 0:
            surface.inputs["Dispersion mode"].default_value = "Abbe number"
            surface.inputs["Dispersion Coefficient"].default_value = abbe
        if caustics is not None:
            surface.inputs["Allow caustics"].default_value = bool(caustics)
        cloudy = not thin and depth > 0 and max(scatter) > SCATTER_LIMIT
        if cloudy:
            medium = scattering_medium(add, link, medium_color(tint), depth, scatter,
                                       source.get("transmission_scatter_anisotropy"))
            link(medium.outputs[0], surface.inputs["Medium"])
        if "Transmission Weight" not in maps:
            color = add("OctaneRGBColor", 650, 200, "Transmission tint")
            # Solid refraction crosses two interfaces. Split the tint across them.
            tint = (1, 1, 1) if cloudy else rgb(tint)
            if not thin and not cloudy:
                tint = tuple(sqrt(max(0, c)) for c in tint)
            color.a_value = tuple(c * weight for c in tint)
            link(color.outputs[0], surface.inputs["Transmission"])
    elif thin:
        surface.inputs["Transmission type"].default_value = "Thin wall"
    if weight >= 1 and "Transmission Weight" not in maps:
        maps.pop("Base Color", None)
        surface.inputs["Albedo"].default_value = (0, 0, 0)
    elif base != 1 and "Base Color" not in maps:
        albedo = surface.inputs["Albedo"]
        albedo.default_value = tuple(c * base for c in albedo.default_value)


def set_universal_subsurface(surface, asset, maps, add, link, y):
    weight, _, thin, _, _, _ = transmission_parameters(asset)
    if weight > 0 or surface.inputs["Transmission"].is_linked:
        return
    source, _ = medium_parameters(asset)
    amount = subsurface_weight(source)
    weight_map = maps.get("Subsurface Weight")
    if amount <= 0 and weight_map is None:
        return

    def constant(value, x, y, label):
        node = add("OctaneRGBColor", x, y, label)
        node.a_value = value
        return node.outputs[0]

    def multiply(left, right, x, y, label):
        node = add("OctaneMultiplyTexture", x, y, label)
        link(left, node.inputs["Texture 1"])
        link(right, node.inputs["Texture 2"])
        return node.outputs[0]

    surface.inputs["Transmission type"].default_value = "Thin wall (diffuse)" if thin else "Diffuse"
    color = medium_color(source.get("subsurface_color", source.get("base_color", 1)))
    color_map = maps.get("Subsurface Color")
    base = surface.inputs["Albedo"].links
    if color_map is None and maps and base and "subsurface_color" not in source:
        color_map = base[0].from_socket
    if weight_map is None and (not thin or color_map is None):
        transmission = constant(tuple(c * amount for c in (color if thin else (1, 1, 1))),
                                650, y, "Subsurface transmission")
    else:
        transmission = weight_map or constant((amount,) * 3, 425, y, "Subsurface weight")
        if thin:
            tint = color_map or constant(color, 425, y - 230, "Subsurface tint")
            transmission = multiply(transmission, tint, 650, y, "Tint × subsurface weight")
    link(transmission, surface.inputs["Transmission"])
    if thin:
        return

    medium = add("OctaneRandomWalk", 650, y - 320, "Subsurface Scattering")
    medium.inputs["Density"].default_value = 1
    medium.inputs["Albedo"].default_value = color
    if color_map:
        link(color_map, medium.inputs["Albedo"])
    radius_map = maps.get("Subsurface Scale")
    distance_map = maps.get("Subsurface Distance")
    if maps and (radius_map or distance_map or "subsurface_radius" not in source):
        params = asset.get("meta", {}).get("params") or {}
        scale = rgb(source.get("subsurface_radius" if params.get("openpbr_surface") else "subsurface_scale", 0.01))
        if radius_map or distance_map:
            scale = tuple(c * (1 if radius_map else 0.5) for c in scale)
            radius = constant(scale, 200, y - 550, "Subsurface radius in metres")
            if radius_map:
                radius = multiply(radius_map, radius, 420, y - 550, "Mapped subsurface radius")
            if distance_map:
                radius = multiply(distance_map, radius, 420, y - 780, "Subsurface distance × radius")
            link(radius, medium.inputs["Radius"])
        else:
            medium.inputs["Radius"].default_value = tuple(c * 0.5 for c in scale)
    else:
        medium.inputs["Radius"].default_value = subsurface_radius(source)
    link(medium.outputs[0], surface.inputs["Medium"])


def ordered_map_roles(maps, sockets, surface):
    order = {socket.name: index for index, socket in enumerate(surface.inputs)}
    grouped = {"Puzzle Matte": "Base Color", "Wrinkle Normal": "Normal"}
    extra_sockets = {"Emission Color": "Emission", "Emission Strength": "Emission"}
    extra_sockets.update(dict.fromkeys(SUBSURFACE_MAPS, "Medium"))

    def rank(role):
        primary = grouped.get(role, role)
        socket = sockets.get(primary) or extra_sockets.get(primary)
        return order.get(socket, len(order)), primary != role, role

    return sorted(maps, key=rank)


def build(tree, asset, files, settings, paste, model="UNIVERSAL"):
    universal = model == "UNIVERSAL"
    sockets = SOCKETS if universal else native_sockets(model)
    maps = {role: path for role, path in files.maps.items() if role in sockets or role in EMISSION_ROLES}
    if WRINKLE_ROLES.issubset(files.maps):
        maps["Wrinkle Normal"] = files.maps["Wrinkle Normal"]
    if universal and has_mapped_subsurface(asset, files.maps):
        thin = transmission_parameters(asset)[2]
        roles = {"Subsurface Weight", "Subsurface Color"} if thin else SUBSURFACE_MAPS
        maps.update((role, path) for role, path in files.maps.items() if role in roles)
    palette = pattern_palette(asset) if "Puzzle Matte" in files.maps and "Base Color" in maps else ()
    if palette:
        maps["Puzzle Matte"] = files.maps["Puzzle Matte"]
    params = asset.get("meta", {}).get("params") or {}
    if not maps and not params:
        raise ValueError("No supported Octane maps or shader parameters")
    x = max((n.location_absolute.x + n.width for n in tree.nodes), default=-120)
    frame = tree.nodes.new("NodeFrame")
    frame.location = (x + 120, 0)
    frame.label = asset["name"]

    def add(kind, x, y, label=""):
        node = tree.nodes.new(kind)
        node.parent = frame
        node.location = (x, y)
        node.label = label
        return node

    link = tree.links.new
    surface_x = 1700 if "Wrinkle Normal" in maps else 1140 if palette else 960
    surface = add(MODELS[model][1], surface_x, 0, MODELS[model][0])
    surface.width = 225
    if universal:
        set_universal_parameters(surface, asset, maps, add, link)
    else:
        set_native_parameters(surface, asset, maps, model, sockets)
    if maps:
        transform = add("Octane3DTransformation", 0, 0, "Texture Size")
        transform.inputs["Scale"].default_value = (settings.scale,) * 3
        transform.inputs["Rotation"].default_value = tuple(map(degrees, settings.rotation))
        transform.inputs["Translation"].default_value = settings.offset
        box = settings.mapping != "UV"
        projection = new_projection(tree, transform, settings.mapping)
    textures, emission_maps, subsurface_maps = {}, {}, {}
    pattern = wrinkle = None
    for index, role in enumerate(ordered_map_roles(maps, sockets, surface)):
        path = maps[role]
        y = -index * MAP_ROW_HEIGHT
        treatment = str(files.spaces.get(role)).casefold()
        space = {"srgb": "sRGB", "linear": "Linear Rec.709"}.get(treatment)
        color = (bool(space) if treatment in {"srgb", "linear", "data"} and asset.get("_source") == "MATERIALX"
                 else role in shader.COLOR_MAPS)
        rgb_image = color or role in VECTOR_MAPS or role in files.channels
        if color and space is None:
            space = "Linear Rec.709" if path.suffix.casefold() in {".hdr", ".exr"} else "sRGB"
        key = (path, color, rgb_image, space)
        if key not in textures:
            image = add("OctaneRGBImage" if rgb_image else "OctaneGreyscaleImage", 220, y,
                        "Packed Channels" if role in files.channels else role)
            image.width = 190
            set_image(image, shader.image(path, non_color=not color, color_space=space))
            link(transform.outputs[0], image.inputs["UV transform"])
            output = image.outputs[0]
            if projection:
                link(projection.outputs[0], image.inputs["Projection"])
            if settings.mapping in TRIPLANAR:
                blend = new_triplanar(tree, image, settings.mapping, 90 * settings.blend)
                output = blend.outputs[0]
            textures[key] = output
        output = textures[key]
        if role in files.channels:
            picker = add("OctaneChannelPicker", 670, y, role)
            picker.hide = True
            picker.inputs["Channel"].default_value = {"Red": "1", "Green": "2", "Blue": "3"}[files.channels[role]]
            link(output, picker.inputs["Input"])
            output = picker.outputs[0]
        if role == "Height":
            displacement = add(displacement_type(settings.mapping), 670, y, role)
            height, midpoint = asset.get("displacement_profile", shader.DEFAULT_DISPLACEMENT)
            displacement.inputs["Height"].default_value = height
            displacement.inputs["Mid level"].default_value = midpoint
            if box:
                displacement.inputs["Subdivision level"].default_value = 3
            link(output, displacement.inputs["Texture"])
            output = displacement.outputs[0]
        if role == "Puzzle Matte":
            pattern = output
        elif role == "Wrinkle Normal":
            wrinkle = output
        elif universal and role in EMISSION_ROLES:
            emission_maps[role] = output
        elif universal and role in SUBSURFACE_MAPS:
            subsurface_maps[role] = output
        else:
            link(output, surface.inputs[sockets[role]])
    base_color = surface.inputs[sockets["Base Color"]]
    if pattern and base_color.is_linked:
        base = base_color.links[0].from_socket
        link(pattern_texture(add, link, pattern, base, palette, -len(maps) * MAP_ROW_HEIGHT), base_color)
    detail_y = -len(maps) * MAP_ROW_HEIGHT - (1800 if pattern else 0)
    if universal:
        set_universal_subsurface(surface, asset, subsurface_maps, add, link, detail_y)
    if wrinkle:
        normal = surface.inputs[sockets["Normal"]]
        base = normal.links[0].from_socket
        link(wrinkle_texture(add, link, base, wrinkle, settings.mapping, detail_y - 1150), normal)
    color, strength = emission_parameters(asset)
    color_map = emission_maps.get("Emission Color")
    strength_map = emission_maps.get("Emission Strength")
    if universal and (strength_map or (strength is not None and strength > 0) or (color_map and strength is None)):
        emission = add("OctaneTextureEmission", 670, 450, "Surface Emission")
        emission.inputs["Surface brightness"].default_value = True
        emission.inputs["Power"].default_value = 1 if strength_map or strength is None else strength
        if strength_map:
            if color_map is None:
                tint = add("OctaneRGBColor", 240, 450, "Emission Tint")
                tint.a_value = rgb(color)
                color_map = tint.outputs[0]
            product = add("OctaneMultiplyTexture", 450, 450, "Emission Color × Strength")
            link(color_map, product.inputs["Texture 1"])
            link(strength_map, product.inputs["Texture 2"])
            link(product.outputs[0], emission.inputs["Texture"])
        elif color_map:
            link(color_map, emission.inputs["Texture"])
        else:
            emission.inputs["Texture"].default_value = rgb(color)
        link(emission.outputs[0], surface.inputs["Emission"])
    if not paste:
        output = add("ShaderNodeOutputMaterial", surface_x + surface.width + 95, 0)
        link(surface.outputs[0], output.inputs["Surface"])


def environment_images(socket):
    pending = [link.from_node for link in socket.links]
    visited, images = set(), set()
    while pending:
        node = pending.pop()
        if node in visited:
            continue
        visited.add(node)
        if node.bl_idname == "OctaneRGBImage" and not node.mute:
            images.add(node)
        else:
            pending.extend(link.from_node for sock in node.inputs for link in sock.links)
    return images


def world_sockets(tree):
    from octane.utils import consts, utility

    output = utility.find_active_output_node(tree, consts.OctaneNodeTreeIDName.WORLD)
    if output is None:
        return None, None
    names = consts.OctaneOutputNodeSocketNames
    return tuple(output.inputs.get(utility.find_compatible_socket_name(output, name))
                 for name in (names.ENVIRONMENT, names.VISIBLE_ENVIRONMENT))


def world_image(scene, bitmap, *, replace):
    """Update lighting HDRIs while preserving visible-environment overrides."""
    previous = scene.world
    tree = previous.node_tree if previous and previous.use_nodes else None
    candidates, visible = set(), set()
    keep_visible = False
    if tree:
        lighting, user_visible = world_sockets(tree)
        if lighting:
            for edge in lighting.links:
                env = edge.from_node
                if env.bl_idname != "OctaneTextureEnvironment":
                    continue
                candidates.update(environment_images(env.inputs["Texture"]))
        if user_visible and user_visible.is_linked:
            visible.update(environment_images(user_visible))
            keep_visible = lighting is not None
    if not replace:
        candidates = {node for node in candidates if node.get("greybrowser_environment")}
    target = next(iter(candidates)) if len(candidates) == 1 else None
    if replace and tree and tree.nodes.active in candidates:
        target = tree.nodes.active
    if target:
        if target in visible:
            raise ValueError("The lighting image also feeds the visible environment. Give the visible environment its own image node before replacing")
        world_edit.replace_image(scene, target, bitmap)
        return
    if replace:
        raise ValueError("Select an RGB Image feeding the lighting Texture Environment in the Octane World")
    with world_edit.WorldEdit(scene, rebuild=True, keep_graph=keep_visible,
                              name="GreyBrowser Octane World") as world:
        world.use_nodes = True
        tree = world.node_tree
        if keep_visible:
            lighting, _ = world_sockets(tree)
        else:
            tree.nodes.clear()
            out = tree.nodes.new("OctaneEditorWorldOutputNode")
            out.location.x = 560
            lighting = out.inputs["Environment"]
        image = tree.nodes.new("OctaneRGBImage")
        image.image = bitmap
        image.inputs["Legacy gamma"].default_value = 1.0
        image["greybrowser_environment"] = True
        # Match Blender's equirectangular longitude for newly created worlds.
        transform = tree.nodes.new("Octane3DTransformation")
        transform.label = "HDRI Orientation"
        transform.location.x = -560
        transform.inputs["Rotation"].default_value[1] = -90
        projection = tree.nodes.new("OctaneSpherical")
        projection.location.x = -280
        tree.links.new(transform.outputs[0], projection.inputs["Sphere transformation"])
        tree.links.new(projection.outputs[0], image.inputs["Projection"])
        env = tree.nodes.new("OctaneTextureEnvironment")
        env.location.x = 280
        tree.links.new(image.outputs[0], env.inputs["Texture"])
        tree.links.new(env.outputs[0], lighting)
