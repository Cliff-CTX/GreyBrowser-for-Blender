"""Mouse-positioned control panel for the Material Mapping tool."""

from math import degrees, hypot, isfinite
from types import SimpleNamespace

import bpy
from bpy.props import BoolProperty

from . import backplate_ui, backplates, gizmo_readout, light_cards, light_projection, lighting_controls, world_mapping
from . import material_adjust as adjust
from .material_gizmo import MAPPING_MODES, activate_mapping_tool, mapping_tool_active
from .gpu_browser import Canvas, inside
from .theme import DEFAULT_PALETTE, palette_from


sessions = {}
saved_layout = {}
DEFAULT_SIZE = (416, 0)


def restore_layout(data):
    saved_layout.clear()
    if not isinstance(data, dict):
        return
    for key, limits in (("position", ((0, 1), (0, 1))), ("size", ((330, 1600), (0, 1600)))):
        values = data.get(key)
        if (isinstance(values, list) and len(values) == 2
                and all(type(value) in {int, float} and isfinite(value) and low <= value <= high
                        for value, (low, high) in zip(values, limits))):
            saved_layout[key] = values


def fitted_size(region, scale, size, natural_height):
    return (min(size[0]*scale, region.width-12*scale),
            min(max(size[1], natural_height)*scale, region.height-12*scale))


def placement_span(region, width, height, margin):
    return max(0, region.width-width-2*margin), max(0, region.height-height-2*margin)


def covers_gizmo(context, location):
    panel = sessions.get(context.window.as_pointer()) if context.window else None
    return bool(panel and panel.area == context.area and panel.region == context.region
                and inside(panel.bounds, *location))


def mix_color(first, second, factor):
    return tuple(a+(b-a)*factor for a, b in zip(first, second))


def close_all():
    for panel in tuple(sessions.values()):
        panel.close()


