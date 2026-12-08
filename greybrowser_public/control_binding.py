"""Editable numeric properties shared by the viewport controls."""

from dataclasses import dataclass
from typing import Callable


@dataclass
class Control:
    data: object
    attribute: str = "default_value"
    axis: int | None = None
    factor: float = 1.0
    offset: float = 0.0
    minimum: float = -1e6
    maximum: float = 1e6

    def get(self):
        value = getattr(self.data, self.attribute)
        if self.axis is not None:
            value = value[self.axis]
        return (value-self.offset)/self.factor

    @property
    def driven(self):
        return bool(getattr(self.data, "is_linked", False))

    def encode(self, value):
        return value*self.factor+self.offset

    def set(self, value):
        value = self.encode(value)
        if self.axis is not None:
            channel = list(getattr(self.data, self.attribute))
            channel[self.axis] = value
            value = channel
        setattr(self.data, self.attribute, value)


class PropertyPreview:
    def __init__(self, control):
        self.control = control
        self.initial = control.get()

    def update(self, value):
        self.control.set(value)

    def restore(self):
        self.control.set(self.initial)


@dataclass(frozen=True)
class ChoiceControl:
    data: object
    attribute: str

    @property
    def driven(self):
        return bool(getattr(self.data, "is_linked", False))

    def get(self):
        return getattr(self.data, self.attribute)


@dataclass(frozen=True)
class VectorControl:
    data: object
    attribute: str = "default_value"
    decode_component: Callable[[float], float] | None = None
    encode_component: Callable[[float], float] | None = None
    direction: int = 1

    @property
    def driven(self):
        return self.data.is_linked

    def get(self):
        values = getattr(self.data, self.attribute)
        if self.decode_component:
            return tuple(map(self.decode_component, values))
        return tuple(values)

    def encode(self, values):
        if self.encode_component:
            return tuple(map(self.encode_component, values))
        return values
