"""Screen-space labels, links, and dial markers for mapping gizmos."""

from dataclasses import dataclass
from math import cos, pi, sin

import blf
import bpy
import gpu
from bpy_extras.view3d_utils import location_3d_to_region_2d
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from . import flat_gizmo, lighting_controls


boxes = {}
links = {}
link_rects = {}
uv_guides = {}
below_row_1 = {}
below_row_1_rects = {}
below_row_2_rects = {}
BELOW_ROW_1_LABELS = ("P", "Projection  ▾", "Image Border  ▾")
GIZMO_DOT_RADIUS = 10
GIZMO_DRAG_COLOR = (.98, .62, .22, 1)
gizmo_positions = {}
drag_dots = {}
handler = None
shader = None
quad = None
disc = None


def link_text(uv, linked):
    return f"Link {'UV' if uv else 'XYZ'}  {'On' if linked else 'Off'}"


def key(context):
    return tuple(region.as_pointer() for region in (context.window, context.area, context.region))


@dataclass
class GizmoPosition:
    offset: tuple = (0, 0)
    locked: tuple | None = None
    natural: tuple | None = None
    click: tuple | None = None

    def center(self, natural, width, height):
        self.natural = tuple(natural) if natural is not None else None
        point = self.locked
        if point is None and self.natural is not None:
            point = tuple(a+b for a, b in zip(self.natural, self.offset))
        if point is None:
            return None
        x, y = point
        return Vector((max(0, min(width, x)), max(0, min(height, y))))

    def toggle_lock(self, center):
        if self.locked is None:
            if center is not None:
                self.locked = tuple(center)
        else:
            if center is not None and self.natural is not None:
                self.offset = tuple(a-b for a, b in zip(center, self.natural))
            self.locked = None


def gizmo_position(context):
    return gizmo_positions.setdefault(key(context), GizmoPosition())


def set_box(context, text=None, anchor=None):
    if text:
        boxes[key(context)] = (text, tuple(anchor))
    else:
        boxes.pop(key(context), None)


def set_link(context, text=None, anchor=None, *, linked=False):
    region_key = key(context)
    if text:
        highlighted = links.get(region_key, (None, None, False, False))[3]
        links[region_key] = (text, tuple(anchor), linked, highlighted)
    else:
        links.pop(region_key, None)
        link_rects.pop(region_key, None)


def set_link_highlight(context, highlighted):
    region_key = key(context)
    if region_key in links:
        links[region_key] = (*links[region_key][:3], highlighted)


def set_uv_guide(context, pivot=None, widget=None, angle=None, *, size_multiplier=1):
    region_key = key(context)
    if widget is None:
        uv_guides.pop(region_key, None)
    else:
        uv_guides[region_key] = (pivot.copy(), widget, angle, size_multiplier)


def set_below_row_1(context, pivot=None, extent=0):
    region_key = key(context)
    if pivot is None:
        below_row_1.pop(region_key, None)
        below_row_1_rects.pop(region_key, None)
        drag_dots.pop(region_key, None)
    else:
        below_row_1[region_key] = (tuple(pivot), extent)


def clear():
    boxes.clear()
    links.clear()
    link_rects.clear()
    uv_guides.clear()
    below_row_1.clear()
    below_row_1_rects.clear()
    below_row_2_rects.clear()
    gizmo_positions.clear()
    drag_dots.clear()
    flat_gizmo.clear()


def intersects(first, second):
    x, y, w, h = first
    a, b, aw, ah = second
    return x < a+aw and a < x+w and y < b+ah and b < y+h


def contains(rect, location):
    x, y, w, h = rect
    return x <= location[0] < x+w and y <= location[1] < y+h


