"""Route browser actions and apply resolved assets to Blender data."""

from dataclasses import dataclass
from time import monotonic

import bmesh
import bpy
import numpy as np

from . import asset_records, light_cards, material_import, octane_shader, shader
from .material_import import build as build


@dataclass(frozen=True)
class Action:
    mode: str
    label: str
    projection: str = ""
    icon: str = "NONE"


APPLY = Action("APPLY", "Apply")
ADD = Action("ADD", "Add Material")
PASTE = Action("PASTE", "Paste into Active Material")
TEXTURE = Action("TEXTURE", "Add Image Node")
OCTANE_IMAGES = {
    "OCTANE_RGB": ("Octane RGB Image", "OctaneRGBImage"),
    "OCTANE_GRAY": ("Octane Grayscale Image", "OctaneGreyscaleImage"),
}
TEXTURE_MODES = {TEXTURE.mode, *OCTANE_IMAGES}
WORLD = Action("WORLD", "Use as World", icon="WORLD")
REPLACE_WORLD = Action("REPLACE_WORLD", "Replace World Image", icon="WORLD")
RECTANGLE = Action("LIGHT_RECTANGLE", "Rectangular Light Card", icon="LIGHT_AREA")
DISC = Action("LIGHT_DISK", "Disc Light Card", icon="LIGHT_AREA")
REPLACE_LIGHT = Action("REPLACE_LIGHT", "Replace Light Map", icon="LIGHT_AREA")
VISIBLE_CARD = Action("LIGHT_VISIBLE", "Visible Light Card", icon="MESH_PLANE")
MATERIAL_PIE = (Action("APPLY", "Apply UV", "UV"), ADD, PASTE,
                Action("APPLY", "Apply Object Triplanar", "OBJECT"),
                Action("APPLY", "Apply Shared Triplanar", "SHARED"))
OCTANE_PROJECTION_ACTIONS = tuple(Action("APPLY", f"Apply {label}", mode)
                                  for mode, label, _ in octane_shader.ADDITIONAL_PROJECTIONS)
ENVIRONMENT_PIE = (WORLD, REPLACE_WORLD, RECTANGLE, DISC, REPLACE_LIGHT, VISIBLE_CARD)
ENVIRONMENT_MODES = frozenset(action.mode for action in ENVIRONMENT_PIE)
MATERIAL_MODES = frozenset(action.mode for action in (APPLY, ADD, PASTE))


def next_click(previous, target, event, threshold_ms):
    now = monotonic()
    x, y = event.mouse_x, event.mouse_y
    if (previous and previous[0] == target and (now - previous[1]) * 1000 <= threshold_ms
            and max(abs(x - previous[2]), abs(y - previous[3])) <= 10):
        return None
    return (target, now, x, y)


def primary(asset):
    if asset["section"] in asset_records.ENVIRONMENT_SECTIONS:
        return RECTANGLE if asset.get("area_light") else WORLD
    return TEXTURE if asset["section"] == "textures" else APPLY


def footer(asset, renderer="CYCLES"):
    if asset.get("remote"):
        return (primary(asset),)
    if asset["section"] in asset_records.ENVIRONMENT_SECTIONS:
        return ENVIRONMENT_PIE[2:] if asset.get("area_light") else ENVIRONMENT_PIE[:2]
    if asset["section"] == "textures":
        if renderer == "OCTANE":
            return (TEXTURE, *(Action(mode, label) for mode, (label, _) in OCTANE_IMAGES.items()))
        return (TEXTURE,)
    return (APPLY, ADD, PASTE)


def operator_arguments(asset, mode, projection="", resolution="", *, allow_download=True):
    properties = {"asset_id": asset["_key"], "mode": mode, "resolution": resolution}
    if allow_download and asset.get("remote"):
        return "poly_start", dict(properties, projection=projection)
    if mode in ENVIRONMENT_MODES:
        return "use_as_world", properties
    return "import_asset", dict(properties, projection=projection)


