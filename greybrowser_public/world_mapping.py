"""Editable controls for the active GreyBrowser lighting environment."""

from dataclasses import dataclass
from math import radians
from pathlib import Path

from . import octane_shader, shader
from .control_binding import Control
from .world_edit import WorldEdit


FIELDS = {"WorldRotation": "Environment Rotation", "WorldStrength": "Environment Strength"}


def source(socket):
    if socket and len(socket.links) == 1 and not socket.links[0].is_muted:
        node = socket.links[0].from_node
        if not node.mute:
            return node
    return None


@dataclass
class Environment:
    name: str
    fields: dict[str, Control]


def editable_input(node, name):
    socket = node.inputs.get(name)
    return socket if socket and not socket.is_linked and getattr(socket, "enabled", True) else None


def environment(scene):
    world = scene.world
    if not scene.is_editable or not world or not world.use_nodes or not world.node_tree:
        return None
    tree = world.node_tree
    octane = scene.render.engine == "octane"
    if octane:
        lighting, _ = octane_shader.world_sockets(tree)
        background = source(lighting)
        if not background or background.bl_idname != "OctaneTextureEnvironment":
            return None
        image = source(background.inputs.get("Texture"))
        if not image or image.bl_idname != "OctaneRGBImage":
            return None
    else:
        background = source(shader.world_lighting_surface(tree, scene))
        if not background or background.type != "BACKGROUND":
            return None
        image = source(background.inputs.get("Color"))
        if not image or image.type != "TEX_ENVIRONMENT":
            return None
    if not image.get("greybrowser_environment") or not image.image:
        return None

    fields = {}
    if octane:
        projection = source(image.inputs.get("Projection"))
        if projection and projection.bl_idname == "OctaneSpherical":
            transform = source(projection.inputs.get("Sphere transformation"))
            if transform and transform.bl_idname == "Octane3DTransformation" and transform.label == "HDRI Orientation":
                if rotation := editable_input(transform, "Rotation"):
                    # The stock GreyBrowser spherical setup uses -90° as its zero heading.
                    fields["WorldRotation"] = Control(rotation, axis=1, offset=-90)
    else:
        # Blender applies this built-in transform even for legacy HDRIs with an unconnected Vector.
        fields["WorldRotation"] = Control(image.texture_mapping, "rotation", axis=2, factor=radians(1))
    if strength := editable_input(background, "Power" if octane else "Strength"):
        fields["WorldStrength"] = Control(strength, minimum=0)
    bitmap = image.image
    name = Path(bitmap.filepath).stem if bitmap.filepath else bitmap.name
    return Environment(name or bitmap.name, fields) if fields else None


class Preview:
    def __init__(self, scene, field):
        managed = environment(scene)
        if not managed or field not in managed.fields:
            raise ValueError("This HDRI control is no longer available")
        self.edit = WorldEdit(scene)
        self.copied = self.edit.world != self.edit.original
        try:
            if self.copied:
                self.edit.publish()
                managed = environment(scene)
                if not managed or field not in managed.fields:
                    raise ValueError("This HDRI control is no longer available")
            self.control = managed.fields[field]
            self.initial = self.control.get()
        except Exception:
            self.edit.discard()
            raise

    def update(self, value):
        self.control.set(value)

    def restore(self):
        if self.copied:
            self.edit.discard()
        else:
            self.control.set(self.initial)