class MappingPanel(Canvas):
    registry = sessions

    def __init__(self, context, anchor):
        super().__init__(context)
        self.anchor = anchor
        self.above = None
        self.position = None
        self.saved_position = saved_layout.get("position")
        self.preferred_size = tuple(saved_layout.get("size", DEFAULT_SIZE))
        self.record_next_draw = self.saved_position is None
        self.drag = None
        self.model = None
        self.world = None
        self.scene_world = None
        self.active_object = None
        self.card = None
        self.photos = None
        self.menu = None
        self.menu_press = None
        self.dirty = True
        self.editing = False

    def refresh(self, context):
        self.dirty = False
        selected = adjust.selected_materials(context, octane=True)
        self.model = SimpleNamespace() if selected else None
        if self.model:
            adjust.prepare_mapping_model(self.model, context, selected)
        self.world = world_mapping.environment(context.scene)
        self.scene_world = context.scene.world
        self.active_object = context.object
        self.card = lighting_controls.active_card(context)
        self.photos = self.backplate_choices(context.scene)

    @staticmethod
    def backplate_choices(scene):
        world = scene.world
        engine = backplate_ui.renderer(scene)
        if not engine or not world or not world.use_nodes:
            return None
        tree = world.node_tree
        photos = backplates.retained_photos(tree, engine)
        if not photos:
            return None
        try:
            active = backplates.active_photo(backplates.target(tree, scene, engine), engine)
        except ValueError:
            return None
        return (active.label if active else "Choose Saved Backplate",
                [(photo.name, photo.label) for photo in photos if photo != active])

    def light_rows(self, obj):
        card = self.card
        if not card:
            return []
        sphere = light_cards.is_sphere(obj)
        rows = [("HDRI Sphere" if sphere else "Light Card", "section", obj.name)]
        if sphere and {"Diffuse", "Reflections"} <= card.toggles.keys():
            rows.append(("Preset", "choice", ("SpherePreset", light_cards.sphere_preset(card), light_cards.PRESETS)))
        if card.shapes:
            current = next((name for value, name in card.shapes if value == obj.data.shape), obj.data.shape)
            rows.append(("Shape", "choice", ("LightShape", current, card.shapes)))
        rows.extend((light_cards.FIELDS[field], "scalar", (field, control.get(), False))
                    for field, control in card.fields.items())
        if card.toggles:
            rows.append(("Light Options", "actions", [(name, "light_toggle", name, bool(getattr(data, prop)))
                                                      for name, (data, prop) in card.toggles.items()]))
        if sphere:
            image = card.image.image
            rows.append(("HDRI", "section", image.name if image else "No Image"))
            return rows
        rule = light_cards.aim_constraint(obj)
        target = rule.target.name if rule and rule.target else "Aim At…"
        aim = [(target, "light_action", "light_aim", bool(rule and rule.target)),
               ("New", "light_action", "light_aim_target", False)]
        if rule:
            aim.append(("Clear", "light_action", "light_clear_aim", False))
        rows.append(("Aim", "actions", aim))
        image = card.image.image
        rows.append(("Light Map", "section", image.name if image else "No Image"))
        return rows

    def close(self):
        super().close()
        try:
            self.area.tag_redraw()
        except ReferenceError:
            pass

    def draw_panel(self, context, _browser):
        if not mapping_tool_active(context):
            return
        feedback = adjust.mapping_feedback.get(self.window)
        if not feedback and (self.dirty or self.editing or self.scene_world != context.scene.world
                             or self.active_object != context.object):
            self.refresh(context)
        self.editing = feedback is not None
        model = self.model
        settings = context.window_manager.greybrowser
        addon = context.preferences.addons.get(__package__)
        style = getattr(addon.preferences, "mapping_panel_style", "BLENDER") if addon else "BLENDER"
        themes = context.preferences.themes
        self.ui_theme = themes[0].user_interface if style == "BLENDER" and themes else None
        if self.ui_theme:
            chrome = self.ui_theme.wcol_menu_back
            self.outline = tuple(chrome.outline)
            self.background = tuple(chrome.inner)
            self.text = (*self.ui_theme.wcol_menu_item.text, 1)
            self.muted = (*chrome.text, 1)
            self.accent = tuple(chrome.inner_sel)
        else:
            self.palette = palette_from(addon.preferences.theme_colors) if addon else DEFAULT_PALETTE
            self.outline, self.background = self.palette.border, (*self.palette.panel[:3], 1)
            self.text, self.muted, self.accent = self.palette.text, self.palette.muted, self.palette.accent
        rows = []
        if model:
            projection = model.projection_choice
            if projection.options:
                rows.append((projection.label, "choice", (projection.property, projection.current, projection.options)))
            rows.extend((label, "vector", field) for label, field in
                        (("Size", "Scale"), ("Offset", "Location"), ("Angle" if model.has_uv else "Rotation", "Rotation"))
                        if field not in model.driven)
            rows.extend((choice.label, "choice", (choice.property, choice.current, choice.options))
                        for choice in model.border_choices if choice.options)
            if model.editable_blend:
                rows.append(("Triplanar Blend", "scalar", ("Blend", model.blend, model.blend_mixed)))
            if model.editable_height:
                rows.append(("Displacement (mm)", "scalar", ("Height", model.displacement_mm, model.height_mixed)))
        show_material = bool(rows)
        groups, projected = light_projection.selection(context)
        if projected:
            owner = context.object.data
            image = light_projection.tagged(owner.node_tree, "image").image
            label = "Light Projection" if len(groups) > 1 else "Spotlight Gobo" if owner.type == "SPOT" else "Area Light Map"
            rows.append((label, "section", image.name if image else "No Image"))
            values = [light_projection.controls(other) for other in groups if other != owner]
            for field, control in projected.items():
                value = control.get()
                mixed = any(abs(other[field].get()-value) > 1e-6 for other in values)
                rows.append((light_projection.FIELDS[field], "scalar", (field, value, mixed)))
        else:
            rows.extend(self.light_rows(context.object))
        if self.world:
            rows.append(("World Environment", "section", self.world.name))
            for field, label in (("WorldRotation", "Rotation"), ("WorldStrength", "Strength")):
                if field in self.world.fields:
                    rows.append((label, "scalar", (field, self.world.fields[field].get(), False)))
        if self.photos:
            active, choices = self.photos
            rows.append(("Camera Backplate", "choice", ("Backplate", active, choices)) if choices
                        else ("Camera Backplate", "section", active))

        header = 65 if show_material else 42
        s = self.scale = min(context.preferences.system.ui_scale, self.region.width/430,
                             self.region.height/(header+60+len(rows)*32))
        width, height = fitted_size(self.region, s, self.preferred_size, header+45+len(rows)*32)
        if self.position is not None:
            left, top = self.position
        elif self.saved_position is not None:
            dx, dy = placement_span(self.region, width, height, 6*s)
            left = 6*s + dx*self.saved_position[0]
            top = 6*s + height + dy*self.saved_position[1]
        elif self.anchor is None:
            left, top = (self.region.width-width)*.5, (self.region.height+height)*.5
        else:
            cursor_x, cursor_y = self.anchor
            left = cursor_x+9*s if cursor_x+width+15*s <= self.region.width else cursor_x-width-9*s
            if self.above is None:
                self.above = cursor_y-height-14*s < 0
            top = cursor_y+height+8*s if self.above else cursor_y-8*s
        left = max(6*s, min(left, self.region.width-width-6*s))
        top = max(height+6*s, min(top, self.region.height-6*s))
        self.bounds = (left, top-height, width, height)
        if self.record_next_draw and self.drag is None:
            self.record_next_draw = False
            self.remember_geometry(context)
        self.hits.clear()
        radius = (20*self.ui_theme.wcol_menu_back.roundness if self.ui_theme else 9)*s
        self.rect(self.bounds, self.outline, radius)
        self.rect((left+s, top-height+s, width-2*s, height-2*s), self.background, max(0, radius-s))
        x, right = left+12*s, left+width-12*s
        self.hits.append(((left, top-38*s, width, 38*s), "drag", None))
        self.rect((x, top-31*s, 3*s, 15*s), self.accent, 1.5*s)
        self.label(x+11*s, top-29*s, "GreyBrowser Controls", 17)
        self.button((right-26*s, top-35*s, 26*s, 24*s), "×", "close")
        grip = (left+width-23*s, top-height+3*s, 20*s, 18*s)
        self.hits.append((grip, "resize", None))
        self.label(grip[0]+3*s, grip[1]+4*s, "◢", 10, self.muted)
        if not rows:
            hint = ("No editable controls for the selection." if model else
                    "Select a GreyBrowser material or light card, or add an HDRI.")
            self.label(x, top-61*s, hint, 12, self.muted, right-x)
            gizmo_readout.draw(through_panel=True)
            return

        field_x = x+132*s
        field_width = right-field_x
        if show_material:
            count = len(model.targets)
            self.label(x, top-55*s, f"{count} material{'s' if count != 1 else ''}", 11, self.muted)
            shared = settings.size_scope == "SHARED"
            scope = "All Uses" if shared else "Selected Faces" if context.mode == "EDIT_MESH" else "Selected Objects"
            self.button((field_x, top-63*s, field_width, 25*s), scope, "scope", active=shared)
        dropdown = None
        for index, (label, kind, data) in enumerate(rows):
            y = top-(header+32+32*index)*s
            self.label(x, y+9*s, label, 11, self.muted, 125*s)
            if kind == "choice":
                key, value, options = data
                self.button((field_x, y, field_width, 27*s), value+"  ▾", "menu", key)
                if key == self.menu:
                    dropdown = (key, y, tuple((token, name) for token, name, *_ in options if token != "KEEP"))
            elif kind == "scalar":
                field, value, mixed = data
                text = "Mixed" if mixed else lighting_controls.format_value(field, value)
                self.number((field_x, y, field_width, 27*s), text, field, 0, feedback, value)
            elif kind == "section":
                self.label(field_x+8*s, y+9*s, data, 11, width=field_width-12*s)
            elif kind == "actions":
                cell = field_width/len(data)
                for column, (text, command, argument, active) in enumerate(data):
                    self.button((field_x+column*cell, y, cell-3*s, 27*s), text, command, argument, active=active)
            else:
                if data == "Scale":
                    linked = settings.mapping_link_axes
                    self.button((x+39*s, y, 88*s, 27*s), gizmo_readout.link_text(model.has_uv, linked),
                                "link", active=linked)
                axes = adjust.mapping_axes(data, model.has_uv)
                for column, (axis, letter) in enumerate(axes):
                    key = f"{data.lower()}_{'xyz'[axis]}"
                    value = getattr(model, key)
                    mixed = key in model.mixed
                    if feedback and feedback[0] == data and feedback[3]:
                        value = feedback[3][0][axis]
                        mixed = any(abs(values[axis]-value) > 1e-5 for values in feedback[3][1:])
                    text = "Mixed" if mixed else f"{degrees(value):.4g}°" if data == "Rotation" else f"{value:.4g}"
                    cell = field_width/len(axes)
                    prefix = f"{letter}  " if letter else ""
                    self.number((field_x+column*cell, y, cell-3*s, 27*s), text, data, axis, feedback, prefix=prefix)
        self.label(x, top-height+13*s, "Drag to adjust · Click to type · Shift for fine adjustment", 11, self.muted, right-x)
        if dropdown:
            key, y, options = dropdown
            line = min(25*s, (height-75*s)/len(options))
            first = min(top-65*s-line, max(top-height+8*s+(len(options)-1)*line, y-line))
            self.rect((field_x-2*s, first-(len(options)-1)*line-2*s, field_width+4*s, len(options)*line+4*s),
                      self.outline, 5*s)
            if self.ui_theme:
                self.rect((field_x-s, first-(len(options)-1)*line-s, field_width+2*s, len(options)*line+2*s),
                          self.background, 4*s)
            for index, (token, name) in enumerate(options):
                self.button((field_x, first-index*line, field_width, line), name, "option", (key, token))
        gizmo_readout.draw(through_panel=True)

    def label(self, x, y, text, size=12, color=None, width=None):
        super().label(x, y, text, size, self.text if color is None else color, width)

    def button(self, rect, text, command, value=None, *, active=False, fraction=0):
        self.hits.append((rect, command, value))
        theme = self.ui_theme
        x, y, w, h = rect
        over = self.hover is not None and inside(rect, *self.hover)
        s = self.scale
        outline = None
        if theme:
            widget = {"number": theme.wcol_num, "menu": theme.wcol_menu, "option": theme.wcol_menu_item,
                      "scope": theme.wcol_toggle, "link": theme.wcol_toggle}.get(command, theme.wcol_tool)
            selected = active or (over and command == "option")
            background = tuple(widget.inner_sel if selected else widget.inner)
            color = (*widget.text_sel, 1) if selected else (*widget.text, 1)
            if over and not selected:
                background = mix_color(background, color, .12)
            if widget.outline[3]:
                outline = tuple(widget.outline)
            radius = widget.roundness*h/2
        else:
            palette = self.palette
            background = palette.selected if active else palette.hover if over else palette.surface
            color, radius = palette.selected_text if active else palette.text, 6*s
        content = rect
        inner_radius = radius
        if outline:
            self.rect(rect, outline, radius)
            content = (x+s, y+s, w-2*s, h-2*s)
            inner_radius = max(0, radius-s)
        self.rect(content, background, inner_radius)
        if fraction > 0:
            ix, iy, iw, ih = content
            fill = tuple(theme.wcol_numslider.item) if theme else self.palette.accent
            self.rect((ix, iy, iw*fraction, ih), mix_color(background, fill, .35), inner_radius)
        super().label(x+9*s, y+(h-9*s)/2, text, 11, color, w-16*s)

    def number(self, rect, text, field, axis, feedback, baseline=0, prefix=""):
        active = feedback is not None and feedback[:2] == (field, axis)
        if active and feedback[2]:
            text = feedback[2]
        fraction = 0
        if field == "Blend":
            try:
                fraction = max(0, min(1, float(text)))
            except ValueError:
                pass
        self.button(rect, prefix+text, "number", (field, axis, baseline), active=active, fraction=fraction)

    def choose(self, context, hit):
        key, value = hit or (None, None)
        settings = context.window_manager.greybrowser
        if key == "close":
            self.close()
        elif key == "option":
            option, token = value
            self.menu = None
            if option == "SpherePreset":
                bpy.ops.greybrowser.light_card_setting(setting=option, value=token)
            elif option == "LightShape":
                bpy.ops.greybrowser.light_card_setting(setting="Shape", value=token)
            elif option == "Backplate":
                bpy.ops.greybrowser.activate_backplate(photo=token)
            else:
                bpy.ops.greybrowser.adjust_materials(scope=settings.size_scope, **{option: token})
            self.dirty = True
        elif self.menu:
            self.menu = None
        elif key == "scope":
            settings.size_scope = "SELECTION" if settings.size_scope == "SHARED" else "SHARED"
        elif key == "link":
            settings.mapping_link_axes = not settings.mapping_link_axes
        elif key == "light_toggle":
            bpy.ops.greybrowser.light_card_setting(setting=value)
            self.dirty = True
        elif key == "light_action":
            operator = getattr(bpy.ops.greybrowser, value)
            if operator.poll():
                operator("INVOKE_DEFAULT" if value == "light_aim" else "EXEC_DEFAULT")
            self.dirty = True
        elif key == "number":
            field, axis, baseline = value
            bpy.ops.greybrowser.drag_texture_size("INVOKE_DEFAULT", from_gizmo=True, numeric=True,
                                                 mapping_field=field, mapping_axis=axis, scalar_start=baseline)
        self.redraw()

    def remember_geometry(self, context):
        from . import remember_popup

        x, y, width, height = self.bounds
        margin = 6*self.scale
        dx, dy = placement_span(self.region, width, height, margin)
        previous = self.saved_position or (.5, .5)
        self.saved_position = [max(0, min(1, (x-margin)/dx)) if dx else previous[0],
                               max(0, min(1, (y-margin)/dy)) if dy else previous[1]]
        saved_layout.update(position=self.saved_position, size=list(self.preferred_size))
        self.position = None
        remember_popup(context.window_manager.greybrowser, context)

    def begin_drag(self, pos, *, resize=False):
        x, y, _, height = self.bounds
        self.menu = None
        self.menu_press = None
        self.hover = None
        self.drag = (resize, pos, (x, y+height), self.bounds[2:], self.preferred_size, self.position)
        self.redraw()

    def move(self, pos):
        resize, start, (left, top), (width, height), _, _ = self.drag
        dx, dy = pos[0]-start[0], pos[1]-start[1]
        if resize:
            self.position = (left, top)
            self.preferred_size = (min(1600, max(330, (width+dx)/self.scale)),
                                   min(1600, max(0, (height-dy)/self.scale)))
        else:
            self.position = (left+dx, top+dy)
        self.redraw()

    def begin_menu(self, hit, pos):
        key, value = hit
        trigger = key == "menu"
        was_open = trigger and self.menu == value
        if trigger:
            self.menu = value
        self.menu_press = (pos, trigger, was_open)
        self.hover = pos
        self.redraw()

    def release_menu(self, context, pos):
        (x, y), trigger, was_open = self.menu_press
        self.menu_press = None
        if trigger and hypot(pos[0]-x, pos[1]-y) < 3*self.scale:
            if was_open:
                self.menu = None
        else:
            hit = self.hit_at(pos)
            if hit and hit[0] == "option" and hit[1][0] == self.menu:
                self.choose(context, hit)
            else:
                self.menu = None
        self.hover = pos if inside(self.bounds, *pos) else None
        self.redraw()


