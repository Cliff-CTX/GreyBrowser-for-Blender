"""Selection-aware adjustments to GreyBrowser's generated mapping nodes."""

from collections import defaultdict
from dataclasses import dataclass
from math import atan2, degrees, hypot, isclose, isfinite, pi, radians

import bmesh
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty

from . import asset_actions, gizmo_readout, lighting_controls, octane_shader, shader


SCOPES = (
    ("SHARED", "All Uses of These Materials", "Edit the materials everywhere they are assigned"),
    ("SELECTION", "Selected Objects or Faces Only", "Copy shared materials when the selection needs its own mapping"),
)
PROJECTIONS = (
    ("KEEP", "Keep Current", "Leave each material's projection as it is"),
    ("UV", "UV", "Use mesh UVs"),
    ("OBJECT", "Triplanar", "Project along object-local axes"),
    ("SHARED", "Shared Triplanar", "Project from the scene's GreyBrowser Projection object"),
)
OCTANE_PROJECTIONS = (*PROJECTIONS[:3],
                      ("SHARED", "Shared Triplanar", "Project in world space across objects"),
                      *octane_shader.ADDITIONAL_PROJECTIONS)


def projection_items(self, context):
    octane_only = getattr(self, "octane_only", None)
    if octane_only is None:
        selected = selected_materials(context or bpy.context, octane=True)
        octane_only = bool(selected) and all(material.get("greybrowser_renderer") == "OCTANE" for material in selected)
    return OCTANE_PROJECTIONS if octane_only else PROJECTIONS


@dataclass(frozen=True)
class MappingChoice:
    property: str
    label: str
    current: str
    options: tuple


def projection_choice(mappings):
    current = tuple(projection_mode(mapping) for mapping in mappings)
    modes = set(current)
    label = ("Mixed" if len(modes) > 1 else
             next((label for key, label, _ in OCTANE_PROJECTIONS if key in modes), "Custom"))
    options = OCTANE_PROJECTIONS if all(is_octane(mapping) for mapping in mappings) else PROJECTIONS
    allowed = []
    for option in options[1:]:
        destination = option[0]
        if all(mode == destination for mode in current):
            continue
        try:
            for mapping, mode in zip(mappings, current):
                if mode != destination:
                    validate_projection(mapping, destination)
        except ValueError:
            continue
        allowed.append(option)
    return MappingChoice("projection", "Projection", label, tuple(allowed))


def border_controls(mapping, axis):
    if is_octane(mapping):
        return octane_shader.mapping_border_controls(mapping, axis) if axis else []
    return [] if axis else shader.mapping_border_controls(mapping)


def border_choices(mappings):
    choices = []
    for axis, prop, label, options in (("", "border", "Image Border", shader.BORDERS),
                                       ("U", "border_u", "Octane Border U", octane_shader.BORDERS),
                                       ("V", "border_v", "Octane Border V", octane_shader.BORDERS)):
        controls = [control for mapping in mappings for control in border_controls(mapping, axis)]
        if not controls:
            continue
        values = {control.get() for control in controls}
        current = next(iter(values)) if len(values) == 1 else "Mixed"
        editable = options[1:] if not any(control.driven for control in controls) else ()
        choices.append(MappingChoice(prop, label, current.title() if not axis else current, editable))
    return choices


FIELDS = (("Scale", "Texture Size", "NONE", 1.0),
          ("Location", "Position", "NONE", 0.0),
          ("Rotation", "Rotation", "ANGLE", 0.0))


def mapping_axes(field, uv):
    if not uv:
        return tuple(enumerate("XYZ"))
    return ((2, ""),) if field == "Rotation" else ((0, "U"), (1, "V"))


@dataclass
class Assignment:
    obj: object
    slot_index: int
    faces: list[int] | None = None
    other_faces: bool = False


def selected_materials(context, *, octane=False):
    """Include only editable mapped materials and keep all their selected assignments."""
    selected = defaultdict(list)
    edit = context.mode == "EDIT_MESH"
    objects = context.objects_in_mode if edit else getattr(context, "selected_objects", ())
    if not objects and context.object and not edit and context.object.mode == "OBJECT":
        objects = (context.object,)
    eligible = {}
    for obj in objects or ():
        if not obj.is_editable or (not edit and obj.mode != "OBJECT"):
            continue
        slots = obj.material_slots
        if edit:
            faces_by_slot = defaultdict(list)
            outside = set()
            faces = bmesh.from_edit_mesh(obj.data).faces
            faces.index_update()
            for face in faces:
                if face.select and not face.hide:
                    faces_by_slot[face.material_index].append(face.index)
                else:
                    outside.add(face.material_index)
            outside = {slots[index].material for index in outside if index < len(slots)}
            indices = faces_by_slot
        else:
            indices = (obj.active_material_index,)
        for index in indices:
            material = slots[index].material if index < len(slots) else None
            if material not in eligible:
                eligible[material] = bool(material and material.is_editable
                                          and (octane or material.get("greybrowser_renderer") != "OCTANE")
                                          and shader.size_mapping(material, allow_driven=True))
            if eligible[material]:
                selected[material].append(Assignment(obj, index, faces_by_slot[index] if edit else None,
                                                      edit and material in outside))
    return selected


