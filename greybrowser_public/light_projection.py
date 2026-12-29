"""Image projection on existing Area and Spot lights."""

from dataclasses import dataclass
from math import degrees, radians

import bpy

from . import octane_shader
from .control_binding import Control, PropertyPreview
from .light_cards import is_card


TAG = "greybrowser_light_projection"
FIELDS = {
    "LightPower": "Power", "LightSize": "Size", "LightWidth": "Width", "LightHeight": "Height",
    "LightCone": "Cone Angle", "LightConeWidth": "Cone Width", "LightSoftness": "Edge Softness",
    "LightScaleU": "Image Scale U", "LightScaleV": "Image Scale V",
    "LightOffsetU": "Image Offset U", "LightOffsetV": "Image Offset V", "LightAngle": "Image Rotation",
}


def selected(context, kind=None):
    if context.mode != "OBJECT":
        return []
    return [obj for obj in context.view_layer.objects.selected if obj.type == "LIGHT" and obj.is_editable
            and obj.data.type in {"AREA", "SPOT"} and (kind is None or obj.data.type == kind)
            and not is_card(obj)]


def tagged(tree, role):
    return next((node for node in tree.nodes if node.get(TAG) == role), None) if tree else None


def source(socket):
    return socket.links[0].from_node if socket and socket.is_linked else None


def output_node(tree):
    outputs = [node for node in tree.nodes if node.bl_idname == "ShaderNodeOutputLight"]
    output = next((node for node in outputs if node.is_active_output), outputs[0] if outputs else None)
    if output is None:
        output = tree.nodes.new("ShaderNodeOutputLight")
    return output


def cycles_projection(light, bitmap):
    tree = light.node_tree
    output = output_node(tree)
    surface = output.inputs["Surface"]
    emission = source(surface)
    if emission is None:
        emission = tree.nodes.new("ShaderNodeEmission")
        tree.links.new(emission.outputs[0], surface)
    if emission.bl_idname != "ShaderNodeEmission":
        raise ValueError(f"{light.name}: the Light Output needs a directly connected Emission node")

    frame = tree.nodes.new("NodeFrame")
    frame[TAG] = light.type
    frame.label = "GreyBrowser Gobo" if light.type == "SPOT" else "GreyBrowser Light Map"
    frame.location = (emission.location_absolute.x - 1560, emission.location_absolute.y)

    def add(kind, label, x, y=0):
        node = tree.nodes.new(kind)
        node.parent = frame
        node.label = label
        node.location = (x, y)
        return node

    vec = add("ShaderNodeNewGeometry", "Light Coordinates", 0)
    if light.type == "SPOT":
        direction = add("ShaderNodeVectorTransform", "Direction in Light Space", 180)
        direction.vector_type = "VECTOR"
        direction.convert_from, direction.convert_to = "WORLD", "OBJECT"
        tree.links.new(vec.outputs["Incoming"], direction.inputs["Vector"])
        z = add("ShaderNodeSeparateXYZ", "Depth", 360, -230)
        tree.links.new(direction.outputs[0], z.inputs[0])
        depth = add("ShaderNodeMath", "Absolute Depth", 540, -230)
        depth.operation = "ABSOLUTE"
        tree.links.new(z.outputs["Z"], depth.inputs[0])
        plane = add("ShaderNodeVectorMath", "Perspective Divide", 720)
        plane.operation = "DIVIDE"
        tree.links.new(direction.outputs[0], plane.inputs[0])
        tree.links.new(depth.outputs[0], plane.inputs[1])
    else:
        plane = add("ShaderNodeVectorMath", "Center Area Coordinates", 180)
        plane.operation = "SUBTRACT"
        plane.inputs[1].default_value = (.5, .5, 0)
        tree.links.new(vec.outputs["Parametric"], plane.inputs[0])

    mapping = add("ShaderNodeMapping", "Image Transform", 900)
    mapping[TAG] = "transform"
    mapping.vector_type = "TEXTURE"
    tree.links.new(plane.outputs[0], mapping.inputs["Vector"])
    center = add("ShaderNodeVectorMath", "Image Center", 1100)
    center.operation = "ADD"
    center.inputs[1].default_value = (.5, .5, 0)
    tree.links.new(mapping.outputs[0], center.inputs[0])
    image = add("ShaderNodeTexImage", "Projected Image", 1280)
    image[TAG] = "image"
    image.image = bitmap
    image.extension = "CLIP" if light.type == "SPOT" else "EXTEND"
    tree.links.new(center.outputs[0], image.inputs["Vector"])

    color = emission.inputs["Color"]
    multiply = add("ShaderNodeMixRGB", "Multiply Light Color", 1490)
    multiply.blend_type = "MULTIPLY"
    multiply.inputs[0].default_value = 1
    multiply.inputs[1].default_value = color.default_value
    if color.is_linked:
        tree.links.new(color.links[0].from_socket, multiply.inputs[1])
    if light.type == "SPOT":
        alpha = add("ShaderNodeMixRGB", "Mask Transparent Pixels", 1490, -235)
        alpha.blend_type = "MULTIPLY"
        alpha.inputs[0].default_value = 1
        tree.links.new(image.outputs["Color"], alpha.inputs[1])
        tree.links.new(image.outputs["Alpha"], alpha.inputs[2])
        tree.links.new(alpha.outputs[0], multiply.inputs[2])
    else:
        tree.links.new(image.outputs["Color"], multiply.inputs[2])
    tree.links.new(multiply.outputs[0], color)