def run(asset, mode, projection="", resolution="", *, allow_download=True):
    name, properties = operator_arguments(asset, mode, projection, resolution, allow_download=allow_download)
    # Python dispatch needs to request Undo explicitly. Native UI buttons do this themselves.
    return getattr(bpy.ops.greybrowser, name)("EXEC_DEFAULT", True, **properties)


def draw(layout, asset, action, resolution=""):
    name, properties = operator_arguments(asset, action.mode, action.projection, resolution)
    remote = asset.get("remote")
    label = f"Download & {action.label}" if remote else action.label
    if action.mode in OCTANE_IMAGES:
        layout = layout.row(align=True)
        layout.operator_context = "INVOKE_DEFAULT"
    op = layout.operator("greybrowser." + name, text=label, icon="NONE" if remote else action.icon)
    for key, value in properties.items():
        setattr(op, key, value)


def texture_target(context):
    obj = context.object
    space = context.space_data
    if space and space.type == "NODE_EDITOR":
        target = space.edit_tree
    else:
        material = obj.active_material if obj else None
        target = material.node_tree if material else None
    if not target or target.bl_idname != "ShaderNodeTree":
        raise ValueError("Open a shader tree or select an object with a node material")
    if not target.is_editable:
        raise ValueError("The shader tree is read-only")
    return target


def insert_texture(context, asset, images, mode=TEXTURE.mode, color_treatment="AUTO"):
    target = texture_target(context)
    if not images:
        raise ValueError("No image found for this texture")
    rank = {".exr": 0, ".hdr": 1, ".tif": 2, ".tiff": 2, ".png": 3, ".jpg": 4}
    path = next((path for path in images if path.name == asset.get("sequence")), None)
    path = path or min(images, key=lambda path: (rank.get(path.suffix.lower(), 9), path.name))
    native = mode in OCTANE_IMAGES
    kind = OCTANE_IMAGES[mode][1] if native else "ShaderNodeTexImage"
    if native and not bpy.types.Node.bl_rna_get_subclass_py(kind):
        raise ValueError("Enable OctaneRender for Blender to add Octane image nodes")
    role = asset.get("role")
    non_color = color_treatment == "DATA" or (color_treatment == "AUTO" and (
        mode == "OCTANE_GRAY" or bool(role and role not in shader.COLOR_MAPS)))
    space = None
    if not non_color and (native or role in shader.COLOR_MAPS or color_treatment == "COLOR"):
        space = "Linear Rec.709" if path.suffix.casefold() in {".hdr", ".exr"} else "sRGB"
    bitmap = shader.image(path, non_color=non_color, color_space=space)
    x = max((node.location_absolute.x + node.width for node in target.nodes), default=-100)
    node = target.nodes.new(kind)
    try:
        node.location = (x + 100, 0)
        node.label = asset["name"]
        if native:
            octane_shader.set_image(node, bitmap)
        else:
            node.image = bitmap
    except Exception:
        target.nodes.remove(node)
        raise
    return node


def paste_material(context, prepared):
    obj = context.object
    if not obj or not obj.active_material or not obj.active_material.node_tree:
        raise ValueError("Select an object with an active node material")
    target = obj.active_material.node_tree
    if not target.is_editable:
        raise ValueError("The active material is read-only")
    original_nodes = set(target.nodes)
    try:
        prepared.build(target, context.scene)
    except Exception:
        for node in list(target.nodes):
            if node not in original_nodes:
                target.nodes.remove(node)
        raise


def apply_target_error(obj):
    if not obj or not hasattr(obj.data, "materials"):
        return "Select an object that supports materials"
    if not obj.is_editable:
        return "Select an editable object to apply the material"
    if obj.type == "MESH" and obj.mode == "EDIT" and (obj.data.users > 1 or not obj.data.is_editable):
        return "To apply to selected faces, make the mesh editable and single-user in Object Mode"
    return ""


