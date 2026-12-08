"""Screen-space geometry and hit testing for the mapping gizmo."""

from dataclasses import dataclass
from math import atan2, cos, hypot, pi, sin, sqrt

import blf
import gpu
from gpu_extras.batch import batch_for_shader


AXES = ((1, 0), (0, 1), (-1/sqrt(2), -1/sqrt(2)))
RING_ARC = pi*.19
regions = {}
active_handles = {}
uv_angles = {}
shader = None


@dataclass(frozen=True)
class Handle:
    mode: str
    axis: int
    label: str
    center: tuple
    direction: tuple
    first: float
    last: float
    radius: float
    color: tuple
    arc: float = 0

    @property
    def key(self):
        return self.mode, self.axis

    @property
    def tip(self):
        x, y = self.center
        dx, dy = self.direction
        return x+dx*self.last, y+dy*self.last

    def hit(self, location):
        x, y = location[0]-self.center[0], location[1]-self.center[1]
        dx, dy = self.direction
        if self.mode == "ROTATE":
            angle = atan2(dx*y-dy*x, dx*x+dy*y)
            return abs(hypot(x, y)-self.last) <= self.radius and abs(angle) <= self.arc
        along = x*dx+y*dy
        if self.first <= along <= self.last-self.radius:
            return abs(dx*y-dy*x) <= self.radius*.45
        if self.mode == "SIZE":
            tx, ty = self.tip
            return max(abs(location[0]-tx), abs(location[1]-ty)) <= self.radius
        return abs(dx*y-dy*x) <= self.radius and self.last-self.radius <= along <= self.last+self.radius


def geometry(mode, axis, label, center, size, scale, color, *, uv, visible):
    direction = (0, 1) if uv and mode == "ROTATE" else AXES[axis]
    if mode == "ROTATE":
        return Handle(mode, axis, label, center, direction, 0, size, 6*scale, color, pi if uv else RING_ARC)
    if mode == "SIZE":
        extent = .68 if visible - {"SIZE"} else .86
        return Handle(mode, axis, label, center, direction, .14*size, extent*size, 7*scale, color)
    if "ROTATE" in visible:
        start, end = 1.12, 1.36
    elif "SIZE" in visible:
        start, end = .84, 1.16
    else:
        start, end = .14, 1
    return Handle(mode, axis, label, center, direction, start*size, end*size, 6*scale, color)


def triangles(handle, scale):
    x, y = handle.center
    dx, dy = handle.direction
    thickness = 1.7*scale
    if handle.mode == "ROTATE":
        amount = 64 if handle.arc == pi else 20
        middle = atan2(dy, dx)
        angles = [middle+handle.arc*(2*i/amount-1) for i in range(amount+1)]
        inner = [(x+cos(angle)*(handle.last-thickness), y+sin(angle)*(handle.last-thickness)) for angle in angles]
        outer = [(x+cos(angle)*(handle.last+thickness), y+sin(angle)*(handle.last+thickness)) for angle in angles]
        return [point for i in range(amount)
                for point in (inner[i], outer[i], outer[i+1], inner[i], outer[i+1], inner[i+1])]

    tx, ty = handle.tip
    start = (x+dx*handle.first, y+dy*handle.first)
    end = (tx-dx*handle.radius*.5, ty-dy*handle.radius*.5)
    ox, oy = -dy*thickness, dx*thickness
    a, b = (start[0]+ox, start[1]+oy), (start[0]-ox, start[1]-oy)
    c, d = (end[0]-ox, end[1]-oy), (end[0]+ox, end[1]+oy)
    if handle.mode == "OFFSET":
        r = handle.radius
        head = [(tx+dx*r, ty+dy*r), (tx-dx*r-dy*r, ty-dy*r+dx*r), (tx-dx*r+dy*r, ty-dy*r-dx*r)]
    else:
        r = handle.radius*.76
        low, high = (tx-r, ty-r), (tx+r, ty+r)
        head = [low, (high[0], low[1]), high, low, high, (low[0], high[1])]
    return [a, b, c, a, c, d, *head]


def draw(region_key, scale):
    global shader
    if not (handles := regions.get(region_key)):
        return
    highlight = active_handles.get(region_key)
    vertices, colors = [], []
    for handle in handles.values():
        points = triangles(handle, scale)
        color = tuple(.3+.7*component for component in handle.color) if highlight == handle.key else handle.color
        vertices.extend(points)
        colors.extend([(*color, 1)]*len(points))
    if region_key in uv_angles and (ring := handles.get(("ROTATE", 2))):
        x, y = ring.center
        angle = uv_angles[region_key]
        center = (x-sin(angle)*ring.last, y+cos(angle)*ring.last)
        edge = [(center[0]+cos(i*pi/12)*10*scale, center[1]+sin(i*pi/12)*10*scale) for i in range(24)]
        for i in range(24):
            vertices.extend((center, edge[i], edge[(i+1)%24]))
            colors.extend([(*ring.color, 1)]*3)
    if shader is None:
        shader = gpu.shader.from_builtin("SMOOTH_COLOR")
    shader.bind()
    batch_for_shader(shader, "TRIS", {"pos": vertices, "color": colors}).draw(shader)
    outer = {}
    for handle in handles.values():
        if handle.label != "Angle" and (handle.axis not in outer or handle.last > outer[handle.axis].last):
            outer[handle.axis] = handle
    blf.size(0, max(8, round(11*scale)))
    for handle in outer.values():
        label = handle.label.split()[0]
        x, y = handle.tip
        dx, dy = handle.direction
        width, height = blf.dimensions(0, label)
        blf.color(0, *handle.color, 1)
        blf.position(0, x+dx*13*scale-width/2, y+dy*13*scale-height/2, 0)
        blf.draw(0, label)


def clear():
    global shader
    regions.clear()
    active_handles.clear()
    uv_angles.clear()
    shader = None
