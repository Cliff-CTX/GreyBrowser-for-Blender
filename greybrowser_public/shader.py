"""Build Blender shaders from material parameters and texture maps."""

import json
import os
import re

import bpy

from . import world_edit
from .control_binding import ChoiceControl, Control, VectorControl

COLOR_MAPS = frozenset({"Base Color", "Emission Color", "Coat Tint", "Sheen Tint", "Subsurface Color", "Specular Tint"})
BACKPLATE_TAG = "greybrowser_backplate_environment"
DEFAULT_DISPLACEMENT = (0.01, 0.5)

BORDERS = (("KEEP", "Keep Current", ""), ("REPEAT", "Repeat", ""), ("EXTEND", "Extend", ""),
           ("CLIP", "Clip", ""), ("MIRROR", "Mirror", ""))


STANDARD = {
    "base_color": "Base Color", "metalness": "Metallic", "specular_IOR": "IOR",
    "specular_roughness": "Roughness", "specular_color": "Specular Tint",
    "specular_anisotropy": "Anisotropic", "specular_rotation": "Anisotropic Rotation",
    "coat": "Coat Weight", "coat_roughness": "Coat Roughness", "coat_IOR": "Coat IOR",
    "coat_color": "Coat Tint", "transmission": "Transmission Weight",
    "sheen": "Sheen Weight", "sheen_color": "Sheen Tint", "sheen_roughness": "Sheen Roughness",
    "subsurface": "Subsurface Weight", "subsurface_scale": "Subsurface Scale",
    "subsurface_radius": "Subsurface Radius", "emission": "Emission Strength",
    "emission_color": "Emission Color", "opacity": "Alpha",
}
OPEN_PBR = {
    "base_color": "Base Color", "base_metalness": "Metallic", "specular_ior": "IOR",
    "specular_roughness": "Roughness", "specular_color": "Specular Tint",
    "specular_roughness_anisotropy": "Anisotropic", "coat_weight": "Coat Weight",
    "coat_roughness": "Coat Roughness", "coat_ior": "Coat IOR", "coat_color": "Coat Tint",
    "transmission_weight": "Transmission Weight", "fuzz_weight": "Sheen Weight",
    "fuzz_color": "Sheen Tint", "fuzz_roughness": "Sheen Roughness",
    "subsurface_weight": "Subsurface Weight", "subsurface_radius": "Subsurface Scale",
    "emission_color": "Emission Color", "emission_luminance": "Emission Strength",
    "geometry_opacity": "Alpha",
}
MAPS = {
    "basecolor": "Base Color", "roughness": "Roughness", "metalness": "Metallic",
    "metallic": "Metallic", "opacity": "Alpha", "coatweight": "Coat Weight",
    "coatopacity": "Coat Weight", "specularlevel": "Specular IOR Level",
    "anisotropylevel": "Anisotropic", "anisotropyangle": "Anisotropic Rotation",
    "sheenopacity": "Sheen Weight", "sheencolor": "Sheen Tint", "indexofrefraction": "IOR",
    "emissionintensity": "Emission Strength",
    "coatroughness": "Coat Roughness", "transweight": "Transmission Weight",
    "scatteringweight": "Subsurface Weight", "scatteringdistancescale": "Subsurface Scale",
    "emissioncolor": "Emission Color", "emission": "Emission Color",
    "emissionweight": "Emission Strength", "normal": "Normal", "coatnormal": "Coat Normal",
    "height": "Height", "displacement": "Height",
}


def map_rank(path):
    match = re.search(r"_(\d+)k_", path.stem.lower())
    return (int(match[1]) if match else 0, path.suffix.lower() in {".exr", ".tif", ".tiff"}, path.name)