def octane_emitter(output):
    light = source(output.inputs["Surface"])
    material = source(light.inputs.get("Emitter material")) if light else None
    material = material or light
    emission = source(material.inputs.get("Emission")) if material else None
    return light, emission


def octane_projection(light, bitmap):
    tree = light.node_tree
    output = output_node(tree)
    lamp, emission = octane_emitter(output)
    spot = light.type == "SPOT"
    if emission and lamp.bl_idname == "OctaneVolumetricSpotlight" and not spot:
        material = source(lamp.inputs["Emitter material"])
        tree.links.new(material.outputs[0], output.inputs["Surface"])
        lamp = material
    elif emission and spot and lamp.bl_idname != "OctaneVolumetricSpotlight":
        material = lamp
        lamp = tree.nodes.new("OctaneVolumetricSpotlight")
        lamp.location = (material.location.x + 240, material.location.y)
        tree.links.new(material.outputs[0], lamp.inputs["Emitter material"])
        tree.links.new(lamp.outputs[0], output.inputs["Surface"])
    if lamp and lamp.bl_idname == "OctaneVolumetricSpotlight":
        emitter = lamp.inputs.get("Emitter material")
        if emitter and not emitter.is_linked:
            material = tree.nodes.new("OctaneDiffuseMaterial")
            material.location = (lamp.location.x - 240, lamp.location.y)
            emission = tree.nodes.new("OctaneTextureEmission")
            emission.location = (material.location.x - 240, material.location.y)
            tree.links.new(emission.outputs[0], material.inputs["Emission"])
            tree.links.new(material.outputs[0], emitter)
    if not emission or emission.bl_idname not in {"OctaneTextureEmission", "OctaneBlackBodyEmission"}:
        raise ValueError(f"{light.name}: use an Octane light with Texture or Black Body Emission")
    target = emission.inputs["Distribution" if spot else "Texture"]
    previous = target.links[0].from_socket if target.is_linked else None
    frame = tree.nodes.new("NodeFrame")
    frame[TAG] = light.type
    frame.label = "GreyBrowser Gobo" if spot else "GreyBrowser Light Map"
    frame.location = (emission.location_absolute.x - 720, emission.location_absolute.y)

    def add(kind, label, x, y=0):
        node = tree.nodes.new(kind)
        node.parent = frame
        node.label = label
        node.location = (x, y)
        return node

    projection = add("OctanePerspective" if spot else "OctaneMeshUVProjection", "Light Projection", 0)
    transform = add("Octane3DTransformation", "Image Transform", 0, -240)
    transform[TAG] = "transform"
    image = add("OctaneRGBImage", "Projected Image", 220)
    image[TAG] = "image"
    octane_shader.set_image(image, bitmap)
    for axis in "UV":
        socket = image.inputs.get(f"Border mode ({axis})")
        if socket:
            socket.default_value = "Black color" if spot else "Clamp value"
    tree.links.new(projection.outputs[0], image.inputs["Projection"])
    tree.links.new(transform.outputs[0], image.inputs["UV transform"])
    base = target.default_value
    scalar = isinstance(base, (int, float))
    has_tint = base != 1 if scalar else tuple(base) != (1, 1, 1)
    if previous or has_tint:
        multiply = add("OctaneMultiplyTexture", "Multiply Existing Emission", 450)
        tree.links.new(image.outputs[0], multiply.inputs["Texture 1"])
        if previous:
            tree.links.new(previous, multiply.inputs["Texture 2"])
        elif scalar:
            multiply.inputs["Texture 2"].default_value = base
        else:
            tint = add("OctaneRGBColor", "Existing Emission Color", 220, -300)
            tint.a_value = base
            tree.links.new(tint.outputs[0], multiply.inputs["Texture 2"])
        tree.links.new(multiply.outputs[0], target)
    else:
        tree.links.new(image.outputs[0], target)
    if spot:
        cone = previous.node if previous and previous.node.bl_idname == "OctaneSpotlight" else None
        if cone:
            cone[TAG] = "cone"


