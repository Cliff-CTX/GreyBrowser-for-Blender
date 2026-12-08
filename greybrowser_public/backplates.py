"""Editable camera-only World backgrounds for Cycles and Octane."""

from math import isfinite

import bpy

from . import octane_shader, shader
from .world_edit import WorldEdit

PHOTO = "greybrowser_backplate_photo"
FIT = "greybrowser_backplate_fit"


def source(socket):
    return socket.links[0].from_node if socket and socket.is_linked else None


def target(tree, scene, renderer):
    if renderer == "OCTANE":
        _, socket = octane_shader.world_sockets(tree)
        environment = source(socket)
        if environment and not environment.get(shader.BACKPLATE_TAG):
            raise ValueError("This World already has a custom Octane Visible Environment")
        return environment.inputs["Texture"] if environment else None
    mix = source(shader.world_surface(tree, scene))
    return mix.inputs[2] if mix and mix.get(shader.BACKPLATE_TAG) else None


def active_photo(socket, renderer):
    plate = source(socket)
    if plate and renderer == "CYCLES" and plate.type == "BACKGROUND":
        plate = source(plate.inputs["Color"])
    return plate if plate and plate.get(PHOTO) == renderer else None


def cover(scene, bitmap):
    width, height = bitmap.size
    if not width or not height:
        raise ValueError("The backplate image could not be decoded")
    render = scene.render
    ratio = (width * render.resolution_y * render.pixel_aspect_y
             / (height * render.resolution_x * render.pixel_aspect_x))
    return max(1.0, ratio), max(1.0, 1 / ratio)


def make_target(tree, scene, renderer):
    nodes, links = tree.nodes, tree.links
    if renderer == "OCTANE":
        _, visible_socket = octane_shader.world_sockets(tree)
        if visible_socket is None:
            if any(node.bl_idname in {"ShaderNodeOutputWorld", "OctaneEditorWorldOutputNode"} for node in nodes):
                raise ValueError("Use an HDRI as an Octane World before adding a backplate")
            output = nodes.new("OctaneEditorWorldOutputNode")
            visible_socket = output.inputs["Visible Environment"]
        else:
            output = visible_socket.node
        environment = nodes.new("OctaneTextureEnvironment")
        environment.label = "GreyBrowser Camera Backplates"
        environment[shader.BACKPLATE_TAG] = True
        environment.inputs["Backplate"].default_value = True
        environment.inputs["Reflections"].default_value = False
        environment.inputs["Refractions"].default_value = False
        environment.location = (output.location.x - 280, output.location.y - 360)
        links.new(environment.outputs[0], visible_socket)
        return environment.inputs["Texture"]

    surface = shader.world_surface(tree, scene)
    if surface is None:
        surface = nodes.new("ShaderNodeOutputWorld").inputs["Surface"]
    lighting = surface.links[0].from_socket if surface.is_linked else None
    mix = nodes.new("ShaderNodeMixShader")
    mix.label = "GreyBrowser Camera Backplates"
    mix[shader.BACKPLATE_TAG] = True
    mix.location = (surface.node.location.x - 200, surface.node.location.y - 200)
    rays = nodes.new("ShaderNodeLightPath")
    rays.location = (mix.location.x - 240, mix.location.y + 180)
    links.new(rays.outputs["Is Camera Ray"], mix.inputs[0])
    if lighting:
        links.new(lighting, mix.inputs[1])
    links.new(mix.outputs[0], surface)
    return mix.inputs[2]


def create_photo(tree, anchor, bitmap, label, renderer, fit):
    nodes, links = tree.nodes, tree.links
    frame = nodes.new("NodeFrame")
    frame.label = label
    frame.location = (anchor[0] - 1180, anchor[1] - 360 - 350 * sum(bool(n.get(PHOTO)) for n in nodes))

    def add(kind, x, text=""):
        node = nodes.new(kind)
        node.parent = frame
        node.location = (x, 0)
        node.label = text
        return node

    if renderer == "OCTANE":
        projection = add("OctaneSamplePosToUV", 0, "Camera Frame")
        fit_node = add("Octane2DTransformation", 220, "Backplate Framing")
        fit_node.inputs["Scale"].default_value = fit
        photo = add("OctaneRGBImage", 470, label)
        for axis in "UV":
            photo.inputs[f"Border mode ({axis})"].default_value = "Clamp value"
        octane_shader.set_image(photo, bitmap)
        links.new(projection.outputs[0], photo.inputs["Projection"])
        links.new(fit_node.outputs[0], photo.inputs["UV transform"])
        result = photo.outputs[0]
    else:
        coords = add("ShaderNodeTexCoord", 0, "Camera Frame")
        fit_node = add("ShaderNodeMapping", 200, "Backplate Framing")
        fit_node.vector_type = "POINT"
        fit_node.inputs["Scale"].default_value = (1 / fit[0], 1 / fit[1], 1)
        fit_node.inputs["Location"].default_value = ((1 - 1 / fit[0]) / 2, (1 - 1 / fit[1]) / 2, 0)
        photo = add("ShaderNodeTexImage", 430, label)
        photo.image = bitmap
        photo.extension = "EXTEND"
        back = add("ShaderNodeBackground", 720)
        links.new(coords.outputs["Window"], fit_node.inputs["Vector"])
        links.new(fit_node.outputs[0], photo.inputs["Vector"])
        links.new(photo.outputs["Color"], back.inputs["Color"])
        result = back.outputs[0]
    photo[PHOTO] = renderer
    photo[FIT] = fit
    return result