def image(path, non_color=False, color_space=None, *, preserve=()):
    result = bpy.data.images.load(str(path), check_existing=True)
    desired = "Non-Color" if non_color else color_space
    if desired and result.colorspace_settings.name != desired:
        if result.users or result in preserve:
            path_key = os.path.normcase(os.path.normpath(bpy.path.abspath(result.filepath, library=result.library)))
            for variant in bpy.data.images:
                if (variant.get("greybrowser_color_variant") and variant.source == "FILE"
                        and not variant.packed_files and not variant.is_dirty and variant.colorspace_settings.name == desired
                        and os.path.normcase(os.path.normpath(bpy.path.abspath(variant.filepath, library=variant.library))) == path_key):
                    return variant
            result = result.copy()
            result["greybrowser_color_variant"] = True
        result.colorspace_settings.name = desired
    return result


def set_parameters(bsdf, params):
    for model, fields in (("standard_surface", STANDARD), ("openpbr_surface", OPEN_PBR)):
        for key, socket in fields.items():
            value = params.get(model, {}).get(key)
            if isinstance(value, dict):
                value = [value[k] for k in ("r", "g", "b")] if {"r", "g", "b"} <= value.keys() else (
                    [value[k] for k in ("x", "y", "z")] if {"x", "y", "z"} <= value.keys() else None)
            if isinstance(value, (list, tuple)) and len(value) >= 3:
                if socket == "Alpha":
                    value = value[0]
                elif socket == "Subsurface Radius":
                    value = value[:3]
                elif bsdf.inputs[socket].type == "RGBA":
                    value = (*value[:3], 1.0)
                else:
                    continue
            if value is not None and not isinstance(value, str):
                try:
                    bsdf.inputs[socket].default_value = value
                except (TypeError, ValueError):
                    continue


def shared_reference(scene):
    for obj in scene.objects:
        if obj.type == "EMPTY" and obj.get("greybrowser_projection"):
            return obj
    obj = bpy.data.objects.new("GreyBrowser Projection", None)
    obj["greybrowser_projection"] = True
    scene.collection.objects.link(obj)
    return obj


def material_maps(paths, roles=MAPS):
    maps = {}
    for path in sorted(paths, key=map_rank):
        socket = roles.get(path.stem.lower().rsplit("_", 1)[-1])
        if socket:
            maps[socket] = path
    return maps


def material_signature(root, asset, settings, maps, channels=None, spaces=None):
    projection = ()
    if maps:
        projection = ("TEXTURE", settings.mapping, settings.scale, tuple(settings.rotation), tuple(settings.offset))
        if settings.mapping != "UV":
            projection += (settings.blend,)
    source = os.path.normcase(str(root / asset["id"]))
    if asset["id"].startswith(("quixel:", "pbr:", "polyhaven:", "materialx:")):
        source = [str(root), asset["id"], sorted((role, str(path)) for role, path in maps.items()),
                  sorted((channels or {}).items()), sorted((spaces or {}).items())]
    if method := asset.get("cycles_displacement"):
        source = [source, method]
    return json.dumps((source, projection))


def has_surface(tree, renderer):
    output = tree.get_output_node("CYCLES" if renderer == "CYCLES" else "ALL")
    surface = output.inputs.get("Surface") if output else None
    return bool(surface and surface.is_linked)


