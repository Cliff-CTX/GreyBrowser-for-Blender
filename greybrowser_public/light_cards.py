"""Native area lights with editable light maps."""

from dataclasses import dataclass

import bpy
import bmesh
from math import radians
from bpy.props import BoolProperty, PointerProperty, StringProperty
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from .control_binding import Control


TAG = "greybrowser_light_card"
SPHERE_TAG = "greybrowser_hdri_sphere"
PRESETS = [("REFLECT", "Reflections Only"), ("BOTH", "Lighting + Reflections"), ("LIGHT", "Lighting Only")]
MESH_TAG = "greybrowser_mesh_light_card"
AIM_NAME = "GreyBrowser Aim"
IMAGE_NODES = {"ShaderNodeTexImage", "OctaneRGBImage"}
FIELDS = {"CardPower": "Power", "CardWidth": "Width", "CardHeight": "Height", "CardTemperature": "Temperature (K)"}
guide_handler = None
FIELDS.update(SphereRotation="Rotation", SphereTilt="Tilt", SphereStrength="Strength")
guide_shader = None


def map_node(owner):
    if not owner or not owner.get(TAG) or not owner.node_tree:
        return None
    nodes = [node for node in owner.node_tree.nodes if node.bl_idname in IMAGE_NODES and node.get(TAG)]
    return nodes[0] if len(nodes) == 1 else None


def card_owner(obj):
    if obj and obj.type == "LIGHT":
        return obj.data
    if obj and obj.type == "MESH" and obj.get(MESH_TAG) and obj.material_slots:
        return obj.material_slots[0].material
    return None


def is_card(obj):
    return bool(map_node(card_owner(obj))) and not obj.get(SPHERE_TAG)


def is_sphere(obj):
    return bool(obj and obj.get(SPHERE_TAG) and map_node(card_owner(obj)))


def sphere_preset(controls):
    flags = {key: getattr(data, attr) for key, (data, attr) in controls.toggles.items()}
    return next((label for key, label in PRESETS
                 if flags.get("Diffuse") == (key != "REFLECT") and flags.get("Reflections") == (key != "LIGHT")), "Custom")


def set_preset(controls, key):
    for name, enabled in (("Diffuse", key != "REFLECT"), ("Reflections", key != "LIGHT")):
        data, attr = controls.toggles[name]
        setattr(data, attr, enabled)


def card_emission(image):
    kind = "OctaneTextureEmission" if image.bl_idname == "OctaneRGBImage" else "ShaderNodeEmission"
    node = next((edge.to_node for edge in image.outputs[0].links if edge.to_node.bl_idname == kind), None)
    return node


@dataclass
class CardControls:
    image: object
    fields: dict
    toggles: dict
    shapes: list


def controls_for(obj):
    owner = card_owner(obj)
    image = map_node(owner)
    if not image or not obj.is_editable:
        return None
    mesh = obj.type == "MESH"
    octane = image.bl_idname == "OctaneRGBImage"
    fields, toggles, shapes = {}, {}, []
    sphere = bool(obj.get(SPHERE_TAG))
    if not sphere and hasattr(obj, "greybrowser_light_guide"):
        toggles["Guide"] = (obj, "greybrowser_light_guide")
    if octane:
        if hasattr(getattr(obj, "octane", None), "camera_visibility"):
            toggles["Camera"] = (obj.octane, "camera_visibility")
    elif mesh:
        toggles["Camera"] = (obj, "visible_camera")
        toggles["Reflections"] = (obj, "visible_glossy")
    if owner.is_editable:
        if octane or mesh:
            emission = card_emission(image)
            if emission:
                socket = emission.inputs.get("Power" if octane else "Strength")
                if socket and not socket.is_linked:
                    fields["CardPower"] = Control(socket, minimum=0)
                if octane and mesh:
                    reflections = emission.inputs.get("Visible on specular")
                    if reflections and not reflections.is_linked:
                        toggles["Reflections"] = (reflections, "default_value")
        else:
            fields["CardPower"] = Control(owner, "energy", minimum=0)
            toggles["Blackbody"] = (owner, "use_temperature")
            if owner.use_temperature:
                property = owner.bl_rna.properties["temperature"]
                fields["CardTemperature"] = Control(owner, "temperature",
                                                    minimum=property.hard_min, maximum=property.hard_max)
    if sphere:
        if "CardPower" in fields:
            fields["SphereStrength"] = fields.pop("CardPower")
        if octane:
            emission = card_emission(image)
            diffuse = emission.inputs.get("Visible on diffuse") if emission and owner.is_editable else None
            if diffuse and not diffuse.is_linked:
                toggles["Diffuse"] = (diffuse, "default_value")
        else:
            toggles["Diffuse"] = (obj, "visible_diffuse")
        if obj.rotation_mode not in {"QUATERNION", "AXIS_ANGLE"}:
            for axis, key in ((2, "SphereRotation"), (0, "SphereTilt")):
                if not obj.lock_rotation[axis]:
                    fields[key] = Control(obj, "rotation_euler", axis, factor=radians(1))
    elif mesh:
        for axis, key in enumerate(("CardWidth", "CardHeight")):
            if not obj.lock_scale[axis]:
                fields[key] = Control(obj, "scale", axis, factor=-1 if obj.scale[axis] < 0 else 1, minimum=.0001)
    elif owner.is_editable and owner.type == "AREA":
        shapes = [(item.identifier, item.name) for item in owner.bl_rna.properties["shape"].enum_items]
        fields["CardWidth"] = Control(owner, "size", minimum=.0001)
        if owner.shape in {"RECTANGLE", "ELLIPSE"}:
            fields["CardHeight"] = Control(owner, "size_y", minimum=.0001)
    return CardControls(image, fields, toggles, shapes)


