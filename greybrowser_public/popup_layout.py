"""Saved placement for Blender's native operator popups."""

import bpy


layouts = {}
KEYS = {"library_folders", "asset_info", "preview", "full_preview"}


def restore(data):
    layouts.clear()
    if not isinstance(data, dict):
        return
    for key in KEYS & data.keys():
        value = data[key]
        if not isinstance(value, dict):
            continue
        width, x, y = (value.get(name) for name in ("width", "x", "y"))
        if (type(width) is int and 0 <= width <= 2400
                and all(type(value) is int and 0 <= value <= 100 for value in (x, y))
                and type(value.get("custom_position")) is bool):
            layouts[key] = value.copy()


def remember(operator, context):
    if getattr(operator, "loading_popup_layout", False):
        return
    from . import remember_popup

    layouts[operator.popup_layout_key] = {
        "width": operator.popup_width,
        "x": operator.popup_x,
        "y": operator.popup_y,
        "custom_position": operator.popup_custom_position,
    }
    remember_popup(context.window_manager.greybrowser, context)


class PopupLayout:
    popup_width: bpy.props.IntProperty(
        name="Width", description="Popup width at next open. Set to 0 for automatic width",
        default=0, min=0, max=2400, options={"SKIP_SAVE"}, update=remember)
    popup_custom_position: bpy.props.BoolProperty(
        name="Custom Position", default=False, options={"SKIP_SAVE"}, update=remember)
    popup_x: bpy.props.IntProperty(
        name="Horizontal", subtype="PERCENTAGE", default=50, min=0, max=100,
        options={"SKIP_SAVE"}, update=remember)
    popup_y: bpy.props.IntProperty(
        name="Vertical", subtype="PERCENTAGE", default=50, min=0, max=100,
        options={"SKIP_SAVE"}, update=remember)
    show_popup_layout: bpy.props.BoolProperty(name="Popup Placement", options={"SKIP_SAVE"})

    def load_popup_layout(self):
        data = layouts.get(self.popup_layout_key, {})
        self.loading_popup_layout = True
        try:
            self.popup_width = data.get("width", 0)
            self.popup_custom_position = data.get("custom_position", False)
            self.popup_x = data.get("x", 50)
            self.popup_y = data.get("y", 50)
        finally:
            self.loading_popup_layout = False

    def draw_popup_layout(self, layout):
        row = layout.row(align=True)
        row.prop(self, "show_popup_layout", icon="PREFERENCES", toggle=True)
        if self.show_popup_layout:
            box = layout.box()
            box.prop(self, "popup_width")
            box.prop(self, "popup_custom_position")
            if self.popup_custom_position:
                coordinates = box.row(align=True)
                coordinates.prop(self, "popup_x")
                coordinates.prop(self, "popup_y")
            box.label(text="Applies next time you open this popup")

    def invoke_saved_popup(self, context, event, width, height, *, centered=False, width_limit=None):
        window = context.window
        scale = context.preferences.system.ui_scale
        width = min(max(150, self.popup_width or width), window.width/scale-12)
        if width_limit is not None:
            width = min(width, width_limit)
        width = max(1, int(width))
        if not self.popup_custom_position and not centered:
            return context.window_manager.invoke_popup(self, width=width)
        w, h = width*scale, min(window.height, height*scale)
        x = round((window.width-w)*(self.popup_x/100 if self.popup_custom_position else .5))
        y = round(h + (window.height-h)*(self.popup_y/100 if self.popup_custom_position else .5))
        try:
            window.cursor_warp(x, y)
            return context.window_manager.invoke_popup(self, width=width)
        finally:
            if event:
                window.cursor_warp(event.mouse_x, event.mouse_y)