def reusable_material(scene, asset, maps, settings, signature, renderer="CYCLES", *,
                      required_tags=(), octane_model="UNIVERSAL"):
    for material in bpy.data.materials:
        if material.get("greybrowser_renderer", "CYCLES") != renderer:
            continue
        if renderer == "OCTANE" and material.get("greybrowser_octane_model", "UNIVERSAL") != octane_model:
            continue
        if not all(material.get(tag) for tag in required_tags):
            continue
        if material.get("greybrowser_unique") or not material.use_nodes or not material.node_tree:
            continue
        method = asset.get("cycles_displacement")
        if method and (material.displacement_method != method or not material.get("greybrowser_signature")):
            continue
        nodes = material.node_tree.nodes
        stored_signature = material.get("greybrowser_signature")
        if stored_signature is not None:
            if stored_signature != signature or not has_surface(material.node_tree, renderer):
                continue
            if renderer == "CYCLES" and maps and settings.mapping == "SHARED":
                if not any(node.type == "TEX_COORD" and node.object and
                           scene.objects.get(node.object.name) == node.object for node in nodes):
                    continue
            return material

        # Earlier GreyBrowser versions had no signature. Recognize their
        # generated frame and confirm the source images and projection.
        if not maps or not material.name.startswith(asset["name"]):
            continue
        frames = [node for node in nodes if node.type == "FRAME" and node.label == asset["name"]]
        if len(frames) != 1:
            continue
        children = [node for node in nodes if node.parent == frames[0]]
        textures = [node for node in children if node.type == "TEX_IMAGE" and node.image]
        actual = {node.label.removesuffix(" (UV normal map, unconnected)"):
                  os.path.normcase(bpy.path.abspath(node.image.filepath, library=node.image.library))
                  for node in textures}
        if actual != {socket: os.path.normcase(str(path)) for socket, path in maps.items()}:
            continue
        mapping = next((node for node in children if node.type == "MAPPING"), None)
        coord = next((node for node in children if node.type == "TEX_COORD"), None)
        if not mapping or mapping.vector_type != "TEXTURE" or not coord or not mapping.inputs["Vector"].is_linked:
            continue
        link = mapping.inputs["Vector"].links[0]
        expected_socket = "UV" if settings.mapping == "UV" else "Object"
        if link.from_node != coord or link.from_socket.name != expected_socket:
            continue
        if settings.mapping == "SHARED":
            if not coord.object or scene.objects.get(coord.object.name) != coord.object:
                continue
        elif settings.mapping == "OBJECT" and coord.object:
            continue
        if (tuple(mapping.inputs["Scale"].default_value) != (settings.scale,) * 3
                or tuple(mapping.inputs["Rotation"].default_value) != tuple(settings.rotation)
                or tuple(mapping.inputs["Location"].default_value) != tuple(settings.offset)):
            continue
        if settings.mapping != "UV" and any(node.projection != "BOX" or
                node.projection_blend != settings.blend for node in textures):
            continue
        if has_surface(material.node_tree, renderer):
            return material
    return None


def size_mapping(material, *, allow_driven=False):
    tree = material.node_tree
    if not tree:
        return None
    if material.get("greybrowser_renderer") == "OCTANE":
        from . import octane_shader

        return octane_shader.size_mapping(tree, allow_driven=allow_driven)
    mappings = [n for n in tree.nodes if n.type == "MAPPING" and n.get("greybrowser_projection")]
    if not mappings and material.get("greybrowser_signature"):
        mappings = [n for n in tree.nodes if n.type == "MAPPING" and n.label == "Projection"
                    and n.parent and n.parent.type == "FRAME"]
    if len(mappings) != 1:
        return None
    mapping = mappings[0]
    if mapping.vector_type in {"TEXTURE", "POINT"} and (allow_driven or not transform_control(mapping, "Scale").driven):
        return mapping
    return None


def reciprocal_scale(value):
    return 1/value if value else 0


def transform_control(mapping, field):
    socket = mapping.inputs[field]
    if mapping.vector_type != "POINT":
        return VectorControl(socket)
    if field == "Scale":
        # A Point mapping scales the coordinates, so a larger texture uses a smaller socket value.
        return VectorControl(socket, decode_component=reciprocal_scale, encode_component=reciprocal_scale)
    return VectorControl(socket, direction=-1)


def projection_nodes(mapping):
    vector = mapping.inputs["Vector"]
    if not vector.is_linked:
        return None
    link = vector.links[0]
    if link.from_node.type != "TEX_COORD" or link.from_socket.name not in {"UV", "Object"}:
        return None
    return link.from_node, link.from_socket.name


def projection_mode(mapping):
    connected = projection_nodes(mapping)
    if connected is None:
        return None
    coord, socket = connected
    if socket == "UV":
        return "UV"
    return "SHARED" if coord.object else "OBJECT"


