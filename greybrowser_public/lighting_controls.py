"""Shared light-card and environment controls for both viewport surfaces."""

from dataclasses import dataclass

from . import light_cards, world_mapping
from .control_binding import Control, PropertyPreview


FIELDS = {**world_mapping.FIELDS, **light_cards.FIELDS}
VIEWPORT_FIELDS = {
    "WorldRotation": ("HDRI Rotation", 360),
    "WorldStrength": ("HDRI Strength", 4),
    "CardPower": ("Power", None),
    "CardWidth": ("Width", None),
    "CardHeight": ("Height", None),
    "CardTemperature": ("Temperature", None),
}


def active_card(context):
    return light_cards.controls_for(context.object) if context.mode == "OBJECT" else None


def viewport_fields(context):
    card = active_card(context)
    if card and context.object.select_get(view_layer=context.view_layer):
        return card.fields
    environment = world_mapping.environment(context.scene)
    return environment.fields if environment else {}


def format_value(field, value):
    unit = {"WorldRotation": "°", "CardTemperature": " K"}.get(field, "")
    return f"{value:.4g}{unit}"


def viewport_label(field, fields):
    if field == "CardWidth" and "CardHeight" not in fields:
        return "Size"
    return VIEWPORT_FIELDS[field][0]


@dataclass(frozen=True)
class LightingEdit:
    field: str
    target: tuple
    control: Control

    def preview(self, context):
        current = resolve_edit(context, self.field)
        if self.target != current.target:
            raise ValueError("The lighting target changed")
        if self.field in world_mapping.FIELDS:
            return world_mapping.Preview(context.scene, self.field)
        return PropertyPreview(current.control)

    def drag_value(self, distance, initial):
        if self.field == "WorldRotation":
            return initial+90*distance
        if self.field == "WorldStrength":
            sensitivity = max(1, initial)
        else:
            sensitivity = {"CardTemperature": 2000, "CardPower": max(10, initial)}.get(
                self.field, max(.25, initial))
        value = initial+distance*sensitivity
        return max(self.control.minimum, min(self.control.maximum, value))


def resolve_edit(context, field):
    if field in world_mapping.FIELDS:
        scene = context.scene
        controls = world_mapping.environment(scene)
        target = (scene, scene.world)
    else:
        obj = context.object
        controls = active_card(context)
        target = (obj, light_cards.card_owner(obj))
    control = controls.fields.get(field) if controls else None
    if control is None:
        raise ValueError(f"{FIELDS[field]} is no longer available")
    return LightingEdit(field, target, control)