def selection_key(selected):
    return {material.as_pointer(): {(a.obj.as_pointer(), a.slot_index,
                                     frozenset(a.faces) if a.faces else None)
                                    for a in assignments}
            for material, assignments in selected.items()}


def needs_copy(material, assignments):
    slots = set()
    for a in assignments:
        slot = a.obj.material_slots[a.slot_index]
        if a.other_faces:
            return True
        if slot.link == "DATA":
            if a.obj.data.users > 1:
                return True
            slots.add((a.obj.data, a.slot_index))
        else:
            slots.add((a.obj, a.slot_index))
    return material.users - int(material.use_fake_user) > len(slots)


def isolate(material, assignments):
    copy = material.copy()
    copy.use_fake_user = False
    copy["greybrowser_unique"] = True
    edit_slots = {}
    for a in assignments:
        obj = a.obj
        if a.faces is None:
            slot = obj.material_slots[a.slot_index]
            if slot.link == "DATA" and (obj.data.users > 1 or not obj.data.is_editable):
                slot.link = "OBJECT"
            slot.material = copy
        else:
            if obj not in edit_slots:
                obj.data.materials.append(copy)
                edit_slots[obj] = len(obj.material_slots) - 1
            faces = bmesh.from_edit_mesh(obj.data).faces
            faces.ensure_lookup_table()
            for index in a.faces:
                faces[index].material_index = edit_slots[obj]
    for obj, index in edit_slots.items():
        obj.active_material_index = index
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    return copy


def validate_scope(selected, scope):
    if scope != "SELECTION":
        return
    for assignments in selected.values():
        for a in assignments:
            if a.faces is not None and (not a.obj.data.is_editable or a.obj.data.users > 1):
                raise ValueError("Selected faces need editable, single-user mesh data")


def is_octane(mapping):
    return mapping.bl_idname == "Octane3DTransformation"


def transform_control(mapping, field):
    renderer = octane_shader if is_octane(mapping) else shader
    return renderer.transform_control(mapping, field)


def values(mapping, field):
    return transform_control(mapping, field).get()


def projection_mode(mapping):
    renderer = octane_shader if is_octane(mapping) else shader
    return renderer.projection_mode(mapping)


def validate_projection(mapping, destination):
    if is_octane(mapping):
        octane_shader.projection_plan(mapping, destination)
    else:
        if destination in octane_shader.PROJECTION_NODES:
            raise ValueError("This projection requires an Octane material")
        shader.projection_plan(mapping, destination)


def scalar_controls(mapping, field, units):
    if is_octane(mapping):
        return octane_shader.mapping_scalar_controls(mapping, field)
    return shader.mapping_scalar_controls(mapping, field, units)


def scalar_target(field, initial, amount, absolute):
    if field == "Blend" and not absolute:
        return max(0, min(1, initial+amount))
    return amount


def writable_scalar_controls(mapping, field, units):
    controls = scalar_controls(mapping, field, units)
    if any(control.driven for control in controls):
        raise ValueError(f"{SCALAR_FIELDS[field]} is driven by another node")
    return controls


def shader_edits(mapping, units, border, octane_borders, blend, height, relative_blend):
    octane = is_octane(mapping)
    edits = []
    borders = zip("UV", octane_borders) if octane else (("", border),)
    for axis, token in borders:
        if token == "KEEP":
            continue
        value = octane_shader.BORDER_VALUES[token] if octane else token
        for control in border_controls(mapping, axis):
            if control.driven:
                raise ValueError(f"Border mode {axis} is driven by another node")
            if control.get() != value:
                edits.append((control.data, control.attribute, value))
    for field, amount, absolute in (("Blend", blend, not relative_blend), ("Height", height, True)):
        if amount is None:
            continue
        tolerance = (1e-5 if octane else 1e-6) if field == "Blend" else 1e-8
        for control in writable_scalar_controls(mapping, field, units):
            value = control.encode(scalar_target(field, control.get(), amount, absolute))
            if not isclose(getattr(control.data, control.attribute), value, abs_tol=tolerance):
                edits.append((control.data, control.attribute, value))
    return edits