def projection_plan(mapping, projection):
    connected = projection_nodes(mapping)
    frame = mapping.parent
    if not connected or not frame or connected[0].parent != frame:
        raise ValueError("Projection needs an intact GreyBrowser mapping frame")
    coord, source = connected
    tree = mapping.id_data
    if any(link.to_node != mapping for link in coord.outputs["Object"].links):
        raise ValueError("Texture Coordinates also drive custom nodes")
    images = []
    expected = "FLAT" if source == "UV" else "BOX"
    for link in mapping.outputs["Vector"].links:
        if link.to_node.type != "TEX_IMAGE" or link.to_node.parent != frame or link.to_socket.name != "Vector":
            raise ValueError("Projection drives custom nodes")
        if link.to_node.projection != expected:
            raise ValueError("Projection drives images with custom projection settings")
        images.append(link.to_node)
    if not images:
        raise ValueError("Projection has no mapped images")
    if (projection_mode(mapping) == "UV") == (projection == "UV"):
        return coord, images, []

    shaders = [n for n in tree.nodes if n.parent == frame and n.type == "BSDF_PRINCIPLED"]
    if len(shaders) != 1:
        raise ValueError("Projection needs one Principled shader in the mapping frame")
    bsdf = shaders[0]
    normals = []
    for image in images:
        role = image.label.removesuffix(" (UV normal map, unconnected)")
        if role not in {"Normal", "Coat Normal"}:
            if any(link.to_node.type == "NORMAL_MAP" for link in image.outputs["Color"].links):
                raise ValueError("Projection would affect custom normal wiring")
            continue
        routes = list(image.outputs["Color"].links)
        if any(link.to_node.type != "NORMAL_MAP" or link.to_node.parent != frame
               or link.to_socket.name != "Color" for link in routes) or len(routes) > 1:
            raise ValueError("Projection would affect custom normal wiring")
        normal = routes[0].to_node if routes else None
        destination = bsdf.inputs[role]
        relief = None
        if destination.is_linked:
            incoming = destination.links[0].from_node
            if incoming != normal:
                if role != "Normal" or incoming.type != "BUMP" or incoming.parent != frame:
                    raise ValueError("Projection would affect custom normal wiring")
                if incoming.label == "Triplanar relief":
                    relief = destination.links[0]
                elif incoming.label == "Bump":
                    destination = incoming.inputs["Normal"]
                    if destination.is_linked and destination.links[0].from_node != normal:
                        raise ValueError("Projection would affect custom bump wiring")
                else:
                    raise ValueError("Projection would affect custom bump wiring")
        if normal and any(link.to_socket != destination for link in normal.outputs["Normal"].links):
            raise ValueError("Projection would affect custom normal wiring")
        normals.append((image, role, normal, destination, relief))
    return coord, images, normals


def apply_projection(mapping, projection, scene):
    coord, images, normals = projection_plan(mapping, projection)
    tree = mapping.id_data
    box = projection != "UV"
    coord.object = shared_reference(scene) if projection == "SHARED" else None
    tree.links.new(coord.outputs["Object" if box else "UV"], mapping.inputs["Vector"])
    for image in images:
        if box and image.projection == "FLAT":
            image.projection_blend = image.get("greybrowser_box_blend", 0.2)
        elif image.projection == "BOX":
            image["greybrowser_box_blend"] = image.projection_blend
        image.projection = "BOX" if box else "FLAT"
    for image, role, normal, destination, relief in normals:
        if box:
            if normal:
                for link in list(normal.outputs["Normal"].links):
                    tree.links.remove(link)
            if role == "Normal" and destination.node.type == "BSDF_PRINCIPLED":
                connect_triplanar_relief(tree, mapping.parent, destination)
            image.label = role + " (UV normal map, unconnected)"
            continue
        if relief:
            tree.links.remove(relief)
        if normal is None:
            normal = tree.nodes.new("ShaderNodeNormalMap")
            normal.parent = mapping.parent
            normal.location = (image.location.x + 240, image.location.y)
            normal.inputs["Strength"].default_value = image.get("greybrowser_normal_strength", 1.0)
            tree.links.new(image.outputs["Color"], normal.inputs["Color"])
        tree.links.new(normal.outputs["Normal"], destination)
        image.label = role