class GREYBROWSER_OT_LightCardSetting(bpy.types.Operator):
    bl_idname = "greybrowser.light_card_setting"
    bl_label = "Set Light Card Control"
    bl_options = {"INTERNAL", "UNDO"}

    setting: StringProperty(options={"SKIP_SAVE"})
    value: StringProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        obj = context.object
        controls = controls_for(obj)
        if not controls:
            return {"CANCELLED"}
        if self.setting == "SpherePreset" and is_sphere(obj) and self.value in dict(PRESETS):
            if not {"Diffuse", "Reflections"} <= controls.toggles.keys():
                return {"CANCELLED"}
            set_preset(controls, self.value)
        elif self.setting == "Shape" and self.value in {value for value, _ in controls.shapes}:
            if obj.data.shape == self.value:
                return {"CANCELLED"}
            obj.data.shape = self.value
        elif self.setting in controls.toggles:
            data, attribute = controls.toggles[self.setting]
            setattr(data, attribute, not getattr(data, attribute))
        else:
            return {"CANCELLED"}
        return {"FINISHED"}


def aim_constraint(obj):
    rule = obj.constraints.get(AIM_NAME)
    return rule if rule and rule.type == "TRACK_TO" else None


def valid_target(obj, target):
    while target:
        if target == obj:
            return False
        target = target.parent
    return True


def aim(obj, target):
    if not target or not valid_target(obj, target):
        raise ValueError("Choose a target outside the light card hierarchy")
    rule = aim_constraint(obj)
    if rule is None and obj.constraints.get(AIM_NAME):
        raise ValueError("The GreyBrowser Aim name is already in use by another constraint")
    if rule is None:
        rule = obj.constraints.new("TRACK_TO")
        rule.name = AIM_NAME
        rule.track_axis = "TRACK_NEGATIVE_Z"
        rule.up_axis = "UP_Y"
    rule.target = target


def forward_axis(matrix):
    return -matrix.col[2].to_3d().normalized()


def guide_lines(matrix, length):
    origin = matrix.translation
    axis = forward_axis(matrix)
    if not axis.length_squared:
        return []
    tip = origin + axis * length
    base = tip - axis * (length * 0.18)
    right = matrix.col[0].to_3d().normalized() * (length * 0.08)
    up = matrix.col[1].to_3d().normalized() * (length * 0.08)
    return [origin, tip, tip, base + right, tip, base - right, tip, base + up, tip, base - up]