class GREYBROWSER_OT_MappingPanel(bpy.types.Operator):
    bl_idname = "greybrowser.mapping_panel"
    bl_label = "GreyBrowser Controls"
    bl_description = "Open GreyBrowser’s material and lighting controls near the mouse"
    bl_options = {"INTERNAL"}

    at_cursor: BoolProperty(default=True, options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return bool(context.window and context.area and context.area.type == "VIEW_3D"
                    and context.region and context.region.type == "WINDOW" and context.mode in MAPPING_MODES)

    def invoke(self, context, event):
        if "FINISHED" not in activate_mapping_tool(context):
            return {"CANCELLED"}
        window = context.window.as_pointer()
        pos = (event.mouse_x-context.region.x, event.mouse_y-context.region.y)
        anchor = pos if self.at_cursor and inside((0, 0, context.region.width, context.region.height), *pos) else None
        if old := sessions.get(window):
            if old.area == context.area and old.region == context.region:
                old.anchor = anchor
                old.above = None
                old.position = old.drag = None
                old.menu = None
                old.menu_press = None
                old.dirty = True
                old.redraw()
                return {"FINISHED"}
            old.close()
        self.panel = sessions[window] = MappingPanel(context, anchor)
        context.window_manager.modal_handler_add(self)
        context.area.tag_redraw()
        return {"RUNNING_MODAL"}

    def cancel(self, _context):
        self.panel.close()

    def modal(self, context, event):
        panel = self.panel
        if panel.handle is None:
            return {"FINISHED", "PASS_THROUGH"}
        try:
            valid = (context.window and panel.area in context.window.screen.areas[:]
                     and panel.area.type == "VIEW_3D" and panel.region in panel.area.regions[:])
        except ReferenceError:
            valid = False
        if not valid or not mapping_tool_active(context):
            panel.close()
            return {"FINISHED", "PASS_THROUGH"}
        pos = (event.mouse_x-panel.region.x, event.mouse_y-panel.region.y)
        if panel.drag is not None:
            if event.type == "MOUSEMOVE":
                panel.move(pos)
            elif event.type == "LEFTMOUSE" and event.value == "RELEASE":
                panel.move(pos)
                panel.drag = None
                # The last move may not have had a chance to draw before release.
                panel.record_next_draw = True
            elif event.type == "WINDOW_DEACTIVATE" or (event.type == "ESC" and event.value == "PRESS"):
                panel.preferred_size, panel.position = panel.drag[4:6]
                panel.drag = None
                panel.redraw()
            return {"RUNNING_MODAL"}
        over = inside(panel.bounds, *pos)
        if event.type == "MOUSEMOVE":
            previous = panel.hit_at(panel.hover)
            panel.hover = pos if over else None
            if previous != panel.hit_at(panel.hover) or (over and panel.dirty):
                panel.redraw()
            return {"RUNNING_MODAL"} if over else {"PASS_THROUGH"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE" and panel.menu_press is not None:
            with context.temp_override(area=panel.area, region=panel.region):
                panel.release_menu(context, pos)
            return {"RUNNING_MODAL"}
        if event.type == "WINDOW_DEACTIVATE" and panel.menu:
            panel.menu = panel.menu_press = None
            panel.hover = None
            panel.redraw()
        if event.value != "PRESS":
            return {"PASS_THROUGH"}
        if event.type == "ESC":
            if panel.menu:
                panel.menu = panel.menu_press = None
                panel.redraw()
                return {"RUNNING_MODAL"}
            panel.close()
            return {"FINISHED"}
        if event.type == "LEFTMOUSE":
            if not over:
                panel.menu = panel.menu_press = None
                panel.hover = None
                panel.dirty = True
                panel.redraw()
                return {"PASS_THROUGH"}
            hit = panel.hit_at(pos)
            if hit and hit[0] in {"drag", "resize"}:
                panel.begin_drag(pos, resize=hit[0] == "resize")
            elif hit and hit[0] in {"menu", "option"}:
                panel.begin_menu(hit, pos)
            else:
                with context.temp_override(area=panel.area, region=panel.region):
                    panel.choose(context, hit)
            return {"RUNNING_MODAL"} if panel.handle is not None else {"FINISHED"}
        if event.type == "RIGHTMOUSE" and over:
            panel.menu = panel.menu_press = None
            panel.redraw()
            return {"RUNNING_MODAL"}
        panel.dirty = True
        return {"PASS_THROUGH"}