def place_box(anchor, size, viewport, panel=None, *, reserved=()):
    x, y = anchor
    w, h = size
    vw, vh = viewport
    candidates = [(x+12, y+10), (x-w-12, y+10), (x+12, y-h-10), (x-w-12, y-h-10)]
    if panel:
        px, py, pw, ph = panel
        sx, sy = max(4, min(x-w/2, vw-w-4)), max(4, min(y-h/2, vh-h-4))
        beyond = ((px+pw+8, sy), (px-w-8, sy), (sx, py+ph+8), (sx, py-h-8))
        candidates.extend(sorted(beyond, key=lambda point: (point[0]+w/2-x)**2+(point[1]+h/2-y)**2))
    for left, bottom in candidates:
        rect = (left, bottom, w, h)
        if (4 <= left <= vw-w-4 and 4 <= bottom <= vh-h-4
                and (panel is None or not intersects(rect, panel))
                and not any(intersects(rect, other) for other in reserved)):
            return rect
    return None


def rectangle(rect, color):
    x, y, width, height = rect
    shader.uniform_float("color", color)
    with gpu.matrix.push_pop():
        gpu.matrix.translate((x, y, 0))
        gpu.matrix.scale((width, height, 1))
        quad.draw(shader)


def paint_box(rect, text, widget, scale, *, selected=False):
    edge = tuple(widget.outline) if widget else (.32,.35,.42,1)
    background = tuple(widget.inner_sel if selected else widget.inner) if widget else (.08,.09,.12,.96)
    text_color = (*(widget.text_sel if selected else widget.text), 1) if widget else (.95,.95,.97,1)
    x, y, w, h = rect
    _, height = blf.dimensions(0, text)
    rectangle(rect, edge)
    rectangle((x+1, y+1, w-2, h-2), background)
    blf.color(0, *text_color)
    blf.position(0, x+8*scale, y+(h-height)/2, 0)
    blf.draw(0, text)


def box_size(text, scale):
    width, height = blf.dimensions(0, text)
    return width+16*scale, max(height+10*scale, 22*scale)


def uv_positions(context, guide):
    pivot, widget, angle, size_multiplier = guide
    view, region = context.region_data, context.region
    if view is None:
        return None, None
    matrix = widget.matrix_world
    unit = matrix.to_scale().x/size_multiplier
    center = location_3d_to_region_2d(region, view, pivot)
    edge = location_3d_to_region_2d(region, view, pivot+view.view_rotation @ Vector((0, unit, 0)))
    link_center = (center.x, center.y-(edge-center).length*.60) if center is not None and edge is not None else None
    marker = (location_3d_to_region_2d(region, view, matrix @ Vector((-sin(angle), cos(angle), 0)))
              if angle is not None else None)
    return link_center, marker


def paint_jog(point, radius, color):
    with gpu.matrix.push_pop():
        gpu.matrix.translate((*point, 0))
        gpu.matrix.scale((radius, radius, 1))
        shader.uniform_float("color", (*color, 1))
        disc.draw(shader)


def drag_dot_bounds(pivot, extent, scale, viewport, reserved):
    if pivot is None:
        return None
    radius = GIZMO_DOT_RADIUS*scale
    distance = .78*extent+radius
    x, y = pivot
    for dx, dy in ((-1, 1), (1, 1), (-1, -1), (1, -1)):
        center = (x+dx*distance, y+dy*distance)
        rect = (center[0]-radius, center[1]-radius, 2*radius, 2*radius)
        left, bottom, width, height = rect
        if (0 <= left <= viewport[0]-width and 0 <= bottom <= viewport[1]-height
                and not any(intersects(rect, box) for box in reserved)):
            return center, radius, rect
    return None


def paint_drag_dot(center, radius, locked):
    paint_jog(Vector(center), radius, GIZMO_DRAG_COLOR[:3])
    if locked:
        x, y = center
        s = radius/GIZMO_DOT_RADIUS
        ink = (.12, .08, .045, 1)
        rectangle((x-3*s, y, 6*s, 6*s), ink)
        rectangle((x-1.6*s, y, 3.2*s, 4.5*s), GIZMO_DRAG_COLOR)
        rectangle((x-4.5*s, y-5*s, 9*s, 7*s), ink)


