"""Packs <id>-<version>.zip: the manifest, the built component, declared
files and the tree-sitter grammars the manifest names.

Used by the publish action: it reads PLUGIN_DIR, PACKAGE, INCLUDE,
WORKSPACE, TAG and OUT_DIR from the environment and writes `asset=<path>`
to GITHUB_OUTPUT. `python3 pack.py inspect` instead writes what the
action's other steps need to know (`grammars`, `wasi-sdk`).

This is the Python twin of Intelicraft's `plugin-pack` crate (`cargo xtask
plugin-pack`): the toolchain pins, the licence rules and the package layout
must stay equal. Both are tested against `tests/licence-cases.json`.

Only the standard library is used (Python 3.11+ for tomllib).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

WASM_TARGET = "wasm32-wasip2"

# The pinned wasi-sdk whose clang compiles grammars, the toolchain
# `tree-sitter build --wasm` uses. sha256 of
# wasi-sdk-<version>-<platform>.tar.gz from
# https://github.com/WebAssembly/wasi-sdk/releases/tag/wasi-sdk-35
WASI_SDK_TAG = "wasi-sdk-35"
WASI_SDK_VERSION = "35.0"
WASI_SDK_ARCHIVES = {
    "x86_64-linux": "92848e3c1e3ba924d88489232ab916af7e7ff143ae9dd5f0e437ee0ba4e88d72",
    "arm64-linux": "9f80f1cf1a9fcbcd205a9ac1f0a73b3e979b1f21a91838969429a4fd6401c76d",
    "x86_64-macos": "6499bc021cfe4d9130505ea54e3fa2334c994db8839051fb400eefbbe55f3b52",
    "arm64-macos": "257b6c4cf1fa06006418c59e7c53a5ccf7d7020a8f18698ddef5550c17db3109",
    "x86_64-windows": "1b7b1a913800d15a033e70ec0d2ea5809023e683e08d0d57fd88c752545935ab",
    "arm64-windows": "954213d3a1dd008ae82d0b028a1721f51dc1dd4c41b1ec12595b8c7ebff4e7c5",
}
TOOLCHAIN = f"wasi-sdk-{WASI_SDK_VERSION}"

# The SPDX identifiers a grammar may have.
ALLOWED_LICENCES = (
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "ISC",
    "Zlib",
    "Unlicense",
)


class PackError(Exception):
    """The plugin cannot be packed; the message is for its author."""


# ---------------------------------------------------------------- manifest


def relative_path(path: str) -> str:
    """`path` as a package-relative path with `/` separators."""
    pure = PurePosixPath(path)
    parts = [part for part in pure.parts if part != "."]
    if not parts or pure.is_absolute() or ".." in parts or "\\" in path or ":" in parts[0]:
        raise PackError(f"`{path}` must be a relative path inside the package")
    return "/".join(parts)


def read_manifest(plugin_dir: Path) -> dict:
    """What packing needs of plugin.toml. The host validates the rest."""
    path = plugin_dir / "plugin.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise PackError(f"{path}: {error}") from error
    plugin_id, version = raw.get("id"), raw.get("version")
    if not isinstance(plugin_id, str) or not re.fullmatch(r"[a-z0-9_-][a-z0-9._-]*", plugin_id):
        raise PackError(f"invalid plugin id `{plugin_id}`")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9A-Za-z.+-]+", version):
        raise PackError(f"invalid version `{version}`")
    component = raw.get("component")
    if component is not None:
        relative_path(component)
    declared = [
        language["queries"] for language in raw.get("languages", []) if "queries" in language
    ]
    for table in ("themes", "color-schemes", "keymaps"):
        declared += [item["path"] for item in raw.get(table, [])]
    for item in declared:
        relative_path(item)
    grammars = [
        {
            "name": name,
            "repository": table.get("repository", ""),
            "rev": table.get("rev", ""),
            "path": table.get("path"),
        }
        for name, table in sorted(raw.get("grammars", {}).items())
    ]
    return {
        "id": plugin_id,
        "version": version,
        "component": component,
        "declared": declared,
        "grammars": grammars,
    }


# ----------------------------------------------------------------- licence


def identify_licence(text: str) -> str | None:
    """The licence a licence file's text is, by its characteristic wording:
    an allowed identifier, or a name for a licence that is not allowed."""
    text = " ".join(text.split()).lower()

    def has(phrase: str) -> bool:
        return phrase in text

    if has("gnu affero general public license"):
        return "AGPL"
    if has("gnu lesser general public license"):
        return "LGPL"
    if has("gnu general public license"):
        return "GPL"
    if has("mozilla public license"):
        return "MPL"
    if has("eclipse public license"):
        return "EPL"
    if has("creative commons"):
        return "CC"
    if has("apache license") and has("version 2.0"):
        return "Apache-2.0"
    if has("permission is hereby granted, free of charge, to any person obtaining a copy"):
        return "MIT"
    if has("permission to use, copy, modify, and") and has(
        "distribute this software for any purpose with or without fee is hereby granted"
    ):
        return "ISC"
    if has("this is free and unencumbered software released into the public domain"):
        return "Unlicense"
    if has("redistribution and use in source and binary forms"):
        if has("all advertising materials"):
            return "BSD-4-Clause"
        return "BSD-3-Clause" if has("neither the name") else "BSD-2-Clause"
    if has("without any express or implied warranty") and has(
        "altered source versions must be plainly marked"
    ):
        return "Zlib"
    return None


def _is_allowed_id(identifier: str) -> bool:
    return identifier.lower() in {allowed.lower() for allowed in ALLOWED_LICENCES}


def is_allowed_expression(expression: str) -> bool:
    """Whether an SPDX expression can be satisfied with allowed licences
    only: one side of an OR, both sides of an AND. `A/B` reads as `A OR B`;
    a licence WITH an exception is not allowed."""
    tokens = (
        expression.replace("(", " ( ").replace(")", " ) ").replace("/", " OR ").split()
    )
    position = 0
    reserved = {"(", ")", "OR", "AND", "WITH"}

    def bad() -> PackError:
        return PackError(f"`{expression}` is not an SPDX licence expression")

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def is_word(token: str | None) -> bool:
        return token is not None and token.upper() not in reserved

    def parse_one() -> bool:
        nonlocal position
        token = peek()
        if token == "(":
            position += 1
            allowed = parse_or()
            if peek() != ")":
                raise bad()
            position += 1
            return allowed
        if not is_word(token):
            raise bad()
        position += 1
        allowed = _is_allowed_id(token)
        if (peek() or "").upper() == "WITH":
            if not is_word(tokens[position + 1] if position + 1 < len(tokens) else None):
                raise bad()
            position += 2
            allowed = False
        return allowed

    def parse_and() -> bool:
        nonlocal position
        allowed = parse_one()
        while (peek() or "").upper() == "AND":
            position += 1
            allowed = parse_one() and allowed
        return allowed

    def parse_or() -> bool:
        nonlocal position
        allowed = parse_and()
        while (peek() or "").upper() == "OR":
            position += 1
            allowed = parse_and() or allowed
        return allowed

    allowed = parse_or()
    if position != len(tokens):
        raise bad()
    return allowed


def _declared_licence(directory: Path) -> str | None:
    def from_json(name: str, *keys: str) -> str | None:
        try:
            value = json.loads((directory / name).read_text(encoding="utf-8"))
            for key in keys:
                value = value[key]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return value.strip() if isinstance(value, str) else None

    def from_cargo() -> str | None:
        try:
            value = tomllib.loads((directory / "Cargo.toml").read_text(encoding="utf-8"))
            value = value["package"]["license"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return value.strip() if isinstance(value, str) else None

    return (
        from_json("tree-sitter.json", "metadata", "license")
        or from_json("package.json", "license")
        or from_cargo()
        or None
    )


def _licence_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    prefixes = ("LICENSE", "LICENCE", "COPYING", "UNLICENSE")
    return sorted(
        path
        for path in directory.iterdir()
        if path.is_file() and path.name.upper().startswith(prefixes)
    )


def check_licence(checkout: Path, path: str | None) -> tuple[str, list[Path]]:
    """The licence of the grammar in `checkout` (an SPDX expression) and
    its licence files; raises unless the licence is allowed.

    The licence is what the source declares (tree-sitter.json, package.json
    or Cargo.toml, the grammar's directory before the repository root),
    else what its licence files are recognised as. A licence file
    recognised as something the declaration does not name fails too."""
    directories = ([checkout / path] if path else []) + [checkout]
    allowed_list = ", ".join(ALLOWED_LICENCES)
    declared = next(filter(None, map(_declared_licence, directories)), None)
    files = next(filter(None, map(_licence_files, directories)), [])
    detected = sorted(
        {
            found
            for file in files
            if (found := identify_licence(file.read_text(encoding="utf-8", errors="replace")))
        }
    )
    if declared:
        if not is_allowed_expression(declared):
            raise PackError(
                f"the grammar's licence `{declared}` is not allowed (allowed: {allowed_list})"
            )
        for found in detected:
            if not _is_allowed_id(found) and found.lower() not in declared.lower():
                raise PackError(
                    f"the grammar declares `{declared}` but ships a {found} licence file "
                    f"(allowed: {allowed_list})"
                )
        return declared, files
    if not detected:
        raise PackError(
            "the grammar has no recognisable licence: no `license` in tree-sitter.json, "
            "package.json or Cargo.toml and no known LICENSE file "
            f"(allowed: {allowed_list})"
        )
    for found in detected:
        if not _is_allowed_id(found):
            raise PackError(
                f"the grammar's licence {found} is not allowed (allowed: {allowed_list})"
            )
    return " AND ".join(detected), files


# --------------------------------------------------------------- toolchain


def cache_dir() -> Path:
    configured = os.environ.get("INTELICRAFT_CACHE")
    return Path(configured) if configured else Path.home() / ".cache" / "intelicraft"


def host_platform() -> str:
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine
    )
    system = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}.get(platform.system())
    if not arch or not system:
        raise PackError(f"no pinned wasi-sdk for {platform.system()} on {machine}")
    return f"{arch}-{system}"


def wasi_sdk_clang(cache: Path) -> Path:
    """The pinned clang, downloading and unpacking wasi-sdk on first use.
    INTELICRAFT_WASI_SDK names an unpacked wasi-sdk to use instead."""
    exe = "clang.exe" if platform.system() == "Windows" else "clang"
    override = os.environ.get("INTELICRAFT_WASI_SDK")
    if override:
        clang = Path(override) / "bin" / exe
        if not clang.is_file():
            raise PackError(f"INTELICRAFT_WASI_SDK: {clang} does not exist")
        return clang
    host = host_platform()
    top = f"wasi-sdk-{WASI_SDK_VERSION}-{host}"
    directory = cache / "wasi-sdk"
    clang = directory / top / "bin" / exe
    if clang.is_file():
        return clang
    directory.mkdir(parents=True, exist_ok=True)
    file = f"{top}.tar.gz"
    url = f"https://github.com/WebAssembly/wasi-sdk/releases/download/{WASI_SDK_TAG}/{file}"
    archive = directory / f"{file}.{os.getpid()}.part"
    print(f"downloading {url}", flush=True)
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=120) as response, open(archive, "wb") as out:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != WASI_SDK_ARCHIVES[host]:
            raise PackError(
                f"checksum mismatch for {file}: expected {WASI_SDK_ARCHIVES[host]}, "
                f"got {digest.hexdigest()}"
            )
        unpack = directory / f"unpack-{os.getpid()}"
        shutil.rmtree(unpack, ignore_errors=True)
        with tarfile.open(archive) as tar:
            tar.extractall(unpack, filter="tar")
        if not (directory / top).exists():
            (unpack / top).rename(directory / top)
        shutil.rmtree(unpack, ignore_errors=True)
    except OSError as error:
        raise PackError(f"downloading {url} failed: {error}") from error
    finally:
        archive.unlink(missing_ok=True)
    if not clang.is_file():
        raise PackError(f"{clang} is missing after unpacking {file}")
    return clang


# ----------------------------------------------------------------- grammar


def validate_grammar(grammar: dict) -> None:
    name = grammar["name"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise PackError(f"grammar name `{name}` must be letters, digits, - or _")
    if not grammar["repository"].startswith("https://"):
        raise PackError(f"grammar `{name}`: the repository must be an https:// URL")
    if not re.fullmatch(r"[0-9a-fA-F]{40}", grammar["rev"]):
        raise PackError(f"grammar `{name}`: `rev` must be a full commit hash")
    if grammar.get("path"):
        relative_path(grammar["path"])


def fetch_grammar(checkout: Path, grammar: dict) -> None:
    """Fetches exactly the declared commit into `checkout`."""
    checkout.mkdir(parents=True, exist_ok=True)

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=checkout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise PackError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    git("init", "--quiet")
    git("remote", "add", "origin", grammar["repository"])
    git("fetch", "--quiet", "--depth=1", "origin", grammar["rev"])
    git("-c", "advice.detachedHead=false", "checkout", "--quiet", "FETCH_HEAD")
    head = git("rev-parse", "HEAD")
    if head.lower() != grammar["rev"].lower():
        raise PackError(f"fetched {head} instead of {grammar['rev']}")


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def build_grammar(checkout: Path, grammar: dict, out: Path, cache: Path) -> dict[str, Path]:
    """Builds the grammar whose repository is checked out at `checkout`
    into `out`: the licence check first, then the compile. Returns the
    package files: `grammars/<name>.wasm`, `.toml` and `.LICENSE`."""
    validate_grammar(grammar)
    name = grammar["name"]
    licence, licence_files = check_licence(checkout, grammar.get("path"))
    src = (checkout / grammar["path"] if grammar.get("path") else checkout) / "src"
    parser = src / "parser.c"
    symbol = "tree_sitter_" + name.replace("-", "_")
    try:
        parser_text = parser.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise PackError(f"the grammar has no {parser.relative_to(checkout)}") from error
    if f"{symbol}(" not in parser_text:
        raise PackError(
            f"{parser.relative_to(checkout)} does not define {symbol}: "
            "the table must be named after the grammar"
        )
    sources = ["parser.c"]
    if (src / "scanner.c").is_file():
        sources.append("scanner.c")
    elif (src / "scanner.cc").is_file() or (src / "scanner.cpp").is_file():
        raise PackError("the grammar has a C++ scanner, which cannot be built for WebAssembly")

    out.mkdir(parents=True, exist_ok=True)
    wasm = out / f"{name}.wasm"
    # The flags of `tree-sitter build --wasm`, run in src/ with relative
    # file names so the output does not depend on where the checkout is.
    command = [
        str(wasi_sdk_clang(cache)),
        "-o",
        str(wasm.resolve()),
        "-fPIC",
        "-shared",
        "-Os",
        f"-Wl,--export={symbol}",
        "-Wl,--allow-undefined",
        "-Wl,--no-entry",
        "-nostdlib",
        "-fno-exceptions",
        "-fvisibility=hidden",
        "-I",
        ".",
        *sources,
    ]
    result = subprocess.run(command, cwd=src, capture_output=True, text=True)
    if result.returncode != 0:
        raise PackError(f"compiling the grammar failed:\n{result.stderr}")

    info = {
        "license": licence,
        "path": grammar.get("path"),
        "repository": grammar["repository"],
        "rev": grammar["rev"],
        "toolchain": TOOLCHAIN,
    }
    info_path = out / f"{name}.toml"
    info_path.write_text(
        "".join(f"{key} = {_toml_string(value)}\n" for key, value in info.items() if value),
        encoding="utf-8",
    )
    files = {f"grammars/{name}.wasm": wasm, f"grammars/{name}.toml": info_path}
    if licence_files:
        text = b""
        for index, file in enumerate(licence_files):
            if len(licence_files) > 1:
                text += (b"\n" if index else b"") + f"==== {file.name} ====\n".encode()
            text += file.read_bytes()
        licence_path = out / f"{name}.LICENSE"
        licence_path.write_bytes(text)
        files[f"grammars/{name}.LICENSE"] = licence_path
    print(f"grammar {name}: {licence}", flush=True)
    return files


# ----------------------------------------------------------------- package


def _add_tree(files: dict[str, Path], relative: str, path: Path) -> None:
    if not path.is_dir():
        files[relative] = path
        return
    for child in path.iterdir():
        _add_tree(files, f"{relative}/{child.name}", child)


def collect(
    plugin_dir: Path,
    component: Path | None,
    include: list[str],
    work: Path,
    cache: Path,
) -> tuple[dict, dict[str, Path]]:
    """The manifest and the package's files: name in the zip -> file."""
    manifest = read_manifest(plugin_dir)
    files: dict[str, Path] = {"plugin.toml": plugin_dir / "plugin.toml"}
    if manifest["component"]:
        if component is None:
            raise PackError(
                f"the manifest names the component {manifest['component']}: "
                "give the action the Cargo `package` that builds it"
            )
        if not component.is_file():
            raise PackError(f"the component {component} was not built")
        files[relative_path(manifest["component"])] = component
    for extra in ("README.md", "icon.svg"):
        if (plugin_dir / extra).is_file():
            files[extra] = plugin_dir / extra
    for what, items in (("declared", manifest["declared"]), ("include", include)):
        for item in items:
            relative = relative_path(item)
            path = plugin_dir / relative
            if not path.exists():
                raise PackError(f"{what}: {item} does not exist in {plugin_dir}")
            _add_tree(files, relative, path)
    for grammar in manifest["grammars"]:
        validate_grammar(grammar)
        checkout = work / "src" / grammar["name"]
        try:
            fetch_grammar(checkout, grammar)
            files.update(build_grammar(checkout, grammar, work / "out", cache))
        except PackError as error:
            raise PackError(f"building the grammar `{grammar['name']}`: {error}") from error
    return manifest, files


def write_zip(manifest: dict, files: dict[str, Path], out_dir: Path) -> Path:
    """Writes <out_dir>/<id>-<version>.zip. Entry order (plugin.toml, then
    by name), times and modes are fixed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{manifest['id']}-{manifest['version']}.zip"
    names = ["plugin.toml"] + sorted(name for name in files if name != "plugin.toml")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, files[name].read_bytes())
    return path


def component_path(workspace: Path, package: str) -> Path:
    """Where cargo left the release component of `package`."""
    metadata = json.loads(
        subprocess.check_output(
            ["cargo", "metadata", "--format-version", "1", "--no-deps"], cwd=workspace
        )
    )
    target = Path(metadata["target_directory"]) / WASM_TARGET / "release"
    return target / (package.replace("-", "_") + ".wasm")


def check_tag(tag: str, version: str) -> None:
    named = re.search(r"(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)$", tag)
    if not named or named[1] != version:
        raise PackError(f"the tag {tag} does not name version {version}")


def pack(
    plugin_dir: Path,
    component: Path | None,
    include: list[str],
    out_dir: Path,
    cache: Path | None = None,
) -> Path:
    with tempfile.TemporaryDirectory(prefix="intelicraft-pack-") as work:
        manifest, files = collect(plugin_dir, component, include, Path(work), cache or cache_dir())
        return write_zip(manifest, files, out_dir)


def _output(**values: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    if target:
        with open(target, "a", encoding="utf-8") as out:
            out.write(lines)
    else:
        sys.stdout.write(lines)


def main(argv: list[str]) -> int:
    plugin_dir = Path(os.environ.get("PLUGIN_DIR", "."))
    package = os.environ.get("PACKAGE", "").strip()
    try:
        manifest = read_manifest(plugin_dir)
        if argv[1:] == ["inspect"]:
            if manifest["component"] and not package:
                raise PackError(
                    f"plugin.toml names the component {manifest['component']}: "
                    "set the `package` input to the Cargo package that builds it"
                )
            _output(
                grammars="true" if manifest["grammars"] else "false",
                component="true" if manifest["component"] else "false",
                **{"wasi-sdk": f"{TOOLCHAIN}-{host_platform()}"},
            )
            return 0
        if "TAG" in os.environ:
            check_tag(os.environ["TAG"], manifest["version"])
        component = None
        if manifest["component"] and package:
            component = component_path(Path(os.environ.get("WORKSPACE", ".")), package)
        asset = pack(
            plugin_dir,
            component,
            os.environ.get("INCLUDE", "").split(),
            Path(os.environ.get("OUT_DIR", ".")),
        )
    except PackError as error:
        print(f"::error::{error}", flush=True)
        return 1
    _output(asset=asset.as_posix())
    print(f"packed {asset}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