def connect_triplanar_relief(tree, frame, destination):
    nodes = [node for node in tree.nodes if node.parent == frame]
    relief = next((node for node in nodes if node.type == "BUMP" and node.label == "Triplanar relief"), None)
    if relief is None:
        height = next((node for node in nodes if node.type == "DISPLACEMENT" and node.label == "Height"), None)
        if not height or not height.inputs["Height"].is_linked:
            return
        relief = tree.nodes.new("ShaderNodeBump")
        relief.parent = frame
        relief.label = "Triplanar relief"
        relief.location = (height.location.x, height.location.y - 220)
        relief.inputs["Distance"].default_value = 0.01
        tree.links.new(height.inputs["Height"].links[0].from_socket, relief.inputs["Height"])
    tree.links.new(relief.outputs["Normal"], destination)


def mapping_textures(mapping):
    frame = mapping.parent
    if not frame or frame.type != "FRAME":
        return []
    return [link.to_node for link in mapping.outputs["Vector"].links
            if link.to_node.type == "TEX_IMAGE" and link.to_node.parent == frame]


def mapping_border_controls(mapping):
    return [ChoiceControl(node, "extension") for node in mapping_textures(mapping)]


def mapping_scalar_controls(mapping, field, units):
    if field == "Blend":
        return [Control(node, "projection_blend") for node in mapping_textures(mapping) if node.projection == "BOX"]
    frame = mapping.parent
    if not frame or frame.type != "FRAME":
        return []
    return [Control(node.inputs["Scale"], factor=1/units)
            for node in mapping.id_data.nodes if node.parent == frame and node.type == "DISPLACEMENT"
            and node.label == "Height" and node.inputs["Height"].is_linked]


def refresh_mapping_signature(material, mapping):
    """Keep reusable import settings in sync with the actual mapping sockets."""
    signature = material.get("greybrowser_signature")
    if signature:
        try:
            asset_id, projection = json.loads(signature)
            if projection:
                scale_index = 2 if projection[0] == "TEXTURE" else 1
                scale = tuple(mapping.inputs["Scale"].default_value)
                if scale[0] == scale[1] == scale[2]:
                    scale = scale[0]
                projection[scale_index] = scale
                if mapping.bl_idname != "Octane3DTransformation":
                    projection[scale_index + 1:scale_index + 3] = (
                        tuple(mapping.inputs[socket].default_value) for socket in ("Rotation", "Location"))
                material["greybrowser_signature"] = json.dumps((asset_id, projection))
        except (ValueError, TypeError, IndexError):
            material["greybrowser_unique"] = True


def world_surface(tree, scene):
    target = "EEVEE" if scene.render.engine.startswith("BLENDER_EEVEE") else "CYCLES"
    output = tree.get_output_node(target)
    return output.inputs["Surface"] if output else None


def world_surfaces(tree, scene):
    surface = world_surface(tree, scene)
    if surface and surface.is_linked:
        mix = surface.links[0].from_node
        if mix.type == "MIX_SHADER" and mix.get(BACKPLATE_TAG):
            return mix.inputs[1], mix.inputs[2]
    return surface, None


def world_lighting_surface(tree, scene):
    lighting, _ = world_surfaces(tree, scene)
    return lighting


def world_environment_nodes(surface):
    pending = [link.from_node for link in surface.links] if surface else []
    visited, environments = set(), []
    while pending:
        node = pending.pop()
        if node in visited or node.mute:
            continue
        visited.add(node)
        if node.type == "TEX_ENVIRONMENT":
            environments.append(node)
        pending.extend(link.from_node for sock in node.inputs for link in sock.links)
    return environments


