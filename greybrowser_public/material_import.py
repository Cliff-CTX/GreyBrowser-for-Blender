"""Prepare material imports before editing Blender data."""

from dataclasses import dataclass, replace

import bpy

from . import octane_shader, shader
from .asset_records import AssetFiles


NODE_ONLY_MODES = {"PASTE", "COPY_NODES"}


@dataclass(frozen=True)
class MappingSettings:
    mapping: str = "UV"
    scale: float = 1.0
    blend: float = 0.0
    rotation: tuple = (0, 0, 0)
    offset: tuple = (0, 0, 0)


@dataclass(frozen=True)
class PreparedMaterial:
    asset: dict
    files: AssetFiles
    settings: MappingSettings
    renderer: str
    octane_model: str
    mode: str
    signatures: tuple = ()
    required_tags: tuple = ()

    def build(self, tree, scene):
        build(tree, scene, self.asset, self.files, self.settings, self.renderer,
              self.octane_model, paste=self.mode in NODE_ONLY_MODES)

    def find_reusable(self, scene):
        for signature in self.signatures:
            material = shader.reusable_material(
                scene, self.asset, self.files.maps, self.settings, signature, self.renderer,
                required_tags=self.required_tags, octane_model=self.octane_model,
            )
            if material:
                return material
        return None

    def stamp(self, material):
        if "cycles_displacement" in self.asset:
            material.displacement_method = self.asset["cycles_displacement"]
        material["greybrowser_renderer"] = self.renderer
        if self.renderer == "OCTANE":
            material["greybrowser_octane_model"] = self.octane_model
            for tag in self.required_tags:
                material[tag] = True
        material["greybrowser_signature"] = self.signatures[0]


def prepare(context, root, asset, files, mode, projection, renderer, octane_model,
            *, use_browser_mapping, cycles_displacement):
    if renderer == "OCTANE":
        if not bpy.types.Node.bl_rna_get_subclass_py("OctaneUniversalMaterial"):
            raise ValueError("Enable OctaneRender for Blender to build Octane materials")
        octane_model = octane_shader.resolve_model(asset, octane_model)
        extra_maps = shader.material_maps(files.images, octane_shader.EXTRA_MAP_ROLES)
        if extra_maps:
            files = replace(files, maps={**files.maps, **extra_maps})
    elif projection in octane_shader.PROJECTION_NODES:
        raise ValueError("This projection requires Octane")

    if use_browser_mapping:
        browser = context.window_manager.greybrowser
        settings = MappingSettings(projection or browser.mapping, browser.scale, browser.blend,
                                   tuple(browser.rotation), tuple(browser.offset))
    else:
        settings = MappingSettings(mapping=projection or "UV")

    if mode in NODE_ONLY_MODES:
        return PreparedMaterial(asset, files, settings, renderer, octane_model, mode)

    if renderer == "CYCLES" and cycles_displacement != "BUMP" and "Height" in files.maps:
        asset = dict(asset, cycles_displacement=cycles_displacement)
    canonical = shader.material_signature(root, asset, settings, files.maps, files.channels, files.spaces)
    previous_ids = dict.fromkeys((asset.get("import_id"), *asset.get("legacy_ids", ())))
    signatures = (canonical,) + tuple(
        shader.material_signature(root, dict(asset, id=asset_id), settings, files.maps, files.channels, files.spaces)
        for asset_id in previous_ids if asset_id and asset_id != asset["id"]
    )
    required_tags = ()
    if renderer == "OCTANE":
        required_tags = tuple(octane_shader.required_material_tags(asset, files.maps, octane_model))
    return PreparedMaterial(asset, files, settings, renderer, octane_model, mode, signatures, required_tags)


def build(tree, scene, asset, files, settings, renderer, octane_model, *, paste=False):
    if renderer == "OCTANE":
        return octane_shader.build(tree, asset, files, settings, paste, octane_model)
    shader.build_shader(tree, scene, asset, files.images, settings, paste=paste,
                        maps=files.maps, channels=files.channels, spaces=files.spaces)
