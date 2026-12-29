"""Build a native Cycles node clipboard without modifying the open Blender file."""

import json
from pathlib import Path
import sys

import bpy


def main(request):
    module_dir = Path(__file__).resolve().parent
    sys.path.insert(0, str(module_dir.parent))
    from importlib import import_module

    package = import_module(module_dir.name)
    material_import = import_module(".material_import", package.__name__)
    data = json.loads(request.read_text(encoding="utf-8"))
    material = data["material"]
    files = material["files"]
    files["folder"] = Path(files["folder"])
    files["images"] = [Path(path) for path in files["images"]]
    files["maps"] = {role: Path(path) for role, path in files["maps"].items()}
    material["files"] = package.asset_records.AssetFiles(**files)
    material["settings"] = material_import.MappingSettings(**material["settings"])
    prepared = material_import.PreparedMaterial(**material)

    scene = bpy.context.scene
    scene.unit_settings.scale_length = data["unit_scale"]
    if reference := data["reference"]:
        from mathutils import Matrix

        obj = bpy.data.objects.new(reference["name"], None)
        obj["greybrowser_projection"] = True
        scene.collection.objects.link(obj)
        obj.matrix_world = Matrix(reference["matrix"])
    package.asset_actions.copy_shader_nodes_in_session(bpy.context, prepared)


if __name__ == "__main__":
    main(Path(sys.argv[-1]))