def projection_kind(image):
    frame = image.parent
    if frame:
        if frame.get(TAG) in {"AREA", "SPOT"}:
            return frame[TAG]
        # Older projections named the frame but did not record the light type.
        return {"GreyBrowser Light Map": "AREA", "GreyBrowser Gobo": "SPOT"}.get(frame.label)
    return None


def remove_projection(tree, image):
    frame = image.parent
    octane = image.bl_idname == "OctaneRGBImage"
    nodes = [node for node in tree.nodes if node.parent == frame]
    if octane:
        mix = next((node for node in nodes if node.label == "Multiply Existing Emission"), None)
        end = mix or image
        base = mix.inputs.get("Texture 2") if mix else None
    else:
        end = next((node for node in nodes if node.label == "Multiply Light Color"), None)
        base = end.inputs[1] if end else None
    edges = list(end.outputs[0].links) if end else []
    outgoing = [edge for node in nodes for socket in node.outputs for edge in socket.links
                if edge.to_node.parent != frame]
    if len(edges) != 1 or outgoing != edges:
        raise ValueError("Restore the original GreyBrowser projection wiring before changing the light type")
    destination = edges[0].to_socket
    upstream = base.links[0].from_socket if base and base.is_linked else None
    tree.links.remove(edges[0])
    if upstream and upstream.node.parent != frame:
        tree.links.new(upstream, destination)
    elif not octane:
        destination.default_value = base.default_value
    if cone := tagged(tree, "cone"):
        del cone[TAG]
    for node in nodes:
        tree.nodes.remove(node)
    tree.nodes.remove(frame)


def owner_groups(objects):
    groups = {}
    for obj in objects:
        groups.setdefault(obj.data, []).append(obj)
    return groups


def apply(context, bitmap, kind, renderer):
    groups = owner_groups(selected(context, kind))
    if not groups:
        raise ValueError(f"Select an editable {'Spotlight' if kind == 'SPOT' else 'Area light'} in Object Mode")
    octane = renderer == "OCTANE"
    staged, copies, modified, assigned = [], [], [], []
    try:
        for owner, objects in groups.items():
            image = tagged(owner.node_tree, "image")
            if image and (image.bl_idname == "OctaneRGBImage") != octane:
                raise ValueError(f"{owner.name}: switch to the renderer used by its existing light projection")
            previous_kind = projection_kind(image) if image else None
            rebuild = image is not None and previous_kind != kind
            if rebuild and previous_kind is None:
                raise ValueError(f"{owner.name}: the original GreyBrowser light projection could not be identified")
            copy = owner
            if not image or rebuild or owner.users > len(objects) or not owner.is_editable:
                copy = owner.copy()
                copies.append(copy)
                copy.use_nodes = True
                image = tagged(copy.node_tree, "image")
            sockets = ("Scale", "Rotation", "Translation" if octane else "Location")
            transform = tagged(copy.node_tree, "transform") if rebuild else None
            values = [tuple(transform.inputs[key].default_value) for key in sockets] if transform else ()
            if rebuild:
                remove_projection(copy.node_tree, image)
                image = None
            if image is None:
                (octane_projection if octane else cycles_projection)(copy, bitmap)
                image = tagged(copy.node_tree, "image")
                if values:
                    transform = tagged(copy.node_tree, "transform")
                    for key, value in zip(sockets, values):
                        transform.inputs[key].default_value = value
            staged.append((owner, copy, objects, image))
        for original, owner, objects, image in staged:
            gamma = image.inputs["Legacy gamma"] if octane else None
            modified.append((image, image.image, gamma, gamma.default_value if gamma else None))
            if octane:
                octane_shader.set_image(image, bitmap)
            else:
                image.image = bitmap
            if owner != original:
                for obj in objects:
                    obj.data = owner
                    assigned.append((obj, original))
    except Exception:
        for obj, original in reversed(assigned):
            obj.data = original
        for image, previous, gamma, value in reversed(modified):
            image.image = previous
            if gamma:
                gamma.default_value = value
        for copy in copies:
            bpy.data.lights.remove(copy)
        raise


