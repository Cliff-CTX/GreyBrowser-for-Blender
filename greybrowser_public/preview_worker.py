"""Prepare thumbnail batches in a background Blender process."""

import json
from pathlib import Path
import sys


def main(path, response):
    module_dir = Path(__file__).resolve().parent
    sys.path.insert(0, str(module_dir.parent))
    from importlib import import_module

    thumbnail = import_module(f"{module_dir.name}.thumbnail")
    request = json.loads(path.read_text(encoding="utf-8"))
    results = []
    for operation, args in request:
        if response.with_suffix(".cancel").exists():
            break
        try:
            if operation != "generate":
                raise ValueError(f"Unknown preview operation: {operation}")
            root, cache, asset, style, overwrite, *size = args
            path = thumbnail.generate(Path(root), Path(cache), asset, style, overwrite, *size)
            results.append((str(path) if path else "", ""))
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            results.append(("", str(error)))
    response.write_text(json.dumps(results), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[-2]), Path(sys.argv[-1]))