def position_row(x, bottom, widths, height, gap, viewport, panel):
    width = sum(widths) + gap*(len(widths)-1)
    left = x - width/2
    bounds = (left, bottom, width, height)
    vw, vh = viewport
    if (left < 0 or bottom < 0 or left+width > vw or bottom+height > vh
            or panel and intersects(bounds, panel)):
        return ()
    rects = []
    for cell in widths:
        rects.append((left, bottom, cell, height))
        left += cell+gap
    return tuple(rects)


def paint_lighting_slider(rect, field, fields, interface, scale, feedback):
    widget = getattr(interface, "wcol_numslider", None)
    value = fields[field].get()
    text = lighting_controls.format_value(field, value)
    active = bool(feedback and feedback[0] == field)
    if active and feedback[2]:
        text = feedback[2]
    label = lighting_controls.viewport_label(field, fields)
    paint_box(rect, f"{label}  {text}", widget, scale, selected=active)
    _, span = lighting_controls.VIEWPORT_FIELDS[field]
    if span is None:
        return
    x, y, w, _ = rect
    circular = field in {"WorldRotation", "SphereRotation", "SphereTilt"}
    fraction = (value % span)/span if circular else max(0, min(1, value/span))
    if fraction:
        fill = tuple(widget.item) if widget else (.46,.42,.91,1)
        rectangle((x+1, y+1, (w-2)*fraction, 2*scale), fill)