def controls(owner):
    tree = owner.node_tree
    image = tagged(tree, "image")
    transform = tagged(tree, "transform")
    if not owner.use_nodes or image is None or transform is None or projection_kind(image) != owner.type:
        return {}
    octane = image.bl_idname == "OctaneRGBImage"
    fields = {}
    if octane:
        output = next((node for node in tree.nodes if node.bl_idname == "ShaderNodeOutputLight"
                       and node.is_active_output), None)
        lamp, emission = octane_emitter(output) if output else (None, None)
        if emission and (power := emission.inputs.get("Power")):
            fields["LightPower"] = Control(power, minimum=0)
        cone = tagged(tree, "cone")
        if owner.type == "SPOT":
            volumetric = lamp and lamp.bl_idname == "OctaneVolumetricSpotlight"
            if volumetric and getattr(lamp, "source_type", "Automatic") == "Automatic":
                fields["LightCone"] = spot_angle(owner)
            elif cone:
                fields["LightCone"] = Control(cone.inputs["Cone angle"], minimum=0, maximum=180)
            elif volumetric:
                fields["LightConeWidth"] = Control(lamp.inputs["Cone width"], minimum=0)
            softness = cone.inputs["Hardness"] if cone else lamp.inputs["Cone hardness"] if volumetric else None
            if softness:
                fields["LightSoftness"] = Control(softness, factor=-1, offset=1, minimum=0, maximum=1)
    else:
        fields["LightPower"] = Control(owner, "energy", minimum=0)
        if owner.type == "SPOT":
            fields["LightCone"] = spot_angle(owner)
            fields["LightSoftness"] = Control(owner, "spot_blend", minimum=0, maximum=1)
    if owner.type == "AREA":
        if owner.shape in {"RECTANGLE", "ELLIPSE"}:
            fields["LightWidth"] = Control(owner, "size", minimum=.0001)
            fields["LightHeight"] = Control(owner, "size_y", minimum=.0001)
        else:
            fields["LightSize"] = Control(owner, "size", minimum=.0001)
    for index, axis in enumerate("UV"):
        fields[f"LightScale{axis}"] = Control(transform.inputs["Scale"], axis=index, minimum=.0001)
        fields[f"LightOffset{axis}"] = Control(transform.inputs["Translation" if octane else "Location"], axis=index)
    fields["LightAngle"] = Control(transform.inputs["Rotation"], axis=2, factor=1 if octane else radians(1))
    return {field: control for field, control in fields.items() if not control.driven}


def spot_angle(owner):
    angle = owner.bl_rna.properties["spot_size"]
    return Control(owner, "spot_size", factor=radians(1), minimum=degrees(angle.hard_min),
                   maximum=degrees(angle.hard_max))


def selection(context):
    active = context.object
    objects = selected(context)
    if active not in objects or not controls(active.data):
        return {}, {}
    groups = owner_groups(objects)
    by_owner = {owner: controls(owner) for owner in groups}
    groups = {owner: tuple(objects) for owner, objects in groups.items() if by_owner[owner]}
    fields = {field: control for field, control in by_owner[active.data].items()
              if all(field in by_owner[owner] for owner in groups)}
    return groups, fields


@dataclass
class Preview:
    edits: list
    copies: list

    @classmethod
    def start(cls, groups, field):
        preview = cls([], [])
        try:
            for owner, objects in groups.items():
                if owner.users > len(objects) or not owner.is_editable:
                    copy = owner.copy()
                    preview.copies.append((owner, copy, objects))
                    for obj in objects:
                        obj.data = copy
                    owner = copy
                preview.edits.append(PropertyPreview(controls(owner)[field]))
        except Exception:
            preview.restore()
            raise
        return preview

    def update(self, value):
        for edit in self.edits:
            control = edit.control
            edit.update(min(control.maximum, max(control.minimum, value)))

    def restore(self):
        for edit in self.edits:
            edit.restore()
        for owner, copy, objects in self.copies:
            for obj in objects:
                if obj.data == copy:
                    obj.data = owner
            if not copy.users:
                bpy.data.lights.remove(copy)