def apply_changes(context, selected, scope, changes, projection="KEEP", *,
                  border="KEEP", blend=None, relative_blend=False, displacement=None, octane_borders=("KEEP", "KEEP")):
    validate_scope(selected, scope)
    units = context.scene.unit_settings.scale_length * 1000
    height = None if displacement is None else displacement * units
    prepared = []
    # Validate all materials before modifying any sockets or assignments.
    for material, assignments in selected.items():
        mapping = shader.size_mapping(material, allow_driven=True)
        try:
            fields = changes(mapping)
            for socket in fields:
                if transform_control(mapping, socket).driven:
                    raise ValueError(f"{socket} is driven by another node")
            convert = projection != "KEEP" and projection != projection_mode(mapping)
            if convert:
                validate_projection(mapping, projection)
            adjust_shader = bool(shader_edits(mapping, units, border, octane_borders, None if convert else blend,
                                              height, relative_blend))
        except ValueError as error:
            raise ValueError(f"{material.name}: {error}") from error
        if fields or convert or adjust_shader:
            prepared.append((material, assignments, fields, convert, adjust_shader))
    for material, assignments, fields, convert, adjust_shader in prepared:
        if scope == "SELECTION" and needs_copy(material, assignments):
            material = isolate(material, assignments)
        mapping = shader.size_mapping(material, allow_driven=True)
        if convert:
            if is_octane(mapping):
                octane_shader.apply_projection(mapping, projection)
            else:
                shader.apply_projection(mapping, projection, context.scene)
            material["greybrowser_unique"] = True
        for socket, channel in fields.items():
            control = transform_control(mapping, socket)
            control.data.default_value = control.encode(channel)
        if is_octane(mapping) and fields.keys() & {"Location", "Rotation"}:
            material["greybrowser_unique"] = True
        for data, attribute, value in shader_edits(mapping, units, border, octane_borders,
                                                    blend, height, relative_blend):
            setattr(data, attribute, value)
        if adjust_shader or any(transform_control(mapping, field).driven for field, *_ in FIELDS):
            material["greybrowser_unique"] = True
        shader.refresh_mapping_signature(material, mapping)
    if prepared:
        capture_edit_undo(context)
    return len(prepared)


def capture_edit_undo(context):
    if context.mode == "EDIT_MESH":
        # A detached ID invalidates the global snapshot alongside native mesh undo.
        marker = bpy.data.materials.new("GreyBrowser Undo Snapshot")
        bpy.data.materials.remove(marker)


def linked_size(channel, index, value, axes=3):
    baseline = channel[index]
    if not baseline:
        raise ValueError("This axis starts at zero. Turn off Link XYZ to set its size first.")
    factor = value/baseline
    scaled = tuple(component*factor if axis < axes else component for axis, component in enumerate(channel))
    if any(not isfinite(component) or abs(component) > 1e30 for component in scaled):
        raise ValueError("Linked texture size is out of range.")
    return scaled


mapping_feedback = {}
last_gizmo_click = None
SCALAR_FIELDS = {"Blend": "Triplanar Blend", "Height": "Displacement (mm)"}


def scalar_preview_channels(mapping, field, units):
    for control in writable_scalar_controls(mapping, field, units):
        initial = control.get()
        original = getattr(control.data, control.attribute)

        def convert(amount, absolute, initial=initial, control=control):
            return control.encode(scalar_target(field, initial, amount, absolute))

        yield control, original, convert


def interactive_channel(starting, field, axis, amount, absolute, linked, direction, size_axes=3):
    if field == "Scale":
        if absolute and amount == 0:
            raise ValueError("Texture size cannot be zero")
        if linked:
            return (linked_size(starting, axis, amount, size_axes) if absolute else
                    tuple(value*amount if index < size_axes else value for index, value in enumerate(starting)))
        value = amount if absolute else starting[axis] * amount
        if value == 0:
            raise ValueError("Texture size cannot be zero")
    else:
        value = amount if absolute else starting[axis] + amount * direction
    result = list(starting)
    result[axis] = value
    return result


def mapping_preview_channel(mapping, field, axis, linked, directional, size_axes):
    control = transform_control(mapping, field)
    if control.driven:
        raise ValueError(f"{field} is driven by another node")
    original = tuple(control.data.default_value)
    starting = control.get()
    direction = control.direction if directional else 1

    def convert(amount, absolute):
        channel = interactive_channel(starting, field, axis, amount, absolute, linked, direction, size_axes)
        return control.encode(channel)

    return control, original, convert


class NumberPreview:
    def __init__(self):
        self.channels = []
        self.temporary = []

    def prepare(self, selected, scope, field, axis, linked=True, directional=False, units=1000, size_axes=3):
        def channels(mapping):
            if field in SCALAR_FIELDS:
                return list(scalar_preview_channels(mapping, field, units))
            return [mapping_preview_channel(mapping, field, axis, linked, directional, size_axes)]

        validate_scope(selected, scope)
        for material, assignments in selected.items():
            mapping = shader.size_mapping(material, allow_driven=True)
            targets = channels(mapping)
            if not targets:
                continue
            if scope == "SELECTION" and needs_copy(material, assignments):
                active = {a.obj: a.obj.active_material_index for a in assignments}
                slot_links = [(a, a.obj.material_slots[a.slot_index].link) for a in assignments if a.faces is None]
                copy = isolate(material, assignments)
                self.temporary.append((copy, material, assignments, active, slot_links))
                targets = channels(shader.size_mapping(copy, allow_driven=True))
            self.channels.extend(targets)
        if not self.channels:
            raise ValueError("The selection has no applicable mapping controls")

    def update(self, value, absolute=False):
        edits = [(control, convert(value, absolute)) for control, _, convert in self.channels]
        for control, channel in edits:
            setattr(control.data, control.attribute, channel)

    def restore(self):
        for control, original, _ in self.channels:
            setattr(control.data, control.attribute, original)
        self.channels.clear()
        for copy, material, assignments, active, slot_links in reversed(self.temporary):
            edit_objects = set()
            for assignment in assignments:
                if assignment.faces is not None:
                    edit_objects.add(assignment.obj)
                    faces = bmesh.from_edit_mesh(assignment.obj.data).faces
                    faces.ensure_lookup_table()
                    for index in assignment.faces:
                        faces[index].material_index = assignment.slot_index
            for obj in edit_objects:
                index = next(i for i, slot in enumerate(obj.material_slots) if slot.material == copy)
                obj.data.materials.pop(index=index)
                bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
            for assignment, link in slot_links:
                slot = assignment.obj.material_slots[assignment.slot_index]
                slot.material = material
                slot.link = link
            for obj, index in active.items():
                obj.active_material_index = index
            bpy.data.materials.remove(copy)
        self.temporary.clear()