def draw(*, through_panel=False):
    from .mapping_panel import sessions
    from .material_adjust import mapping_feedback
    from .material_gizmo import mapping_tool_active

    global shader, quad, disc
    context = bpy.context
    if not (context.window and context.area and context.region and context.space_data):
        return
    region_key = key(context)
    cached = boxes.get(region_key)
    link = links.get(region_key)
    guide = uv_guides.get(region_key)
    pivot, extent = below_row_1.get(region_key, (None, 0))
    if not (context.space_data.show_gizmo and context.space_data.show_gizmo_tool and mapping_tool_active(context)):
        set_box(context)
        set_link(context)
        set_uv_guide(context)
        set_below_row_1(context)
        below_row_2_rects.pop(region_key, None)
        flat_gizmo.regions.pop(region_key, None)
        flat_gizmo.active_handles.pop(region_key, None)
        flat_gizmo.uv_angles.pop(region_key, None)
        return
    if not through_panel:
        flat_gizmo.draw(region_key, context.preferences.system.ui_scale)
    panel = sessions.get(context.window.as_pointer())
    in_panel_view = panel and panel.area == context.area and panel.region == context.region
    # In the panel's viewport, wait until the panel has laid out its current bounds.
    if in_panel_view and not through_panel:
        return
    scale = context.preferences.system.ui_scale
    blf.size(0, round(12*scale))
    bounds = panel.bounds if in_panel_view else None
    viewport = (context.region.width, context.region.height)
    link_center, jog = uv_positions(context, guide) if guide else (None, None)
    radius = GIZMO_DOT_RADIUS*scale
    jog_rect = (jog.x-radius, jog.y-radius, 2*radius, 2*radius) if jog is not None else None
    if bounds and jog_rect and intersects(jog_rect, bounds):
        jog = jog_rect = None
    link_rect = None
    if link:
        width, height = box_size(link[0], scale)
        if guide:
            if link_center is not None:
                x, y = link_center
                candidate = (x-width/2, y-height/2, width, height)
                if (width/2 <= x <= viewport[0]-width/2 and height/2 <= y <= viewport[1]-height/2
                        and not (bounds and intersects(candidate, bounds))
                        and not (jog_rect and intersects(candidate, jog_rect))):
                    link_rect = candidate
        else:
            link_rect = place_box(link[1], (width, height), viewport, bounds)
    if link_rect:
        link_rects[region_key] = link_rect
    else:
        link_rects.pop(region_key, None)
    row_rects = ()
    sizes = tuple(box_size(label, scale) for label in BELOW_ROW_1_LABELS)
    row_height = max(h for _, h in sizes)
    row_top = viewport[1]*.5
    if pivot is not None:
        if link_center is not None:
            extent = (pivot[1]-link_center[1])/.60
        row_top = pivot[1]-extent-14*scale
        row_rects = position_row(pivot[0], row_top-row_height, [row_height, *(w for w, _ in sizes[1:])],
                                 row_height, 4*scale, viewport, bounds)
    if row_rects:
        below_row_1_rects[region_key] = row_rects
    else:
        below_row_1_rects.pop(region_key, None)
    fields = lighting_controls.viewport_fields(context)
    slider_rects = {}
    if fields:
        x = pivot[0] if pivot is not None else viewport[0]/2
        bottom = row_top-2*row_height-4*scale if pivot is not None else 24*scale
        gap = 4*scale
        projection_fields = {"LightScaleU", "LightScaleV", "LightOffsetU", "LightOffsetV", "LightAngle"}
        groups = ([field for field in fields if field not in projection_fields],
                  [field for field in fields if field in projection_fields])
        for index, group in enumerate(groups):
            if not group:
                continue
            widths = [max(118*scale, box_size(lighting_controls.viewport_label(field, fields)+"  -999.9 K", scale)[0])
                      for field in group]
            row_y = bottom + index*(row_height+gap)*(1 if pivot is None else -1)
            rectangles = position_row(x, row_y, widths, row_height, gap, viewport, bounds)
            slider_rects.update(zip(group, rectangles))
    if slider_rects:
        below_row_2_rects[region_key] = slider_rects
    else:
        below_row_2_rects.pop(region_key, None)
    reserved = (*row_rects, *slider_rects.values(), *(box for box in (link_rect, jog_rect, bounds) if box))
    dot = drag_dot_bounds(pivot, extent, scale, viewport, reserved)
    if dot:
        drag_dots[region_key] = dot[:2]
        reserved = (*reserved, dot[2])
    else:
        drag_dots.pop(region_key, None)
    rect = (place_box(cached[1], box_size(cached[0], scale), viewport, bounds, reserved=reserved) if cached else None)
    if not rect and not link_rect and jog is None and not dot and not row_rects and not slider_rects:
        return
    themes = context.preferences.themes
    interface = themes[0].user_interface if themes else None
    if shader is None:
        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        quad = batch_for_shader(shader, "TRI_FAN", {"pos": ((0,0), (1,0), (1,1), (0,1))})
        disc = batch_for_shader(shader, "TRI_FAN", {"pos": tuple((cos(i*pi/12), sin(i*pi/12)) for i in range(24))})
    prior = gpu.state.blend_get()
    gpu.state.blend_set("ALPHA")
    try:
        shader.bind()
        if jog is not None:
            dial = guide[1]
            paint_jog(jog, radius, dial.color_highlight if dial.is_highlight else dial.color)
        if dot:
            paint_drag_dot(*dot[:2], gizmo_position(context).locked is not None)
        if link_rect:
            paint_box(link_rect, link[0], getattr(interface, "wcol_toggle", None), scale,
                      selected=link[2] or link[3])
        for label, button in zip(BELOW_ROW_1_LABELS, row_rects):
            paint_box(button, label, getattr(interface, "wcol_menu", None), scale)
        feedback = mapping_feedback.get(context.window.as_pointer()) if slider_rects else None
        for field, slider in slider_rects.items():
            paint_lighting_slider(slider, field, fields, interface, scale, feedback)
        if rect:
            paint_box(rect, cached[0], getattr(interface, "wcol_tooltip", None), scale)
    finally:
        gpu.state.blend_set(prior)


def register():
    global handler
    if not bpy.app.background:
        handler = bpy.types.SpaceView3D.draw_handler_add(draw, (), "WINDOW", "POST_PIXEL")


def unregister():
    global handler, shader, quad, disc
    if handler is not None:
        bpy.types.SpaceView3D.draw_handler_remove(handler, "WINDOW")
        handler = None
    clear()
    shader = quad = disc = None
