"""Viewport handles for adjusting GreyBrowser texture mapping."""

from dataclasses import dataclass
from math import degrees, hypot, isclose
from pathlib import Path

import bmesh
import bpy
from bpy.props import IntProperty
from bpy_extras.view3d_utils import location_3d_to_region_2d, region_2d_to_location_3d
from mathutils import Matrix, Vector

from . import flat_gizmo, gizmo_readout, lighting_controls, material_adjust
from .asset_actions import next_click
from .material_adjust import mapping_axes, mapping_feedback, projection_mode, selected_materials, transform_control, values
from .shader import projection_nodes, size_mapping


FIELDS = {"SIZE": "Scale", "OFFSET": "Location", "ROTATE": "Rotation"}
AXIS_COLORS = ((.96, .31, .34), (.42, .78, .38), (.24, .61, .98))
TOOL_ID = "greybrowser.material_mapping"
MAPPING_MODES = {"OBJECT", "EDIT_MESH"}
DISPLAY_SCALE = 1.0725
SIZE_CUBE_SCALE = 2


class GREYBROWSER_OT_ActivateMaterialMapping(bpy.types.Operator):
    bl_idname = "greybrowser.activate_material_mapping"
    bl_label = "GreyBrowser Controls"
    bl_description = "Activate the mapping gizmo or open controls when no editable mapping is selected"

    def execute(self, context):
        return self.activate(context, show_panel=False)

    def invoke(self, context, _event):
        return self.activate(context, show_panel=True)

    def activate(self, context, *, show_panel):
        from . import experimental_browser

        window, area = context.window, context.area
        if not window:
            return {"CANCELLED"}
        start_window = window
        overlay = experimental_browser.sessions.get(window.as_pointer())
        if overlay and overlay.target:
            if overlay.check_window() is None:
                return {"CANCELLED"}
            window, area, _ = overlay.target
        if not area or area.type != "VIEW_3D":
            area = next((candidate for candidate in window.screen.areas if candidate.type == "VIEW_3D"), None)
        region = next((region for region in area.regions if region.type == "WINDOW"), None) if area else None
        if not region:
            self.report({"INFO"}, "Open a 3D View to use Material Mapping")
            return {"CANCELLED"}
        with context.temp_override(window=window, area=area, region=region):
            if context.mode not in MAPPING_MODES:
                self.report({"INFO"}, "Use Material Mapping in Object or Mesh Edit Mode")
                return {"CANCELLED"}
            if overlay and not overlay.target and not overlay.pinned:
                overlay.close()
            if show_panel and not selected_materials(context, octane=True):
                result = bpy.ops.greybrowser.mapping_panel("INVOKE_DEFAULT", at_cursor=window == start_window)
                return {"FINISHED"} if "RUNNING_MODAL" in result else result
            return activate_mapping_tool(context)


def mapping_tool_active(context):
    if context.mode not in MAPPING_MODES:
        return False
    active = context.workspace.tools.from_space_view3d_mode(context.mode)
    return bool(active and active.idname == TOOL_ID)


def activate_mapping_tool(context):
    if mapping_tool_active(context):
        return {"FINISHED"}
    return bpy.ops.wm.tool_set_by_id(name=TOOL_ID)


def projected_direction(region, view, anchor, direction, position):
    end = location_3d_to_region_2d(region, view, anchor+direction.normalized()*max(.0001, view.view_distance*.08))
    return end-position if end is not None else Vector((0, 0))


def projection_axes(assignment, mapping):
    obj = assignment.obj
    matrix = obj.matrix_world.to_3x3()
    projection = projection_mode(mapping)
    if projection == "SHARED":
        source = projection_nodes(mapping) if mapping.type == "MAPPING" else None
        reference = source[0].object if source else None
        matrix = reference.matrix_world.to_3x3() if reference else Matrix.Identity(3)
    return tuple(matrix.col[axis].copy() for axis in range(3))


class GREYBROWSER_GT_MappingLink(bpy.types.Gizmo):
    bl_idname = "GREYBROWSER_GT_mapping_link"

    def setup(self):
        self.use_tooltip = False

    def draw(self, context):
        # The readout draws the button in pixels and shares its bounds for picking.
        return

    def test_select(self, context, location):
        from .mapping_panel import covers_gizmo

        rect = gizmo_readout.link_rects.get(gizmo_readout.key(context))
        if not rect or covers_gizmo(context, location):
            return -1
        x, y, w, h = rect
        return 0 if x <= location[0] < x+w and y <= location[1] < y+h else -1