def prepare_mapping_model(self, context, selected):
    self.targets = selection_key(selected)
    self.mixed = set()
    self.driven = set()
    self.initializing = True
    self.linked_size_axis = "NONE"
    mappings = [shader.size_mapping(material, allow_driven=True) for material in selected]
    self.octane_only = all(is_octane(mapping) for mapping in mappings)
    self.projection = "KEEP"
    self.border = self.border_u = self.border_v = "KEEP"
    self.change_blend = self.change_displacement = False
    self.projection_choice = projection_choice(mappings)
    self.border_choices = border_choices(mappings)
    units = context.scene.unit_settings.scale_length * 1000
    blend_controls = [control for mapping in mappings for control in scalar_controls(mapping, "Blend", units)]
    height_controls = [control for mapping in mappings for control in scalar_controls(mapping, "Height", units)]
    blends = {round(control.get(), 5) for control in blend_controls}
    heights = {round(control.get(), 5) for control in height_controls}
    self.has_displacement = bool(heights)
    self.blend_mixed = len(blends) > 1
    self.has_blend = bool(blends)
    self.editable_blend = self.has_blend and not any(control.driven for control in blend_controls)
    self.height_mixed = len(heights) > 1
    self.editable_height = self.has_displacement and not any(control.driven for control in height_controls)
    self.blend = next(iter(blends)) if len(blends) == 1 else 0.2
    self.displacement_mm = next(iter(heights)) if len(heights) == 1 else 10.0
    for socket, *_ in FIELDS:
        controls = [transform_control(mapping, socket) for mapping in mappings]
        samples = [control.get() for control in controls]
        if any(control.driven for control in controls):
            self.driven.add(socket)
        for index, axis in enumerate("xyz"):
            name = f"{socket.lower()}_{axis}"
            first = samples[0][index]
            setattr(self, name, first)
            setattr(self, f"change_{name}", False)
            if any(not isclose(sample[index], first, rel_tol=1e-5, abs_tol=1e-6) for sample in samples):
                self.mixed.add(name)
    self.initializing = False
    projections = {projection_mode(mapping) for mapping in mappings}
    self.has_uv = "UV" in projections