def use_world_image(scene, bitmap):
    previous = scene.world
    tree = previous.node_tree if previous else None
    surface = None
    visible = None
    owned = []
    if tree and previous.use_nodes:
        surface, visible = world_surfaces(tree, scene)
        for node in tree.nodes:
            if node.type != "TEX_ENVIRONMENT" or not node.get("greybrowser_environment"):
                continue
            for link in node.outputs["Color"].links:
                background = link.to_node
                if (background.type == "BACKGROUND" and link.to_socket.name == "Color"
                        and any(out.to_socket == surface for out in background.outputs[0].links)):
                    owned.append(node)
                    break
    if len(owned) == 1 and owned[0] not in world_environment_nodes(visible):
        world_edit.replace_image(scene, owned[0], bitmap)
        return

    keep_plate = bool(tree and previous.use_nodes and surface and surface.node.get(BACKPLATE_TAG))
    with world_edit.WorldEdit(scene, rebuild=True, keep_graph=keep_plate) as world:
        world.use_nodes = True
        nodes, links = world.node_tree.nodes, world.node_tree.links
        if keep_plate:
            target = world_lighting_surface(world.node_tree, scene)
        else:
            nodes.clear()
            output = nodes.new("ShaderNodeOutputWorld")
            output.location.x = 550
            target = output.inputs["Surface"]
        env = nodes.new("ShaderNodeTexEnvironment")
        env["greybrowser_environment"] = True
        env.image = bitmap
        bg = nodes.new("ShaderNodeBackground")
        bg.location.x = 300
        links.new(env.outputs["Color"], bg.inputs["Color"])
        links.new(bg.outputs["Background"], target)


def replace_world_image(scene, bitmap):
    world = scene.world
    if not world or not world.node_tree or not world.use_nodes:
        raise ValueError("The active World has no environment texture")
    nodes = world.node_tree.nodes
    lighting, visible = world_surfaces(world.node_tree, scene)
    environments = world_environment_nodes(lighting)
    active = nodes.active
    target = active if active in environments else environments[0] if len(environments) == 1 else None
    if target is None:
        raise ValueError("Select the Environment Texture node in the World Shader Editor")
    if target in world_environment_nodes(visible):
        raise ValueError("The lighting image also feeds the camera. Use ‘Use as World’ to give lighting its own image node")
    world_edit.replace_image(scene, target, bitmap)


