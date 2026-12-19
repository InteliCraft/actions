"""Packs <id>-<version>.zip from plugin.toml and the built component.

Reads PACKAGE, PLUGIN_DIR, INCLUDE, WORKSPACE and TAG from the environment
and writes `asset=<name>` to GITHUB_OUTPUT.
"""

import json
import os
import re
import subprocess
import tomllib
import zipfile
from pathlib import Path

plugin_dir = Path(os.environ["PLUGIN_DIR"])
manifest = tomllib.loads((plugin_dir / "plugin.toml").read_text())
version = manifest["version"]
tag_version = re.search(r"(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)$", os.environ["TAG"])
if not tag_version or tag_version[1] != version:
    raise SystemExit(f"the tag {os.environ['TAG']} does not name version {version}")

meta = json.loads(
    subprocess.check_output(
        ["cargo", "metadata", "--format-version", "1", "--no-deps"],
        cwd=os.environ["WORKSPACE"],
    )
)
target = Path(meta["target_directory"]) / "wasm32-wasip2" / "release"
wasm = target / (os.environ["PACKAGE"].replace("-", "_") + ".wasm")
name = f"{manifest['id']}-{version}.zip"

with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as archive:
    archive.write(plugin_dir / "plugin.toml", "plugin.toml")
    archive.write(wasm, manifest["component"])
    for extra in ("README.md", "icon.svg"):
        if (plugin_dir / extra).exists():
            archive.write(plugin_dir / extra, extra)
    for item in os.environ.get("INCLUDE", "").split():
        path = plugin_dir / item
        if not path.exists():
            raise SystemExit(f"include: {item} does not exist")
        files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        for file in files:
            archive.write(file, file.relative_to(plugin_dir).as_posix())

with open(os.environ["GITHUB_OUTPUT"], "a") as out:
    out.write(f"asset={name}\n")
print(f"packed {name}")