class GREYBROWSER_OT_AdjustMaterials(bpy.types.Operator):
    bl_idname = "greybrowser.adjust_materials"
    bl_label = "Material Mapping Settings"
    bl_description = "Adjust GreyBrowser mapping on selected objects or faces"
    bl_options = {"UNDO"}

    scope: EnumProperty(name="Scope", items=SCOPES, default="SELECTION")
    projection: EnumProperty(name="Projection", items=projection_items, options={"SKIP_SAVE"})
    border: EnumProperty(name="Image Border", items=shader.BORDERS, options={"SKIP_SAVE"})
    border_u: EnumProperty(name="Octane Border U", items=octane_shader.BORDERS, options={"SKIP_SAVE"})
    border_v: EnumProperty(name="Octane Border V", items=octane_shader.BORDERS, options={"SKIP_SAVE"})
    change_blend: BoolProperty(name="Change Triplanar Blend", options={"SKIP_SAVE"})
    blend: FloatProperty(name="Blend", min=0, max=1, default=0.2, options={"SKIP_SAVE"})
    change_displacement: BoolProperty(name="Change Displacement Height", options={"SKIP_SAVE"})
    displacement_mm: FloatProperty(name="Height (mm)", description="Zero keeps the map connected and turns its height off",
                                  default=10.0, min=0, options={"SKIP_SAVE"})
    linked_size_axis: EnumProperty(items=tuple((axis, axis, "") for axis in ("NONE", "X", "Y", "Z")),
                                   default="NONE", options={"HIDDEN", "SKIP_SAVE"})
    link_size: BoolProperty(name="Link XYZ", default=True, options={"SKIP_SAVE"})

    def invoke(self, context, event):
        selected = selected_materials(context, octane=True)
        if not selected:
            self.report({"INFO"}, "Select objects or faces with GreyBrowser materials")
            return {"CANCELLED"}
        settings = getattr(context.window_manager, "greybrowser", None)
        self.link_size = settings.mapping_link_axes
        prepare_mapping_model(self, context, selected)
        return context.window_manager.invoke_props_dialog(self, width=440, confirm_text="Apply")

    def draw(self, context):
        layout = self.layout
        count = len(self.targets)
        layout.label(text=f"{count} material{'s' if count != 1 else ''}", icon="MATERIAL")
        layout.prop(self, "scope")
        for choice in (self.projection_choice, *self.border_choices):
            row = layout.row()
            row.enabled = bool(choice.options)
            row.prop(self, choice.property, text=f"{choice.label} ({choice.current})")
        if self.border_choices:
            row = layout.row(align=True)
            row.prop(self, "change_blend", text="")
            value = row.row()
            value.enabled = self.change_blend
            value.prop(self, "blend", text="Triplanar Blend" + (" (Mixed)" if self.blend_mixed else ""))
        if self.has_displacement:
            row = layout.row(align=True)
            row.prop(self, "change_displacement", text="")
            value = row.row()
            value.enabled = self.change_displacement
            value.prop(self, "displacement_mm", text="Height (mm)" + (" · Mixed" if self.height_mixed else ""))
        for socket, label, *_ in FIELDS:
            row = layout.row(align=True)
            row.label(text=label)
            if socket in self.driven:
                row.label(text="Node Driven", icon="LINKED")
                continue
            if socket == "Scale":
                row.prop(self, "link_size", text="", icon="LINKED" if self.link_size else "UNLINKED", toggle=True)
            for index, display_axis in mapping_axes(socket, self.has_uv):
                axis = "xyz"[index]
                name = f"{socket.lower()}_{axis}"
                field = row.column(align=True)
                active = getattr(self, f"change_{name}")
                field.prop(self, f"change_{name}", text=display_axis or "Angle", toggle=True)
                if name in self.mixed and not active:
                    field.label(text="Mixed")
                else:
                    field.prop(self, name, text="")

    def execute(self, context):
        selected = selected_materials(context, octane=True)
        if not selected or (hasattr(self, "targets") and self.targets != selection_key(selected)):
            self.report({"WARNING"}, "Material selection changed. Reopen Material Mapping Settings")
            return {"CANCELLED"}

        def changes(mapping):
            fields = {}
            for socket, *_ in FIELDS:
                previous = values(mapping, socket)
                channel = list(previous)
                linked_axis = self.linked_size_axis.lower()
                if (socket == "Scale" and self.link_size and linked_axis != "none"
                        and getattr(self, f"change_scale_{linked_axis}")):
                    channel = linked_size(previous, "xyz".index(linked_axis), getattr(self, f"scale_{linked_axis}"),
                                          2 if projection_mode(mapping) == "UV" else 3)
                else:
                    for index, axis in enumerate("xyz"):
                        name = f"{socket.lower()}_{axis}"
                        if getattr(self, f"change_{name}"):
                            channel[index] = getattr(self, name)
                if tuple(channel) != previous:
                    if socket == "Scale" and any(v == 0 and v != old for v, old in zip(channel, previous)):
                        raise ValueError("Texture size cannot be zero")
                    fields[socket] = channel
            return fields

        try:
            units = context.scene.unit_settings.scale_length * 1000
            count = apply_changes(context, selected, self.scope, changes, self.projection, border=self.border,
                                  blend=self.blend if self.change_blend else None,
                                  displacement=self.displacement_mm / units if self.change_displacement else None,
                                  octane_borders=(self.border_u, self.border_v))
        except ValueError as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        if hasattr(self, "targets"):
            context.window_manager.greybrowser.mapping_link_axes = self.link_size
        return {"FINISHED"} if count else {"CANCELLED"}


def mark_changed(name):
    def update(self, context):
        if not getattr(self, "initializing", False):
            setattr(self, f"change_{name}", True)
            if name.startswith("scale_"):
                self.linked_size_axis = name[-1].upper()
    return update


for _socket, _label, _subtype, _default in FIELDS:
    for _axis in "xyz":
        _name = f"{_socket.lower()}_{_axis}"
        GREYBROWSER_OT_AdjustMaterials.__annotations__[f"change_{_name}"] = BoolProperty(
            name=f"Change {_label} {_axis.upper()}", options={"SKIP_SAVE"})
        GREYBROWSER_OT_AdjustMaterials.__annotations__[_name] = FloatProperty(
            name=f"{_label} {_axis.upper()}", subtype=_subtype, default=_default,
            update=mark_changed(_name), options={"SKIP_SAVE"})


