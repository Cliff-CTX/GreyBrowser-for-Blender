"""Local source images for the GPU inspector and its undoable single-map action."""

from dataclasses import dataclass
from pathlib import Path

import bpy
from bpy.props import StringProperty

from . import asset_actions, asset_records, image_info, local_sources, octane_shader, shader


@dataclass(frozen=True)
class SourceImage:
    path: Path
    role: str
    space: str = ""
    packed: bool = False

    def treatment(self):
        return {"srgb": "COLOR", "linear": "COLOR", "data": "DATA"}.get(
            self.space.lower(), "COLOR" if self.role in shader.COLOR_MAPS else "DATA")

    def node_mode(self, renderer):
        if renderer != "OCTANE":
            return "TEXTURE"
        rgb = (self.treatment() == "COLOR" or self.packed or self.role in octane_shader.VECTOR_MAPS
               or self.role in {"Normal DX", "Normal GL", "Packed"})
        return "OCTANE_RGB" if rgb else "OCTANE_GRAY"


def resolve(catalog, asset, resolution):
    """List physical files once, before the importer drops AO or splits packed inputs."""
    files = asset_records.resolve_files(catalog, asset, resolution, source_maps=True)
    by_path = {}
    for role, path in files.maps.items():
        by_path.setdefault(path, []).append(role)
    if asset["section"] == "materials" and catalog.source in {"PBR", "POLYHAVEN"}:
        for role, name in asset.get("files", {}).items():
            path = local_sources.local_path(catalog.root, name)
            by_path.setdefault(path, []).append(role)
    for path in files.images:
        if path not in by_path:
            role = asset.get("role") or local_sources.map_name(path)[1]
            by_path[path] = [role or path.stem]
    rows = []
    for path, roles in by_path.items():
        role = " / ".join(roles)
        space = ""
        rows.append(SourceImage(path, role, str(space), len(roles) > 1 or roles[0] in files.channels))
    rows.sort(key=lambda row: (row.role != "Base Color", row.role, row.path.name))
    return files.folder, files.note, rows


def inspect(catalog, asset, resolution):
    folder, note, rows = resolve(catalog, asset, resolution)
    return folder, note, [(row, image_info.inspect(row.path)) for row in rows]


class GREYBROWSER_OT_InsertMap(bpy.types.Operator):
    bl_idname = "greybrowser.insert_map"
    bl_label = "Insert Material Image"
    bl_options = {"UNDO", "INTERNAL"}
    asset_id: StringProperty(options={"SKIP_SAVE"})
    resolution: StringProperty(options={"SKIP_SAVE"})
    filepath: StringProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        from . import asset_catalog, by_id, material_renderer, preferences

        asset = asset_records.exact_variant(by_id.get(self.asset_id), self.resolution)
        try:
            if not asset or asset["section"] != "materials" or asset.get("remote"):
                raise ValueError("Reopen the downloaded material")
            _, _, rows = resolve(asset_catalog(asset), asset, int(preferences(context).quixel_resolution))
            row = next((item for item in rows if item.path == Path(self.filepath)), None)
            if not row or not row.path.is_file():
                raise ValueError("Map unavailable. Reopen the material or check its folder")
            space = {"srgb": "sRGB", "linear": "Linear Rec.709"}.get(row.space.lower())
            asset_actions.insert_texture(context, dict(name=row.role, role=row.role), [row.path],
                                         row.node_mode(material_renderer(context)), row.treatment(),
                                         declared_space=space)
        except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}