def draw_direction_guide():
    global guide_shader
    context = bpy.context
    space = context.space_data
    if not space or space.type != "VIEW_3D" or not space.overlay.show_overlays or not space.overlay.show_extras:
        return
    obj = context.active_object
    if (not obj or not obj.greybrowser_light_guide or not is_card(obj)
            or not obj.select_get() or not obj.visible_get(viewport=space)):
        return
    matrix = obj.evaluated_get(context.evaluated_depsgraph_get()).matrix_world
    if obj.type == "MESH":
        width = max(matrix.col[index].to_3d().length for index in (0, 1))
    else:
        light = obj.data
        width = max(light.size, light.size_y) if light.shape in {"RECTANGLE", "ELLIPSE"} else light.size
    lines = guide_lines(matrix, max(0.1, width * 0.75))
    if not lines:
        return
    if guide_shader is None:
        guide_shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    batch = batch_for_shader(guide_shader, "LINES", {"pos": lines})
    guide_shader.bind()
    guide_shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
    guide_shader.uniform_float("lineWidth", 2.0)
    guide_shader.uniform_float("color", (0.25, 0.72, 1.0, 1.0))
    batch.draw(guide_shader)


def redraw_guide(_self, context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


def cycles_graph(tree, bitmap):
    geometry = tree.nodes.new("ShaderNodeNewGeometry")
    image = tree.nodes.new("ShaderNodeTexImage")
    image[TAG] = True
    image.image = bitmap
    image.extension = "EXTEND"
    image.location.x = 240
    emission = tree.nodes.new("ShaderNodeEmission")
    emission.location.x = 525
    output = tree.nodes.new("ShaderNodeOutputLight")
    output.location.x = 760
    tree.links.new(geometry.outputs["Parametric"], image.inputs["Vector"])
    tree.links.new(image.outputs["Color"], emission.inputs["Color"])
    tree.links.new(emission.outputs[0], output.inputs["Surface"])


def octane_graph(tree, bitmap, *, mesh=False):
    projection = tree.nodes.new("OctaneMeshUVProjection")
    image = tree.nodes.new("OctaneRGBImage")
    image[TAG] = True
    image.image = bitmap
    image.inputs["Legacy gamma"].default_value = 1.0
    image.location.x = 240
    emission = tree.nodes.new("OctaneTextureEmission")
    emission.location.x = 485
    emission.inputs["Surface brightness"].default_value = False
    material = tree.nodes.new("OctaneDiffuseMaterial")
    material.location.x = 730
    if mesh:
        emission.inputs["Power"].default_value = 5
        emission.inputs["Surface brightness"].default_value = True
        material.inputs["Diffuse"].default_value = (0, 0, 0)
    output = tree.nodes.new("OctaneEditorMaterialOutputNode" if mesh else "ShaderNodeOutputLight")
    output.location.x = 975
    tree.links.new(projection.outputs[0], image.inputs["Projection"])
    tree.links.new(image.outputs[0], emission.inputs["Texture"])
    tree.links.new(emission.outputs[0], material.inputs["Emission"])
    tree.links.new(material.outputs[0], output.inputs["Surface"])


def cycles_mesh_graph(material, bitmap):
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    uv = nodes.new("ShaderNodeTexCoord")
    image = nodes.new("ShaderNodeTexImage")
    image[TAG] = True
    image.image = bitmap
    image.extension = "EXTEND"
    image.location.x = 220
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Strength"].default_value = 5
    emission.location = (480, 0)
    geometry = nodes.new("ShaderNodeNewGeometry")
    geometry.location = (220, -320)
    transparent = nodes.new("ShaderNodeBsdfTransparent")
    transparent.location = (480, -220)
    facing = nodes.new("ShaderNodeMixShader")
    facing.location = (700, 0)
    output = nodes.new("ShaderNodeOutputMaterial")
    output.location.x = 920
    links.new(uv.outputs["UV"], image.inputs["Vector"])
    links.new(image.outputs["Color"], emission.inputs["Color"])
    links.new(geometry.outputs["Backfacing"], facing.inputs[0])
    links.new(emission.outputs[0], facing.inputs[1])
    links.new(transparent.outputs[0], facing.inputs[2])
    links.new(facing.outputs[0], output.inputs["Surface"])


def place_card(context, obj):
    target = context.object
    target_mesh = target and target.type == "MESH" and not target.get(MESH_TAG)
    center = target.matrix_world.translation.copy() if target_mesh else context.scene.cursor.location
    context.collection.objects.link(obj)
    obj.location = center + Vector((0, 0, 3))
    if target_mesh:
        aim(obj, target)
    for item in context.selected_objects:
        item.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj
    return obj


def create_visible(context, name, bitmap, renderer):
    card_name = name + " Light Card"
    material = bpy.data.materials.new(card_name)
    mesh = None
    obj = None
    try:
        material[TAG] = True
        material.use_nodes = True
        material.node_tree.nodes.clear()
        if renderer == "OCTANE":
            octane_graph(material.node_tree, bitmap, mesh=True)
        else:
            cycles_mesh_graph(material, bitmap)
        mesh = bpy.data.meshes.new(card_name)
        mesh.from_pydata([(-.5, -.5, 0), (-.5, .5, 0), (.5, .5, 0), (.5, -.5, 0)], [], [(0, 1, 2, 3)])
        uv = mesh.uv_layers.new(name="Light Map")
        for loop, coords in zip(uv.uv, ((0, 0), (0, 1), (1, 1), (1, 0))):
            loop.vector = coords
        mesh.materials.append(material)
        obj = bpy.data.objects.new(card_name, mesh)
        obj[MESH_TAG] = True
        obj.scale = (2, 2, 1)
        return place_card(context, obj)
    except Exception:
        if obj:
            bpy.data.objects.remove(obj, do_unlink=True)
        if mesh:
            bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(material)
        raise


def create(context, name, bitmap, shape, renderer="CYCLES"):
    if not context.collection or not context.collection.is_editable:
        raise ValueError("Select an editable collection for the new light card")
    if renderer == "OCTANE" and not bpy.types.Node.bl_rna_get_subclass_py("OctaneTextureEmission"):
        raise ValueError("Enable OctaneRender for Blender to create an Octane light card")
    if shape == "VISIBLE":
        return create_visible(context, name, bitmap, renderer)
    light = bpy.data.lights.new(name, "AREA")
    try:
        light[TAG] = True
        light.shape = shape
        light.energy = 300
        light.size = 2
        light.size_y = 2
        light.use_nodes = True
        tree = light.node_tree
        tree.nodes.clear()
        build = octane_graph if renderer == "OCTANE" else cycles_graph
        build(tree, bitmap)
    except Exception:
        bpy.data.lights.remove(light)
        raise
    obj = bpy.data.objects.new(name, light)
    if renderer == "OCTANE" and hasattr(getattr(obj, "octane", None), "camera_visibility"):
        # An Octane area light can occlude camera rays even from its unlit side.
        obj.octane.camera_visibility = False
    return place_card(context, obj)


def create_sphere(context, name, bitmap, renderer):
    if not context.collection or not context.collection.is_editable:
        raise ValueError("Select an editable collection")
    octane = renderer == "OCTANE"
    if octane and not bpy.types.Node.bl_rna_get_subclass_py("OctaneTextureEmission"):
        raise ValueError("Enable OctaneRender to create an Octane HDRI sphere")
    selected = list(context.selected_objects)
    center = context.scene.cursor.location.copy()
    if selected:
        center = sum((item.matrix_world.translation for item in selected), Vector()) / len(selected)
    label = "HDRI Sphere · " + name
    mesh = bpy.data.meshes.new(label)
    obj = bpy.data.objects.new(label, mesh)
    material = bpy.data.materials.new(label)
    try:
        bm = bmesh.new()
        try:
            bm.loops.layers.uv.new("UVMap")
            radius = 1.5 / context.scene.unit_settings.scale_length
            bmesh.ops.create_uvsphere(bm, u_segments=96, v_segments=48, radius=radius, calc_uvs=True)
            bmesh.ops.reverse_faces(bm, faces=list(bm.faces))
            for face in bm.faces:
                face.smooth = True
            bm.to_mesh(mesh)
        finally:
            bm.free()
        mesh.materials.append(material)
        material[TAG] = obj[MESH_TAG] = obj[SPHERE_TAG] = True
        material.use_nodes = True
        tree = material.node_tree
        tree.nodes.clear()
        if octane:
            octane_graph(tree, bitmap, mesh=True)
            emission = card_emission(map_node(material))
            emission.inputs["Visible on scattering volumes"].default_value = False
            obj.octane.camera_visibility = False
            obj.octane.shadow_visibility = False
        else:
            image = tree.nodes.new("ShaderNodeTexImage")
            image[TAG] = True
            image.image = bitmap
            emission = tree.nodes.new("ShaderNodeEmission")
            emission.location.x = 320
            output = tree.nodes.new("ShaderNodeOutputMaterial")
            output.location.x = 540
            tree.links.new(image.outputs["Color"], emission.inputs["Color"])
            tree.links.new(emission.outputs[0], output.inputs["Surface"])
        obj.visible_camera = obj.visible_shadow = False
        obj.visible_transmission = obj.visible_volume_scatter = False
        obj.display_type = "WIRE"
        obj.location = center
        controls = controls_for(obj)
        if not controls or not {"Diffuse", "Reflections"} <= controls.toggles.keys():
            raise ValueError("This renderer lacks HDRI sphere visibility controls")
        set_preset(controls, "REFLECT")
        context.collection.objects.link(obj)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        for item in selected:
            item.select_set(False)
        return obj
    except Exception:
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(material)
        raise


def replace(obj, bitmap):
    if not map_node(card_owner(obj)) or not obj.is_editable:
        raise ValueError("Select a GreyBrowser light card to replace its map")
    owner = card_owner(obj)
    if obj.type == "MESH":
        if owner.users > 1 or not owner.is_editable or obj.data.users > 1 or not obj.data.is_editable:
            slot = obj.material_slots[0]
            copy = owner.copy()
            slot.link = "OBJECT"
            slot.material = copy
            owner = copy
    elif owner.users > 1 or not owner.is_editable:
        obj.data = owner = owner.copy()
    map_node(owner).image = bitmap


class GREYBROWSER_LightAimPicker(bpy.types.PropertyGroup):
    card: PointerProperty(type=bpy.types.Object, options={"SKIP_SAVE"})
    target: PointerProperty(type=bpy.types.Object, name="Target", options={"SKIP_SAVE"},
                            poll=lambda self, target: valid_target(self.card, target))


class GREYBROWSER_OT_LightAim(bpy.types.Operator):
    bl_idname = "greybrowser.light_aim"
    bl_label = "Set Light Card Aim"
    bl_options = {"UNDO"}
    target: StringProperty(name="Target", options={"SKIP_SAVE"})
    card_name: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return is_card(context.object) and context.object.is_editable

    def invoke(self, context, event):
        obj = context.object
        self.card_name = obj.name
        draft = context.window_manager.greybrowser_light_aim
        draft.card = obj
        draft.target = None
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        draft = context.window_manager.greybrowser_light_aim
        self.layout.prop_search(draft, "target", context.scene, "objects")

    def cancel(self, context):
        draft = context.window_manager.greybrowser_light_aim
        draft.target = None
        draft.card = None

    def execute(self, context):
        draft = context.window_manager.greybrowser_light_aim
        obj = draft.card if self.card_name else context.object
        target = context.scene.objects.get(self.target) if self.target else draft.target
        self.cancel(context)
        if not is_card(obj) or not obj.is_editable or not target or context.scene.objects.get(target.name) != target:
            return {"CANCELLED"}
        try:
            aim(obj, target)
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class GREYBROWSER_OT_LightAimTarget(bpy.types.Operator):
    bl_idname = "greybrowser.light_aim_target"
    bl_label = "Create Aim Target"
    bl_options = {"UNDO"}

    def execute(self, context):
        obj = context.object
        if not is_card(obj) or not obj.is_editable or not context.collection or not context.collection.is_editable:
            return {"CANCELLED"}
        matrix = obj.evaluated_get(context.evaluated_depsgraph_get()).matrix_world
        axis = forward_axis(matrix)
        if not axis.length_squared:
            self.report({"ERROR"}, "The light card needs a nonzero Z scale")
            return {"CANCELLED"}
        target = bpy.data.objects.new(obj.name + " Aim", None)
        try:
            context.collection.objects.link(target)
            target.location = matrix.translation + 3.0 * axis
            aim(obj, target)
        except (RuntimeError, ValueError) as error:
            bpy.data.objects.remove(target, do_unlink=True)
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class GREYBROWSER_OT_LightClearAim(bpy.types.Operator):
    bl_idname = "greybrowser.light_clear_aim"
    bl_label = "Clear Aim"
    bl_options = {"UNDO"}

    def execute(self, context):
        obj = context.object
        rule = aim_constraint(obj) if is_card(obj) and obj.is_editable else None
        if not rule:
            return {"CANCELLED"}
        matrix = obj.evaluated_get(context.evaluated_depsgraph_get()).matrix_world.copy()
        obj.constraints.remove(rule)
        obj.matrix_world = matrix
        return {"FINISHED"}


def draw_controls(layout, obj):
    image = map_node(card_owner(obj))
    if is_sphere(obj):
        controls = controls_for(obj)
        if not controls:
            return
        if {"Diffuse", "Reflections"} <= controls.toggles.keys():
            current = sphere_preset(controls)
            for key, label in PRESETS:
                op = layout.operator("greybrowser.light_card_setting", text=label, depress=current == label)
                op.setting, op.value = "SpherePreset", key
        for field, control in controls.fields.items():
            layout.prop(control.data, control.attribute, index=control.axis if control.axis is not None else -1,
                        text=FIELDS[field])
        for label, (data, prop) in controls.toggles.items():
            layout.prop(data, prop, text=label)
        layout.prop(image, "image", text="HDRI")
        return
    mesh = obj.type == "MESH"
    if image.bl_idname == "OctaneRGBImage":
        emission = card_emission(image)
        if emission:
            layout.prop(emission.inputs["Power"], "default_value", text="Power")
            if mesh:
                layout.prop(obj.octane, "camera_visibility")
                layout.prop(emission.inputs["Visible on specular"], "default_value", text="Light in Reflections")
    elif mesh:
        emission = card_emission(image)
        if emission:
            layout.prop(emission.inputs["Strength"], "default_value", text="Power")
        layout.prop(obj, "visible_camera", text="Camera Visibility")
        layout.prop(obj, "visible_glossy", text="Light in Reflections")
    else:
        layout.prop(obj.data, "energy", text="Power")
        layout.prop(obj.data, "use_temperature", text="Blackbody")
        if obj.data.use_temperature:
            layout.prop(obj.data, "temperature")
    if mesh:
        row = layout.row(align=True)
        row.prop(obj, "scale", index=0, text="Width")
        row.prop(obj, "scale", index=1, text="Height")
    else:
        layout.prop(obj.data, "shape")
        layout.prop(obj.data, "size")
        if obj.data.shape in {"RECTANGLE", "ELLIPSE"}:
            layout.prop(obj.data, "size_y")
    layout.prop(image, "image", text="Light Map")
    layout.prop(obj, "greybrowser_light_guide")
    rule = aim_constraint(obj)
    row = layout.row(align=True)
    row.operator("greybrowser.light_aim", text=rule.target.name if rule and rule.target else "Aim At…",
                 icon="EYEDROPPER", translate=False)
    row.operator("greybrowser.light_aim_target", text="", icon="EMPTY_AXIS")
    if rule:
        row.operator("greybrowser.light_clear_aim", text="", icon="X")


class GREYBROWSER_PT_LightCard(bpy.types.Panel):
    bl_label = "GreyBrowser Lighting"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        return is_card(context.object) or is_sphere(context.object)

    def draw(self, context):
        draw_controls(self.layout, context.object)


class GREYBROWSER_PT_LightCardViewport(bpy.types.Panel):
    bl_label = "Lighting"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "GreyBrowser"

    @classmethod
    def poll(cls, context):
        return is_card(context.object) or is_sphere(context.object)

    def draw(self, context):
        draw_controls(self.layout, context.object)


def register_controls():
    global guide_handler
    bpy.types.WindowManager.greybrowser_light_aim = PointerProperty(type=GREYBROWSER_LightAimPicker)
    bpy.types.Object.greybrowser_light_guide = BoolProperty(
        name="Direction Guide", description="Show the selected card's direction in the 3D View",
        default=True, update=redraw_guide)
    if not bpy.app.background:
        guide_handler = bpy.types.SpaceView3D.draw_handler_add(draw_direction_guide, (), "WINDOW", "POST_VIEW")


def unregister_controls():
    global guide_handler, guide_shader
    if guide_handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(guide_handler, "WINDOW")
        guide_handler = None
    guide_shader = None
    del bpy.types.Object.greybrowser_light_guide
    del bpy.types.WindowManager.greybrowser_light_aim


classes = (GREYBROWSER_LightAimPicker, GREYBROWSER_OT_LightAim, GREYBROWSER_OT_LightAimTarget,
           GREYBROWSER_OT_LightClearAim, GREYBROWSER_OT_LightCardSetting,
           GREYBROWSER_PT_LightCard, GREYBROWSER_PT_LightCardViewport)