class GREYBROWSER_OT_DragTextureSize(bpy.types.Operator):
    bl_idname = "greybrowser.drag_texture_size"
    bl_label = "Drag Texture Size"
    bl_description = "Move the mouse to resize selected materials proportionally. Click to commit or Esc to cancel"
    bl_options = {"UNDO", "INTERNAL", "BLOCKING"}

    scope: EnumProperty(name="Scope", items=SCOPES)
    from_gizmo: BoolProperty(default=False, options={"HIDDEN", "SKIP_SAVE"})
    mapping_field: EnumProperty(items=(("Scale", "Size", ""), ("Location", "Offset", ""),
                                       ("Rotation", "Rotate", ""), ("Blend", "Triplanar Blend", ""),
                                       ("Height", "Displacement", ""),
                                       *((key, label, "") for key, label in lighting_controls.FIELDS.items())),
                                default="Scale", options={"HIDDEN", "SKIP_SAVE"})
    scalar_start: FloatProperty(options={"HIDDEN", "SKIP_SAVE"})
    mapping_axis: IntProperty(default=0, min=0, max=2, options={"HIDDEN", "SKIP_SAVE"})
    numeric: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})
    drag_kind: EnumProperty(items=(("LINE", "Line", ""), ("AXIS", "Axis", ""), ("RING", "Ring", "")),
                            default="LINE", options={"HIDDEN", "SKIP_SAVE"})
    drag_vector: FloatVectorProperty(size=2, default=(1, 0), options={"HIDDEN", "SKIP_SAVE"})
    drag_origin: FloatVectorProperty(size=2, options={"HIDDEN", "SKIP_SAVE"})
    drag_plane: FloatVectorProperty(size=4, default=(1, 0, 0, 1), options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def description(cls, _context, properties):
        if properties.numeric:
            return "Click to type an exact value, or drag to adjust. Hold Shift for finer adjustment"
        if properties.from_gizmo and properties.mapping_field != "Scale":
            axis = "XYZ"[properties.mapping_axis]
            action = (f"Offset the texture along {axis}" if properties.mapping_field == "Location" else
                      f"Rotate the texture around {axis}")
            return f"{action}. Double-click to enter a value. Shift for fine adjustment, Ctrl to snap"
        if properties.from_gizmo:
            return "Drag to resize. Double-click to enter a value. Shift for fine adjustment, Ctrl to snap"
        return cls.bl_description

    def invoke(self, context, event):
        global last_gizmo_click

        if self.from_gizmo and not self.numeric:
            from .mapping_panel import covers_gizmo

            if covers_gizmo(context, (event.mouse_region_x, event.mouse_region_y)):
                return {"CANCELLED"}
        self.field = self.mapping_field if self.from_gizmo else "Scale"
        lighting = self.field in lighting_controls.FIELDS
        self.lighting_edit = None
        self.scalar = lighting or self.field in SCALAR_FIELDS
        self.minimum, self.maximum = -1e6, 1e6
        settings = context.window_manager.greybrowser
        self.active_scope = settings.size_scope if self.from_gizmo else self.scope
        self.size_axes = 3
        try:
            if lighting:
                self.lighting_edit = lighting_controls.resolve_edit(context, self.field)
                self.targets = self.lighting_edit.target
                control = self.lighting_edit.control
                self.start_value = control.get()
                self.minimum, self.maximum = control.minimum, control.maximum
                self.live = True
            else:
                selected = selected_materials(context, octane=True)
                if not selected:
                    raise ValueError("Select objects or faces with GreyBrowser materials")
                validate_scope(selected, self.active_scope)
                self.targets = selection_key(selected)
                self.start_value = self.scalar_start
                self.live = (self.from_gizmo or self.scope == "SHARED"
                             or not any(needs_copy(m, uses) for m, uses in selected.items()))
                if self.from_gizmo and any(projection_mode(shader.size_mapping(m, allow_driven=True)) == "UV" for m in selected):
                    self.size_axes = 2
        except ValueError as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        self.preview = None
        self.last_mouse = self.start_mouse = (event.mouse_x, event.mouse_y)
        self.ui_scale = context.preferences.system.ui_scale
        self.gesture_vector = tuple(self.drag_vector)
        self.gesture_origin = tuple(self.drag_origin)
        self.gesture_plane = tuple(self.drag_plane)
        self.gizmo_drag = self.from_gizmo and not self.numeric
        self.distance = 0
        self.value = None
        self.drag_started = False
        self.typing = False
        self.entry = ""
        self.units = context.scene.unit_settings.scale_length*1000
        self.linked = not self.from_gizmo or settings.mapping_link_axes
        self.label = {"Scale": "Size", "Location": "Offset", "Rotation": "Rotation",
                      **SCALAR_FIELDS, **lighting_controls.FIELDS}[self.field]
        if not self.scalar and (self.field != "Scale" or not self.linked):
            axis = dict(mapping_axes(self.field, self.size_axes == 2)).get(self.mapping_axis)
            self.label = f"{self.label} · {axis}" if axis else "Angle"
        self.area = context.area
        self.window_key = context.window.as_pointer()
        if self.gizmo_drag:
            target = (*gizmo_readout.key(context), self.targets, self.field, self.mapping_axis)
            self.click = asset_actions.next_click(last_gizmo_click, target, event,
                                                 context.preferences.inputs.mouse_double_click_time)
            last_gizmo_click = None
            if self.click is None:
                self.typing = True
                self.show("Type a value")
        confirm = "Release to confirm" if self.from_gizmo else "Click to confirm"
        snap = "   |   Ctrl to snap" if self.gizmo_drag else ""
        if not self.typing:
            self.area.header_text_set(f"{self.label}   |   {confirm}   |   Shift for fine adjustment{snap}   |   Esc to cancel")
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def restore(self):
        if self.preview is not None:
            self.preview.restore()
            self.preview = None

    def cancel(self, context):
        self.restore()
        mapping_feedback.pop(self.window_key, None)
        self.area.header_text_set(None)
        self.redraw_controls(refresh=True)

    def redraw_controls(self, *, refresh=False):
        from .mapping_panel import sessions

        self.area.tag_redraw()
        if panel := sessions.get(self.window_key):
            if refresh:
                panel.dirty = True
            if panel.area != self.area:
                panel.redraw()

    def show(self, text):
        samples = ([control.get() for control, _, _ in self.preview.channels]
                   if self.preview and not self.scalar else ())
        if self.scalar and not self.typing:
            if self.field == "Blend":
                blends = {round(control.get(), 5) for control, _, _ in self.preview.channels} if self.preview else ()
                text = f"{next(iter(blends)):.4g}" if len(blends) == 1 else f"Mixed ({self.value:+.3g})"
            else:
                text = lighting_controls.format_value(self.field, self.value)
        mapping_feedback[self.window_key] = (self.field, self.mapping_axis, text if self.typing or self.scalar else None,
                                             samples, text)
        self.area.header_text_set(f"{self.label}   |   {text}   |   Enter to confirm   |   Esc to cancel")
        self.redraw_controls()

    def update_preview(self, context):
        if self.lighting_edit:
            if self.preview is None:
                self.preview = self.lighting_edit.preview(context)
            self.preview.update(self.value)
            return
        if self.preview is None:
            selected = selected_materials(context, octane=True)
            if self.targets != selection_key(selected):
                raise ValueError("Material selection changed")
            self.preview = NumberPreview()
            self.preview.prepare(selected, self.active_scope, self.field, self.mapping_axis, self.linked,
                                 self.drag_kind != "LINE", self.units, self.size_axes)
        self.preview.update(self.value, self.typing)

    def drag(self, context, event):
        x, y = event.mouse_x, event.mouse_y
        previous_x, previous_y = self.last_mouse
        if (self.numeric or self.gizmo_drag) and not self.drag_started and hypot(
                x-self.start_mouse[0], y-self.start_mouse[1]) < 4*self.ui_scale:
            return
        self.drag_started = True
        self.last_mouse = (x, y)
        if self.drag_kind == "RING":
            origin_x, origin_y = self.gesture_origin
            ax, ay = previous_x-origin_x, previous_y-origin_y
            bx, by = x-origin_x, y-origin_y
            if min(hypot(ax, ay), hypot(bx, by)) >= 4*self.ui_scale:
                px, py, qx, qy = self.gesture_plane
                ax, ay = px*ax+py*ay, qx*ax+qy*ay
                bx, by = px*bx+py*by, qx*bx+qy*by
                self.distance += atan2(ax*by-ay*bx, ax*bx+ay*by)/(pi/2*(4 if event.shift else 1))
        else:
            dx, dy = self.gesture_vector
            self.distance += ((x-previous_x)*dx+(y-previous_y)*dy)/((700 if event.shift else 170)*self.ui_scale)
        self.value = (2 ** max(-20, min(20, self.distance)) if self.field == "Scale" else
                      radians(90*self.distance) if self.field == "Rotation" else self.distance)
        if self.field == "Blend":
            self.value = max(-1, min(1, self.distance*.85))
        elif self.field == "Height":
            self.value = max(0, self.start_value+self.distance*max(10, self.start_value*.85))
        elif self.lighting_edit:
            self.value = self.lighting_edit.drag_value(self.distance, self.start_value)
        if self.gizmo_drag and event.ctrl:
            self.snap_drag(event.shift)
        rest = 1 if self.field == "Scale" else 0
        if self.live and ((self.value != rest if self.gizmo_drag else self.distance) or self.preview is not None):
            self.update_preview(context)
        if self.field == "Scale":
            text = f"×{self.value:.3f}"
        elif self.field == "Rotation":
            text = f"{degrees(self.value):+.1f}°"
        else:
            text = f"{self.value:+.3f}"
        self.show(text)

    def snap_drag(self, fine):
        if self.field == "Scale":
            step = .01 if fine else .1
            self.value = max(step, round(self.value/step)*step)
        else:
            if self.field == "Rotation":
                step = radians(1 if fine else 15)
            else:
                step = (.05 if self.size_axes == 2 else .1) if not fine else .01
            self.value = round(self.value/step)*step

    def type_value(self, context, event):
        if event.type == "BACK_SPACE":
            self.entry = self.entry[:-1]
        elif event.unicode and event.unicode in "0123456789.,+-eE":
            self.entry = (self.entry + event.unicode.replace(",", "."))[:18]
        else:
            return
        try:
            number = float(self.entry)
        except ValueError:
            number = None
        self.value = None
        if (number is not None and isfinite(number) and self.minimum <= number <= self.maximum
                and (self.field != "Scale" or number)
                and (self.field != "Blend" or 0 <= number <= 1)
                and (self.field != "Height" or number >= 0)):
            self.value = radians(number) if self.field == "Rotation" else number
            try:
                self.update_preview(context)
            except ValueError as error:
                self.report({"INFO"}, str(error))
                self.value = None
        if self.value is None:
            self.restore()
        self.show(self.entry + "▏")

    def commit(self, context):
        self.cancel(context)
        if self.value is None or (not self.typing and not self.distance):
            return {"CANCELLED"}
        if self.lighting_edit:
            if isclose(self.start_value, self.value, abs_tol=1e-6):
                return {"CANCELLED"}
            try:
                preview = self.lighting_edit.preview(context)
                try:
                    preview.update(self.value)
                except Exception:
                    preview.restore()
                    raise
            except (ValueError, RuntimeError) as error:
                self.report({"WARNING"}, str(error))
                return {"CANCELLED"}
            capture_edit_undo(context)
            return {"FINISHED"}
        selected = selected_materials(context, octane=True)
        if self.targets != selection_key(selected):
            return {"CANCELLED"}

        def change(mapping):
            control = transform_control(mapping, self.field)
            direction = control.direction if self.drag_kind != "LINE" else 1
            previous = control.get()
            channel = interactive_channel(previous, self.field, self.mapping_axis,
                                          self.value, self.typing, self.linked, direction, self.size_axes)
            changed = any(not isclose(a, b, rel_tol=1e-8, abs_tol=1e-8) for a, b in zip(previous, channel))
            return {self.field: channel} if changed else {}

        try:
            if self.scalar:
                count = apply_changes(context, selected, self.active_scope, lambda mapping: {},
                                      blend=self.value if self.field == "Blend" else None,
                                      relative_blend=self.field == "Blend" and not self.typing,
                                      displacement=self.value/self.units if self.field == "Height" else None)
            else:
                count = apply_changes(context, selected, self.active_scope, change)
        except ValueError as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"} if count else {"CANCELLED"}

    def modal(self, context, event):
        global last_gizmo_click

        if event.type in {"ESC", "RIGHTMOUSE", "WINDOW_DEACTIVATE"}:
            self.cancel(context)
            return {"CANCELLED"}
        if event.type in {"RET", "NUMPAD_ENTER"} and event.value == "PRESS":
            if not self.typing or self.value is not None:
                return self.commit(context)
        elif self.typing:
            if event.type == "LEFTMOUSE" and event.value == "PRESS":
                return self.commit(context)
            if event.value == "PRESS":
                self.type_value(context, event)
        else:
            modifier = event.type in {"LEFT_CTRL", "RIGHT_CTRL", "LEFT_SHIFT", "RIGHT_SHIFT"}
            moving = event.type == "MOUSEMOVE" or (self.gizmo_drag and self.drag_started and modifier)
            releasing = event.type == "LEFTMOUSE" and event.value == "RELEASE"
            if moving or (releasing and (self.numeric or self.gizmo_drag) and self.last_mouse != (event.mouse_x, event.mouse_y)):
                try:
                    self.drag(context, event)
                except ValueError as error:
                    self.cancel(context)
                    self.report({"WARNING"}, str(error))
                    return {"CANCELLED"}
            if releasing:
                if self.gizmo_drag and not self.drag_started:
                    last_gizmo_click = self.click
                if not self.numeric or self.drag_started:
                    return self.commit(context)
                self.typing = True
                self.show("Type a value")
        return {"RUNNING_MODAL"}


def is_unused(material):
    return (material.users == 0 and material.is_editable and not material.library
            and not material.use_fake_user and not material.asset_data
            and bool(material.get("greybrowser_signature")))


class GREYBROWSER_OT_ReviewUnusedMaterials(bpy.types.Operator):
    bl_idname = "greybrowser.review_unused_materials"
    bl_label = "Review Unused Materials"
    bl_options = {"UNDO", "INTERNAL"}

    def invoke(self, context, event):
        self.reviewed = [(m.name, m.session_uid) for m in bpy.data.materials if is_unused(m)][:16]
        if not self.reviewed:
            self.report({"INFO"}, "No unused GreyBrowser materials")
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=460, confirm_text="Remove Listed Materials")

    def draw(self, context):
        for name, _ in self.reviewed:
            self.layout.label(text=name, icon="MATERIAL", translate=False)

    def execute(self, context):
        count = 0
        for name, uid in getattr(self, "reviewed", ()):
            material = bpy.data.materials.get(name)
            if material and material.session_uid == uid and is_unused(material):
                bpy.data.materials.remove(material)
                count += 1
        self.report({"INFO"}, f"Removed {count} unused GreyBrowser materials")
        return {"FINISHED"} if count else {"CANCELLED"}


def draw_material_controls_menu(menu, _context):
    layout = menu.layout
    layout.separator()
    layout.operator_context = "INVOKE_DEFAULT"
    layout.operator("greybrowser.activate_material_mapping", icon="MATERIAL")


classes = (GREYBROWSER_OT_AdjustMaterials, GREYBROWSER_OT_DragTextureSize, GREYBROWSER_OT_ReviewUnusedMaterials)