def selected_faces(obj):
    if issue := apply_target_error(obj):
        raise ValueError(issue)
    if obj.type != "MESH" or obj.mode != "EDIT":
        return None
    mesh_faces = bmesh.from_edit_mesh(obj.data).faces
    mesh_faces.index_update()
    faces = [face.index for face in mesh_faces if face.select and not face.hide]
    if not faces:
        raise ValueError("Select faces on the active mesh")
    return faces


def assign_material(obj, material, faces):
    if obj.mode == "OBJECT" and (obj.data.users > 1 or not obj.data.is_editable):
        obj.data = obj.data.copy()
    if obj.type != "MESH" or (obj.mode != "OBJECT" and faces is None):
        if obj.material_slots:
            obj.active_material = material
        else:
            obj.data.materials.append(material)
        return
    index = next((i for i, slot in enumerate(obj.material_slots) if slot.material == material), None)
    if index is None:
        if faces is None and obj.material_slots:
            obj.active_material = material
            index = obj.active_material_index
        else:
            obj.data.materials.append(material)
            index = len(obj.material_slots) - 1
    obj.active_material_index = index
    if faces is not None:
        # Appending a slot can rebuild the edit mesh and invalidate the old faces.
        mesh_faces = bmesh.from_edit_mesh(obj.data).faces
        mesh_faces.ensure_lookup_table()
        for face_index in faces:
            mesh_faces[face_index].material_index = index
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    else:
        polygons = obj.data.polygons
        polygons.foreach_set("material_index", np.full(len(polygons), index, dtype=np.int32))
        obj.data.update()


def import_asset(context, root, asset, files, mode, projection, renderer="CYCLES", octane_model="UNIVERSAL",
                 *, color_treatment="AUTO", use_browser_mapping=True,
                 cycles_displacement="BUMP"):
    if mode in TEXTURE_MODES:
        insert_texture(context, asset, files.paths(), mode, color_treatment)
        return
    prepared = material_import.prepare(
        context, root, asset, files, mode, projection, renderer, octane_model,
        use_browser_mapping=use_browser_mapping,
        cycles_displacement=cycles_displacement,
    )
    if prepared.mode == "PASTE":
        paste_material(context, prepared)
        return prepared.octane_model if prepared.renderer == "OCTANE" else None
    faces = selected_faces(context.object) if prepared.mode == "APPLY" else None
    material = prepared.find_reusable(context.scene)
    created = None
    try:
        if material is None:
            material = created = bpy.data.materials.new(prepared.asset["name"])
            material.use_nodes = True
            material.node_tree.nodes.clear()
            prepared.build(material.node_tree, context.scene)
            prepared.stamp(material)
        if prepared.mode == "APPLY":
            assign_material(context.object, material, faces)
        else:
            material.use_fake_user = True
    except Exception:
        if created and not created.users:
            bpy.data.materials.remove(created)
        raise
    return prepared.octane_model if prepared.renderer == "OCTANE" else None


def apply_environment(context, asset, path, mode, renderer="CYCLES"):
    if mode in {WORLD.mode, REPLACE_WORLD.mode}:
        if asset.get("area_light"):
            raise ValueError("Use this area light map on a light card")
        if renderer == "OCTANE":
            if not bpy.types.Node.bl_rna_get_subclass_py("OctaneTextureEnvironment"):
                raise ValueError("Enable OctaneRender for Blender to use an Octane environment")
            octane_shader.world_image(context.scene, shader.image(path), replace=mode == REPLACE_WORLD.mode)
            return
        set_image = shader.use_world_image if mode == WORLD.mode else shader.replace_world_image
        set_image(context.scene, shader.image(path))
        return
    if context.mode != "OBJECT":
        raise ValueError("Light card actions are available in Object Mode")
    bitmap = shader.image(path)
    if mode == REPLACE_LIGHT.mode:
        light_cards.replace(context.object, bitmap)
    else:
        light_cards.create(context, asset["name"], bitmap, mode.removeprefix("LIGHT_"), renderer)