def refit(photo, renderer, fit):
    old_fit = photo.get(FIT)
    mapping = source(photo.inputs["UV transform" if renderer == "OCTANE" else "Vector"])
    expected = "Octane2DTransformation" if renderer == "OCTANE" else "ShaderNodeMapping"
    if not old_fit or not mapping or mapping.bl_idname != expected or mapping.parent != photo.parent:
        return
    scale = mapping.inputs["Scale"]
    if scale.is_linked or mapping.id_data.animation_data:
        return
    try:
        old_fit = tuple(map(float, old_fit))
    except (TypeError, ValueError):
        raise ValueError("Invalid saved backplate framing") from None
    if len(old_fit) != 2 or not all(isfinite(value) and value > 0 for value in old_fit):
        raise ValueError("Invalid saved backplate framing")
    new_scale = list(scale.default_value)
    location = mapping.inputs["Location"] if renderer == "CYCLES" else None
    new_location = list(location.default_value) if location and not location.is_linked else None
    for axis, (before, after) in enumerate(zip(old_fit, fit)):
        if renderer == "OCTANE":
            new_scale[axis] *= after / before
        else:
            if new_location is not None:
                # Retain the user offset from the old centered fit.
                new_location[axis] += (1 / before - 1 / after) / 2
            new_scale[axis] *= before / after
    scale.default_value = new_scale
    if new_location is not None:
        location.default_value = new_location
    photo[FIT] = fit


def retained_photos(tree, renderer):
    return [node for node in tree.nodes if node.get(PHOTO) == renderer and node.image]


def place(scene, bitmap, label, renderer, *, replace=False):
    fit = cover(scene, bitmap)
    if renderer == "OCTANE" and not bpy.types.Node.bl_rna_get_subclass_py("OctaneSamplePosToUV"):
        raise ValueError("Enable OctaneRender to add an Octane backplate")
    original = scene.world
    tree = original.node_tree if original and original.use_nodes else None
    had_nodes = tree is not None
    old_target = target(tree, scene, renderer) if tree else None
    if replace and not active_photo(old_target, renderer):
        raise ValueError("Add a GreyBrowser backplate before replacing it")
    with WorldEdit(scene) as world:
        world.use_nodes = True
        tree = world.node_tree
        old_nodes = set(tree.nodes)
        if renderer == "OCTANE" and not had_nodes:
            tree.nodes.clear()
            old_nodes.clear()
        try:
            socket = target(tree, scene, renderer)
            if replace:
                photo = active_photo(socket, renderer)
                refit(photo, renderer, fit)
                photo.image = bitmap
                photo.label = label
                if photo.parent:
                    photo.parent.label = label
            else:
                anchor = tuple(socket.node.location) if socket else (0, 0)
                result = create_photo(tree, anchor, bitmap, label, renderer, fit)
                if socket is None:
                    socket = make_target(tree, scene, renderer)
                tree.links.new(result, socket)
        except Exception:
            if world == original:
                for node in list(tree.nodes):
                    if node not in old_nodes:
                        tree.nodes.remove(node)
            raise


def activate(scene, node_name, renderer):
    original = scene.world
    if not original or not original.use_nodes or not target(original.node_tree, scene, renderer):
        raise ValueError("This World has no GreyBrowser camera backplate")
    node = original.node_tree.nodes.get(node_name)
    if node not in retained_photos(original.node_tree, renderer):
        raise ValueError("The saved backplate is unavailable")
    with WorldEdit(scene) as world:
        tree = world.node_tree
        photo = tree.nodes[node_name]
        result = photo.outputs[0]
        if renderer == "CYCLES":
            background = next((edge.to_node for edge in result.links if edge.to_node.type == "BACKGROUND"
                               and edge.to_node.parent == photo.parent), None)
            if background is None:
                raise ValueError("The saved backplate background was rewired")
            result = background.outputs[0]
        tree.links.new(result, target(tree, scene, renderer))