def build_shader(tree, scene, asset, paths, settings, paste=False, *, maps=None, channels=None, spaces=None):
    maps = material_maps(paths) if maps is None else maps
    if paths and not maps and not asset["meta"].get("params"):
        raise ValueError("No supported material maps or shader parameters")

    # Load images before touching the existing shader graph.
    channels = channels or {}
    spaces = spaces or {}
    images = {}
    for socket, path in maps.items():
        treatment = str(spaces.get(socket)).casefold()
        space = {"linear": "Linear Rec.709", "srgb": "sRGB"}.get(treatment)
        declared_space = asset.get("_source") == "MATERIALX"
        non_color = (treatment == "data" or (not space and socket not in COLOR_MAPS)
                     if declared_space else socket not in COLOR_MAPS)
        if not non_color and not space:
            space = "Linear Rec.709" if path.suffix.casefold() in {".hdr", ".exr"} else "sRGB"
        images[socket] = image(path, non_color, space, preserve=images.values())
    nodes, links = tree.nodes, tree.links
    frame = nodes.new("NodeFrame")
    frame.label = asset["name"]
    frame.location = (max((n.location_absolute.x + max(n.width, 0) for n in nodes if n != frame),
                          default=-280) + 120, 0)

    def add(kind, x, y, label=""):
        node = nodes.new(kind)
        node.parent = frame
        node.location = (x, y)
        node.label = label
        return node

    bsdf = add("ShaderNodeBsdfPrincipled", 860, 0)
    bsdf.inputs["Base Color"].default_value = (1, 1, 1, 1)
    bsdf.inputs["Roughness"].default_value = 0.2
    bsdf.inputs["Sheen Roughness"].default_value = 0.3
    params = asset["meta"].get("params") or {}
    set_parameters(bsdf, params)
    if asset.get("_source") == "MATERIALX":
        authored = params.get("standard_surface", {})
        if "specular" in authored and "Specular IOR Level" not in maps:
            bsdf.inputs["Specular IOR Level"].default_value = authored["specular"] * 0.5
        authored_openpbr = params.get("openpbr_surface", {})
        if "specular_weight" in authored_openpbr and asset.get("_source") == "MATERIALX":
            bsdf.inputs["Specular IOR Level"].default_value = authored_openpbr["specular_weight"] * 0.5
    box = settings.mapping != "UV"
    if images:
        texcoord = add("ShaderNodeTexCoord", 0, 0)
        if settings.mapping == "SHARED":
            texcoord.object = shared_reference(scene)
        mapping = add("ShaderNodeMapping", 200, 0, "Projection")
        mapping.vector_type = "TEXTURE"
        if not paste:
            mapping["greybrowser_projection"] = True
        mapping.inputs["Scale"].default_value = (settings.scale,) * 3
        mapping.inputs["Rotation"].default_value = settings.rotation
        mapping.inputs["Location"].default_value = settings.offset
        links.new(texcoord.outputs["Object" if box else "UV"], mapping.inputs["Vector"])
    displacement = None
    packed_outputs = {}
    for index, (socket, bitmap) in enumerate(images.items()):
        y = -index * 280
        if socket in channels and bitmap in packed_outputs:
            output = packed_outputs[bitmap].outputs[channels[socket]]
        else:
            texture = add("ShaderNodeTexImage", 430, y, "Packed ORM" if socket in channels else socket)
            texture.image = bitmap
            texture.projection = "BOX" if box else "FLAT"
            texture.projection_blend = settings.blend if box else 0
            links.new(mapping.outputs["Vector"], texture.inputs["Vector"])
            output = texture.outputs["Color"]
            if socket in channels:
                separate = add("ShaderNodeSeparateColor", 660, y, "Packed channels")
                links.new(output, separate.inputs["Color"])
                packed_outputs[bitmap] = separate
                output = separate.outputs[channels[socket]]
        if socket == "Bump":
            bump = add("ShaderNodeBump", 670, y, "Bump")
            links.new(output, bump.inputs["Height"])
            links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
            continue
        if socket in {"Normal", "Coat Normal"}:
            if box:
                texture.label += " (UV normal map, unconnected)"
                continue
            normal = add("ShaderNodeNormalMap", 670, y)
            normal.inputs["Strength"].default_value = texture.get("greybrowser_normal_strength", 1.0)
            links.new(output, normal.inputs["Color"])
            output = normal.outputs["Normal"]
        if socket == "Height":
            displacement = add("ShaderNodeDisplacement", 670, y, "Height")
            height, midpoint = asset.get("displacement_profile", DEFAULT_DISPLACEMENT)
            displacement.inputs["Scale"].default_value = height
            displacement.inputs["Midlevel"].default_value = midpoint
            links.new(output, displacement.inputs["Height"])
            if box and "Normal" in images:
                bump = add("ShaderNodeBump", 670, y - 220, "Triplanar relief")
                bump.inputs["Distance"].default_value = height
                links.new(output, bump.inputs["Height"])
                links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
            continue
        links.new(output, bsdf.inputs[socket])
        if socket == "Emission Color" and "Emission Strength" not in images and asset.get("_source") != "MATERIALX":
            if bsdf.inputs["Emission Strength"].default_value == 0:
                bsdf.inputs["Emission Strength"].default_value = 1
    if not paste:
        output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None)
        if output is None:
            output = nodes.new("ShaderNodeOutputMaterial")
        output.location = (frame.location.x + 1240, 0)
        links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
        if displacement:
            links.new(displacement.outputs["Displacement"], output.inputs["Displacement"])
