"""Tests of pack.py. Run as a script: `python3 publish/tests/test_pack.py`.

The grammar build downloads wasi-sdk and a grammar's source; it runs only
with PACK_TEST_NETWORK=1 (the Check workflow sets it).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import pack  # noqa: E402

FIXTURES = HERE / "fixtures"


class Licences(unittest.TestCase):
    def test_the_shared_cases(self):
        """licence-cases.json is the file Intelicraft tests its Rust with
        (crates/plugin-pack/tests/fixtures): both give the same answers."""
        cases = json.loads((HERE / "licence-cases.json").read_text())
        self.assertGreater(len(cases), 20)
        for case in cases:
            with self.subTest(case["name"]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for name, text in case["files"].items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text(text)
                if "licence" in case:
                    found, _ = pack.check_licence(root, case.get("path"))
                    self.assertEqual(found, case["licence"])
                else:
                    with self.assertRaises(pack.PackError) as raised:
                        pack.check_licence(root, case.get("path"))
                    self.assertIn(case["error"], str(raised.exception))

    def test_a_grammar_with_a_forbidden_licence_is_not_built(self):
        grammar = {
            "name": "gpl",
            "repository": "https://example.invalid/tree-sitter-gpl",
            "rev": "0123456789abcdef0123456789abcdef01234567",
            "path": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            out, cache = Path(directory) / "out", Path(directory) / "cache"
            cache.mkdir()
            with self.assertRaises(pack.PackError) as raised:
                pack.build_grammar(FIXTURES / "gpl-grammar", grammar, out, cache)
            self.assertIn("GPL is not allowed", str(raised.exception))
            self.assertIn("MIT, Apache-2.0", str(raised.exception))
            # It failed before any toolchain was fetched.
            self.assertFalse(out.exists())
            self.assertEqual(list(cache.iterdir()), [])


class Packing(unittest.TestCase):
    def test_a_plugin_without_code_packs_without_cargo(self):
        with tempfile.TemporaryDirectory() as directory:
            first = pack.pack(FIXTURES / "theme", None, [], Path(directory) / "a")
            self.assertEqual(first.name, "theme-fixture-1.2.3.zip")
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(
                    archive.namelist(),
                    [
                        "plugin.toml",
                        "README.md",
                        "themes/Fixture.icls",
                        "themes/fixture.theme.json",
                    ],
                )
            second = pack.pack(FIXTURES / "theme", None, [], Path(directory) / "b")
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_a_component_and_included_files_are_packed(self):
        with tempfile.TemporaryDirectory() as directory:
            component = Path(directory) / "with_code.wasm"
            component.write_bytes(b"\0asm")
            asset = pack.pack(FIXTURES / "with-code", component, ["data"], Path(directory))
            with zipfile.ZipFile(asset) as archive:
                self.assertEqual(
                    archive.namelist(), ["plugin.toml", "data/notes.txt", "plugin.wasm"]
                )
                self.assertEqual(archive.read("plugin.wasm"), b"\0asm")
            with self.assertRaisesRegex(pack.PackError, "package"):
                pack.pack(FIXTURES / "with-code", None, [], Path(directory))
            with self.assertRaisesRegex(pack.PackError, "nope does not exist"):
                pack.pack(FIXTURES / "with-code", component, ["nope"], Path(directory))
            with self.assertRaisesRegex(pack.PackError, "relative path"):
                pack.pack(FIXTURES / "with-code", component, ["../theme"], Path(directory))

    def test_declared_files_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = Path(directory)
            (plugin / "plugin.toml").write_text(
                'id = "p"\nname = "P"\nversion = "1.0.0"\napi = "0.3"\n'
                '[[themes]]\npath = "themes/missing.theme.json"\n'
            )
            with self.assertRaisesRegex(pack.PackError, "themes/missing.theme.json"):
                pack.pack(plugin, None, [], plugin / "out")

    def test_grammar_declarations_are_validated(self):
        rev = "0123456789abcdef0123456789abcdef01234567"
        for grammar, message in (
            ({"name": "x", "repository": "git@github.com:a/b", "rev": rev}, "https://"),
            ({"name": "x", "repository": "https://e.invalid/a", "rev": "main"}, "full commit"),
            ({"name": "a b", "repository": "https://e.invalid/a", "rev": rev}, "grammar name"),
            (
                {"name": "x", "repository": "https://e.invalid/a", "rev": rev, "path": "../up"},
                "relative path",
            ),
        ):
            with self.assertRaisesRegex(pack.PackError, message):
                pack.validate_grammar(grammar)

    def test_the_tag_must_name_the_version(self):
        pack.check_tag("v1.2.3", "1.2.3")
        pack.check_tag("my-plugin-v1.2.3-beta.1", "1.2.3-beta.1")
        with self.assertRaises(pack.PackError):
            pack.check_tag("v1.2.4", "1.2.3")

    def test_every_archive_has_a_sha256(self):
        for name, digest in pack.WASI_SDK_ARCHIVES.items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$", name)
        self.assertIn(pack.host_platform(), pack.WASI_SDK_ARCHIVES)


@unittest.skipUnless(os.environ.get("PACK_TEST_NETWORK") == "1", "needs PACK_TEST_NETWORK=1")
class GrammarBuild(unittest.TestCase):
    def test_a_declared_grammar_is_built_from_its_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            asset = pack.pack(FIXTURES / "lang-xml", None, [], Path(directory))
            with zipfile.ZipFile(asset) as archive:
                self.assertEqual(
                    archive.namelist(),
                    [
                        "plugin.toml",
                        "grammars/xml.LICENSE",
                        "grammars/xml.toml",
                        "grammars/xml.wasm",
                        "languages/xml/highlights.scm",
                    ],
                )
                self.assertTrue(archive.read("grammars/xml.wasm").startswith(b"\0asm"))
                self.assertIn(b"Permission is hereby granted", archive.read("grammars/xml.LICENSE"))
                info = tomllib.loads(archive.read("grammars/xml.toml").decode())
            self.assertEqual(
                info,
                {
                    "license": "MIT",
                    "path": "xml",
                    "repository": "https://github.com/tree-sitter-grammars/tree-sitter-xml",
                    "rev": "4b64dd3a03ec002258d6268d712fd93716d6ab57",
                    "toolchain": "wasi-sdk-35.0",
                },
            )
            expected = os.environ.get("PACK_TEST_XML_SHA256")
            if expected:
                with zipfile.ZipFile(asset) as archive:
                    actual = hashlib.sha256(archive.read("grammars/xml.wasm")).hexdigest()
                self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