class GREYBROWSER_GT_MappingPosition(bpy.types.Gizmo):
    bl_idname = "GREYBROWSER_GT_mapping_position"

    def draw(self, context):
        return

    def test_select(self, context, location):
        from .mapping_panel import covers_gizmo

        dot = gizmo_readout.drag_dots.get(gizmo_readout.key(context))
        if not dot or covers_gizmo(context, location):
            return -1
        (x, y), radius = dot
        return 0 if hypot(location[0]-x, location[1]-y) <= radius else -1


class GREYBROWSER_OT_MoveMappingGizmo(bpy.types.Operator):
    bl_idname = "greybrowser.move_mapping_gizmo"
    bl_label = "Move Mapping Gizmo"
    bl_description = "Drag the mapping gizmo. Double-click to lock or unlock its viewport position"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        position = gizmo_readout.gizmo_position(context)
        region = context.region
        center = position.center(position.natural, region.width, region.height)
        position.click = next_click(position.click, "gizmo_dot", event,
                                    context.preferences.inputs.mouse_double_click_time)
        if position.click is None:
            position.toggle_lock(center)
            region.tag_redraw()
            return {"FINISHED"}
        if position.locked is not None or center is None or position.natural is None:
            return {"FINISHED"}
        self.position = position
        self.region = region
        self.start = (event.mouse_x, event.mouse_y)
        self.initial_offset = position.offset
        self.origin = tuple(center)
        self.threshold = 3*context.preferences.system.ui_scale
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def move(self, event):
        dx, dy = event.mouse_x-self.start[0], event.mouse_y-self.start[1]
        position = self.position
        if position.natural is None:
            return
        if position.click is not None:
            if hypot(dx, dy) < self.threshold:
                return
            position.click = None
        x = max(0, min(self.region.width, self.origin[0]+dx))
        y = max(0, min(self.region.height, self.origin[1]+dy))
        position.offset = (x-position.natural[0], y-position.natural[1])
        self.region.tag_redraw()

    def modal(self, context, event):
        if (event.type == "WINDOW_DEACTIVATE" or (event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS")
                or not mapping_tool_active(context)):
            self.cancel(context)
            return {"CANCELLED"}
        if event.type == "MOUSEMOVE":
            self.move(event)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            self.move(event)
            return {"FINISHED"}
        return {"PASS_THROUGH"}

    def cancel(self, _context):
        self.position.offset = self.initial_offset
        self.position.click = None
        try:
            self.region.tag_redraw()
        except ReferenceError:
            pass


class GREYBROWSER_OT_MappingDropdown(bpy.types.Operator):
    bl_idname = "greybrowser.mapping_dropdown"
    bl_label = "Material Mapping Menu"
    bl_options = {"INTERNAL"}

    control: IntProperty(min=0, max=1, options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        selected = selected_materials(context, octane=True)
        if not selected:
            return {"CANCELLED"}
        mappings = [size_mapping(material, allow_driven=True) for material in selected]
        if self.control == 0:
            projection = material_adjust.projection_choice(mappings)
            title = f"Projection ({projection.current})"
            choices = [(projection, "")]
        else:
            title = "Image Border"
            choices = [(choice, f"{choice.label} · {choice.current}")
                       for choice in material_adjust.border_choices(mappings)]
        scope = context.window_manager.greybrowser.size_scope

        def draw(menu, _context):
            layout = menu.layout
            layout.operator_context = "EXEC_REGION_WIN"
            if not any(choice.options for choice, _ in choices):
                layout.label(text="No editable options")
            for choice, heading in choices:
                if not choice.options:
                    continue
                if heading:
                    layout.label(text=heading)
                for token, label, _ in choice.options:
                    operator = layout.operator("greybrowser.adjust_materials", text=label)
                    operator.scope = scope
                    setattr(operator, choice.property, token)

        context.window_manager.popup_menu(draw, title=title)
        return {"FINISHED"}


class GREYBROWSER_GT_MappingDropdowns(bpy.types.Gizmo):
    bl_idname = "GREYBROWSER_GT_mapping_dropdowns"

    def draw(self, context):
        # The screen-space row is drawn alongside the other mapping readouts.
        return

    def test_select(self, context, location):
        from .mapping_panel import covers_gizmo

        if covers_gizmo(context, location):
            return -1
        row = gizmo_readout.below_row_1_rects.get(gizmo_readout.key(context), ())
        return next((i for i, (x, y, w, h) in enumerate(row)
                     if x <= location[0] < x+w and y <= location[1] < y+h), -1)


class GREYBROWSER_GT_FlatMappingHandle(bpy.types.Gizmo):
    bl_idname = "GREYBROWSER_GT_flat_mapping_handle"

    def draw(self, context):
        return

    def test_select(self, context, location):
        from .mapping_panel import covers_gizmo

        shape = flat_gizmo.regions.get(gizmo_readout.key(context), {}).get(self.handle_key)
        return 0 if shape and not covers_gizmo(context, location) and shape.hit(location) else -1


class GREYBROWSER_GT_LightingSliders(bpy.types.Gizmo):
    bl_idname = "GREYBROWSER_GT_lighting_sliders"

    def draw(self, context):
        return

    def test_select(self, context, location):
        from .mapping_panel import covers_gizmo

        if covers_gizmo(context, location):
            return -1
        row = gizmo_readout.below_row_2_rects.get(gizmo_readout.key(context), {})
        return next((i for i, field in enumerate(lighting_controls.VIEWPORT_FIELDS)
                     if (box := row.get(field)) and gizmo_readout.contains(box, location)), -1)


class GREYBROWSER_GGT_MappingReadout(bpy.types.GizmoGroup):
    bl_idname = "GREYBROWSER_GGT_mapping_readout"
    bl_label = "Material Mapping Buttons"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"
    bl_options = {"PERSISTENT", "SHOW_MODAL_ALL"}

    @classmethod
    def poll(cls, context):
        return context.space_data.show_gizmo_tool and mapping_tool_active(context)

    @classmethod
    def setup_keymap(cls, keyconfig):
        return keyconfig.keymaps.get("Generic Gizmo")

    def setup(self, context):
        self.link = self.gizmos.new(GREYBROWSER_GT_MappingLink.bl_idname)
        operator = self.link.target_set_operator("wm.context_toggle")
        operator.data_path = "window_manager.greybrowser.mapping_link_axes"
        self.position_dot = self.gizmos.new(GREYBROWSER_GT_MappingPosition.bl_idname)
        self.position_dot.target_set_operator(GREYBROWSER_OT_MoveMappingGizmo.bl_idname)
        self.flat_handles = {}
        for mode, field in FIELDS.items():
            for axis in range(3):
                key = mode, axis
                gizmo = self.gizmos.new(GREYBROWSER_GT_FlatMappingHandle.bl_idname)
                gizmo.handle_key = key
                gizmo.use_tooltip = False
                gizmo.use_draw_modal = True
                operator = gizmo.target_set_operator("greybrowser.drag_texture_size")
                operator.from_gizmo = True
                operator.mapping_field = field
                operator.mapping_axis = axis
                operator.drag_kind = "RING" if mode == "ROTATE" else "AXIS"
                self.flat_handles[key] = (gizmo, operator)
        self.below_row_1 = self.gizmos.new(GREYBROWSER_GT_MappingDropdowns.bl_idname)
        self.below_row_1.use_tooltip = False
        self.below_row_1.target_set_operator("greybrowser.mapping_panel", index=0)
        for index in range(2):
            operator = self.below_row_1.target_set_operator("greybrowser.mapping_dropdown", index=index+1)
            operator.control = index
        self.below_row_2 = self.gizmos.new(GREYBROWSER_GT_LightingSliders.bl_idname)
        self.below_row_2.use_tooltip = False
        self.below_row_2.use_draw_modal = True
        for index, field in enumerate(lighting_controls.VIEWPORT_FIELDS):
            operator = self.below_row_2.target_set_operator("greybrowser.drag_texture_size", index=index)
            operator.from_gizmo = True
            operator.numeric = True
            operator.mapping_field = field

    def draw_prepare(self, context):
        gizmo_readout.set_link_highlight(context, self.link.is_highlight)
        region_key = gizmo_readout.key(context)
        shapes = flat_gizmo.regions.get(region_key, {})
        active = None
        for key, (gizmo, operator) in self.flat_handles.items():
            shape = shapes.get(key)
            gizmo.hide = shape is None
            if shape is None:
                continue
            operator.drag_vector = shape.direction
            operator.drag_origin = (shape.center[0]+context.region.x, shape.center[1]+context.region.y)
            operator.drag_plane = (1, 0, 0, 1)
            if gizmo.is_modal or (active is None and gizmo.is_highlight):
                active = key
        if active is not None:
            flat_gizmo.active_handles[region_key] = active
        else:
            flat_gizmo.active_handles.pop(region_key, None)


@dataclass
class MappingHandle:
    gizmo: object
    operator: object
    field: str
    axis: int
    label: str = ""
    tip: tuple = ()


def axis_range(mode, visible):
    start, end = .2, 1
    if mode == "OFFSET":
        if "SIZE" in visible:
            start = .875
        if "ROTATE" in visible:
            start = 1.025 if "SIZE" in visible else .35
            end = 1.22
    elif mode == "SIZE":
        end = .67 if visible & {"OFFSET", "ROTATE"} else .86
    return start, end


class GREYBROWSER_GGT_MaterialMapping(bpy.types.GizmoGroup):
    bl_idname = "GREYBROWSER_GGT_material_mapping"
    bl_label = "Material Mapping"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"
    # SCALE disables Blender's native pixel-size compensation.
    bl_options = {"3D", "SHOW_MODAL_ALL"}

    @classmethod
    def poll(cls, context):
        return context.mode in MAPPING_MODES

    @classmethod
    def setup_keymap(cls, keyconfig):
        return keyconfig.keymaps.get("Generic Gizmo")

    def setup(self, context):
        themes = context.preferences.themes
        interface = themes[0].user_interface if themes else None
        self.colors = tuple(tuple(getattr(interface, f"axis_{axis}", fallback))[:3]
                            for axis, fallback in zip("xyz", AXIS_COLORS))
        self.handles = {mode: tuple(self.new_handle(field, axis, color) for axis, color in enumerate(self.colors))
                        for mode, field in FIELDS.items()}
        self.widgets = tuple(handle for group in self.handles.values() for handle in group)
        self.anchor = None
        self.display_anchor = None
        self.unlocked_units_per_pixel = None
        self.refresh(context)

    def new_handle(self, field, axis, color):
        kind = "RING" if field == "Rotation" else "AXIS"
        gizmo = self.gizmos.new("GIZMO_GT_dial_3d" if kind == "RING" else "GIZMO_GT_arrow_3d")
        if kind == "RING":
            gizmo.draw_options = {"CLIP"}
        else:
            gizmo.draw_style = "BOX" if field == "Scale" else "NORMAL"
            gizmo.use_draw_offset_scale = True
        gizmo.color = color
        gizmo.color_highlight = tuple(.4+.6*component for component in color)
        gizmo.alpha = .75
        gizmo.alpha_highlight = 1
        gizmo.line_width = 4
        gizmo.use_tooltip = False
        gizmo.use_draw_modal = True
        operator = gizmo.target_set_operator("greybrowser.drag_texture_size")
        operator.from_gizmo = True
        operator.mapping_field = field
        operator.mapping_axis = axis
        operator.drag_kind = kind
        return MappingHandle(gizmo, operator, field, axis)

    def refresh(self, context):
        if any(handle.is_modal for handle in self.gizmos):
            return
        selected = selected_materials(context, octane=True)
        self.mappings = [size_mapping(material, allow_driven=True) for material in selected]
        self.assignments = tuple(selected.values())
        self.projections = None
        points = []
        for assignments in selected.values():
            for assignment in assignments:
                obj = assignment.obj
                if assignment.faces is None:
                    points.append(obj.matrix_world.translation.copy())
                    continue
                faces = bmesh.from_edit_mesh(obj.data).faces
                faces.ensure_lookup_table()
                center = sum((faces[index].calc_center_median() for index in assignment.faces), Vector((0, 0, 0)))
                points.append(obj.matrix_world @ (center / len(assignment.faces)))
        self.selection_center = sum(points, Vector((0, 0, 0))) / len(points) if points else None

    def prepare_basis(self, context, projections):
        self.projections = projections
        self.uv = "UV" in projections
        self.anchor = self.selection_center
        active = context.object
        face = bmesh.from_edit_mesh(active.data).faces.active if active and context.mode == "EDIT_MESH" else None
        face_index = face.index if face and face.select else None
        candidates = ((assignment, mapping) for projection, mapping, assignments in
                      zip(projections, self.mappings, self.assignments) for assignment in assignments
                      if not self.uv or projection == "UV")
        def rank(candidate):
            use, _mapping = candidate
            same_object = use.obj == active
            return (same_object, same_object and bool(use.faces) and face_index in use.faces)

        basis = max(candidates, key=rank, default=None)
        if basis:
            use, mapping = basis
            self.reference_index = self.mappings.index(mapping)
            self.axes = projection_axes(use, mapping)
            if self.uv and rank(basis)[1]:
                self.anchor = use.obj.matrix_world @ face.calc_center_median()

    def draw_prepare(self, context):
        active = next((handle for handle in self.widgets if handle.gizmo.is_modal), None)
        if active:
            self.update_uv_guide(context)
            self.readout(context, active)
            return
        try:
            projections = tuple(projection_mode(mapping) for mapping in self.mappings)
        except ReferenceError:
            self.refresh(context)
            projections = tuple(projection_mode(mapping) for mapping in self.mappings)
        if self.projections != projections:
            self.prepare_basis(context, projections)
        region, view = context.region, context.region_data
        placement = gizmo_readout.gizmo_position(context)
        natural = location_3d_to_region_2d(region, view, self.anchor) if self.anchor is not None and view else None
        pos = natural
        self.display_anchor = self.anchor
        placement.natural = tuple(natural) if natural is not None else None
        if self.anchor is not None and view and (placement.locked is not None or any(placement.offset)):
            pos = placement.center(natural, region.width, region.height)
            if pos is not None:
                depth = self.anchor
                if natural is None:
                    eye = view.view_matrix.inverted()
                    depth = eye.translation-eye.col[2].to_3d().normalized()*max(view.view_distance, 1)
                self.display_anchor = region_2d_to_location_3d(region, view, pos, depth)
                if self.display_anchor is None:
                    pos = None
        visible = set()
        size = 0.0
        addon = context.preferences.addons.get(__package__)
        flat = not addon or addon.preferences.mapping_gizmo_style == "FLAT"
        region_key = gizmo_readout.key(context)
        shapes = {}
        if pos is not None:
            mode = context.window_manager.greybrowser.mapping_gizmo_mode
            modes = ("SIZE", "OFFSET", "ROTATE") if mode == "ALL" else (mode,)
            visible = {kind for kind in modes if all(not transform_control(mapping, FIELDS[kind]).driven
                                                     for mapping in self.mappings)}
            factor = self.display_scale(context, pos)
            size = context.preferences.view.gizmo_size * context.preferences.system.ui_scale * factor
            if flat:
                shapes = self.flat_shapes(context, pos, size, visible)
            else:
                self.place_handles(context, pos, visible, factor, size)
        if shapes:
            flat_gizmo.regions[region_key] = shapes
        else:
            flat_gizmo.regions.pop(region_key, None)
        if self.uv and ("ROTATE", 2) in shapes:
            flat_gizmo.uv_angles[region_key] = self.uv_angle(context)
        else:
            flat_gizmo.uv_angles.pop(region_key, None)
        hover = None
        for mode, handles in self.handles.items():
            for handle in handles:
                hidden = flat or mode not in visible or not handle.tip
                if handle.gizmo.hide != hidden:
                    handle.gizmo.hide = hidden
                if not hidden and handle.gizmo.is_highlight:
                    hover = handle
        size_visible = any(mode == "SIZE" for mode, _ in shapes) if flat else any(
            not item.gizmo.hide for item in self.handles["SIZE"])
        self.draw_link(context, pos, size, size_visible)
        extent = size*(1.36 if flat and {"ROTATE", "OFFSET"} <= visible else 1)
        gizmo_readout.set_below_row_1(context, pos, extent)
        self.update_uv_guide(context)
        shape = shapes.get(flat_gizmo.active_handles.get(region_key))
        if shape:
            self.value_readout(context, FIELDS[shape.mode], shape.axis, shape.label, shape.tip, True)
        else:
            self.readout(context, hover)

    def flat_shapes(self, context, pos, size, visible):
        scale = context.preferences.system.ui_scale
        shapes = {}
        for mode, field in FIELDS.items():
            if mode not in visible:
                continue
            for axis, label in mapping_axes(field, self.uv):
                if mode == "SIZE" and self.uv and axis == 0 and context.window_manager.greybrowser.mapping_link_axes:
                    continue
                label = f"{label} {mode.title()}" if label else "Angle"
                shape = flat_gizmo.geometry(mode, axis, label, tuple(pos), size, scale, self.colors[axis],
                                            uv=self.uv, visible=visible)
                shapes[shape.key] = shape
        return shapes

    def update_uv_guide(self, context):
        if self.uv and self.display_anchor is not None:
            dial = self.handles["ROTATE"][2].gizmo
            if not dial.hide:
                gizmo_readout.set_uv_guide(context, self.display_anchor, dial, self.uv_angle(context))
                return
            scale = next((item.gizmo for item in self.handles["SIZE"] if not item.gizmo.hide), None)
            if scale is not None:
                gizmo_readout.set_uv_guide(context, self.display_anchor, scale, size_multiplier=SIZE_CUBE_SCALE)
                return
        gizmo_readout.set_uv_guide(context)

    def uv_angle(self, context):
        feedback = mapping_feedback.get(context.window.as_pointer())
        index = self.reference_index
        samples = feedback[3] if feedback and feedback[0] == "Rotation" else ()
        control = transform_control(self.mappings[index], "Rotation")
        angle = samples[index][2] if index < len(samples) else control.get()[2]
        return angle*control.direction

    def display_scale(self, context, pos):
        addon = context.preferences.addons.get(__package__)
        prefs = addon.preferences if addon else None
        factor = DISPLAY_SCALE * (prefs.mapping_gizmo_size / 100 if prefs else 1)
        if prefs is None or prefs.mapping_gizmo_lock_size:
            self.unlocked_units_per_pixel = None
            return factor

        # Cancel Blender's default pixel-size compensation in unlocked mode
        # using the world size at the first visible frame.
        region, view = context.region, context.region_data
        edge = region_2d_to_location_3d(region, view, pos + Vector((1, 0)), self.display_anchor)
        if edge is None:
            return factor
        units_per_pixel = (edge - self.display_anchor).length
        if units_per_pixel <= 0:
            return factor
        if self.unlocked_units_per_pixel is None:
            self.unlocked_units_per_pixel = units_per_pixel
        return factor * self.unlocked_units_per_pixel / units_per_pixel

    def place_handles(self, context, pos, visible, factor, size):
        region, view = context.region, context.region_data
        frame = tuple(view.view_rotation.to_matrix().col) if self.uv else self.axes
        directions = [projected_direction(region, view, self.display_anchor, axis, pos) for axis in frame]
        limit = max(direction.length for direction in directions)*.10
        for mode in visible:
            field = FIELDS[mode]
            axes = dict(mapping_axes(field, self.uv))
            if mode == "SIZE" and self.uv and context.window_manager.greybrowser.mapping_link_axes:
                axes.pop(0)
            for handle in self.handles[mode]:
                axis = handle.axis
                handle.tip = ()
                if axis not in axes:
                    continue
                head_scale = SIZE_CUBE_SCALE if mode == "SIZE" else 1
                handle.gizmo.scale_basis = factor*head_scale
                handle.label = f"{axes[axis]} {mode.title()}" if axes[axis] else "Angle"
                if mode == "ROTATE":
                    self.place_ring(context, handle, pos, size, frame)
                elif directions[axis].length > limit:
                    self.place_arrow(handle, mode, pos, directions[axis].normalized(), size, visible, frame[axis],
                                     head_scale)

    def draw_link(self, context, pos, extent, visible):
        if visible:
            linked = context.window_manager.greybrowser.mapping_link_axes
            gizmo_readout.set_link(context, gizmo_readout.link_text(self.uv, linked),
                                  pos+Vector((.85*extent, -.85*extent)), linked=linked)
        else:
            gizmo_readout.set_link(context)

    def place_arrow(self, handle, mode, pos, direction, size, visible, axis, head_scale):
        start, end = axis_range(mode, visible)
        axis = axis.normalized()
        basis = axis.to_track_quat("Z", "Y").to_matrix().to_4x4()
        basis.translation = self.display_anchor
        gizmo = handle.gizmo
        gizmo.matrix_basis = basis
        # Compensate for the larger native box without stretching the stem.
        gizmo.matrix_offset = Matrix.Translation((0, 0, start/head_scale))
        gizmo.length = (end-start)/head_scale
        gizmo.draw_options = {"STEM"} if mode == "SIZE" or len(visible) == 1 else set()
        handle.operator.drag_vector = direction
        handle.tip = tuple(pos+direction*(size*end))

    def place_ring(self, context, handle, pos, size, frame):
        first = frame[(handle.axis+1)%3].normalized()
        normal = first.cross(frame[(handle.axis+2)%3]).normalized()
        second = normal.cross(first).normalized()
        a, b = (projected_direction(context.region, context.region_data, self.display_anchor, v, pos)
                for v in (first, second))
        det = a.x*b.y-a.y*b.x
        length = max(a.length, b.length)
        if not length or abs(det) < .12*length*length:
            return
        basis = Matrix((first, second, normal)).transposed().to_4x4()
        basis.translation = self.display_anchor
        handle.gizmo.matrix_basis = basis
        handle.gizmo.draw_options = set() if self.uv else {"CLIP"}
        handle.gizmo.alpha = 1 if self.uv else .75
        handle.operator.drag_plane = tuple(value/det for value in (b.y, -b.x, -a.y, a.x))
        handle.operator.drag_origin = (pos.x+context.region.x, pos.y+context.region.y)
        handle.tip = tuple(pos+b.normalized()*size)

    def readout(self, context, handle):
        from .mapping_panel import sessions

        panel = sessions.get(context.window.as_pointer())
        if not handle or (not handle.gizmo.is_modal and panel and panel.region == context.region and panel.hover is not None):
            gizmo_readout.set_box(context)
            return
        tip = handle.tip
        if handle.field != "Rotation":
            gizmo = handle.gizmo
            tip = location_3d_to_region_2d(context.region, context.region_data,
                                          gizmo.matrix_world @ Vector((0, 0, gizmo.length)), default=tip)
        self.value_readout(context, handle.field, handle.axis, handle.label, tip, handle.gizmo.is_modal)

    def value_readout(self, context, field, axis, label, tip, modal):
        feedback = mapping_feedback.get(context.window.as_pointer())
        active = modal and feedback and feedback[:2] == (field, axis)
        samples = ([sample[axis] for sample in feedback[3]] if active and feedback[3]
                   else [values(mapping, field)[axis] for mapping in self.mappings])
        if not samples:
            gizmo_readout.set_box(context)
            return
        value = samples[0]
        if active and feedback[2]:
            suffix = feedback[2]
        elif any(not isclose(value, sample, abs_tol=1e-5) for sample in samples[1:]):
            suffix = feedback[4] if active else "Mixed"
        else:
            suffix = f"{degrees(value):.1f}°" if field == "Rotation" else f"{value:.4g}"
        if field == "Scale" and context.window_manager.greybrowser.mapping_link_axes:
            label = "Linked Size"
        if tip:
            gizmo_readout.set_box(context, f"{label}  {suffix}", tip)


class MaterialMappingTool:
    bl_space_type = "VIEW_3D"
    bl_idname = TOOL_ID
    bl_label = "GreyBrowser Controls"
    bl_description = "Open material and lighting controls and adjust texture mapping with viewport gizmos"
    bl_icon = str(Path(__file__).with_name("material_mapping"))
    bl_widget = GREYBROWSER_GGT_MaterialMapping.bl_idname

    @staticmethod
    def draw_settings(context, layout, tool):
        settings = context.window_manager.greybrowser
        layout.prop(settings, "size_scope", text="")


def draw_mode_selector(header, context):
    if mapping_tool_active(context):
        settings = context.window_manager.greybrowser
        row = header.layout.row(align=True)
        row.prop(settings, "mapping_gizmo_mode", expand=True)
        if settings.mapping_gizmo_mode in {"ALL", "SIZE"}:
            row.prop(settings, "mapping_link_axes", text="Link",
                     icon="LINKED" if settings.mapping_link_axes else "UNLINKED", toggle=True)
        row.operator_context = "INVOKE_REGION_WIN"
        row.operator("greybrowser.mapping_panel", text="Controls", icon="PREFERENCES")


class GREYBROWSER_WST_MaterialMappingObject(MaterialMappingTool, bpy.types.WorkSpaceTool):
    bl_context_mode = "OBJECT"


class GREYBROWSER_WST_MaterialMappingEdit(MaterialMappingTool, bpy.types.WorkSpaceTool):
    bl_context_mode = "EDIT_MESH"


tools = (GREYBROWSER_WST_MaterialMappingObject, GREYBROWSER_WST_MaterialMappingEdit)
