"""Generic wheel discovery, version pinning and resource signature contracts."""

from base64 import urlsafe_b64encode
from dataclasses import replace
from hashlib import sha256
from importlib import metadata
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch
from weakref import WeakKeyDictionary

from orchpact.plugins import Plugin, PluginCatalog, PluginError, compatible


def sample_provider():
    return Plugin(name="摘要", interface="report.summary@1", inputs={"source": "Page"},
                  output="NonemptyText", types={"Page": {"record": {"text": "Text"}}},
                  usage="request", effects=("plugin.summary",),
                  invoke=lambda *, prompt, args: args["source"]["text"])


def broken_provider():
    raise RuntimeError("unavailable dependency")


class FixtureEntryPoint(metadata.EntryPoint):
    """Load a checked-in callable without creating any executable source during tests."""

    def load(self):
        module = sys.modules.setdefault(self.module, ModuleType(self.module))
        module.__file__ = str(self.dist.payload)
        return globals()[self.attr]


class Wheel(metadata.Distribution):
    """Read-only wheel metadata; entry points refer to the static fixtures above."""

    def __init__(self, name="sample-export", version="1.0.0", plugin_id="summary",
                 factory="sample_provider", record=None, editable=False, payload=Path(__file__)):
        self.name_value = name
        self.version_value = version
        self.plugin_id = plugin_id
        self.factory = factory
        self.payload = payload
        content = payload.read_bytes()
        self.size = len(content)
        digest = urlsafe_b64encode(sha256(content).digest()).rstrip(b"=").decode("ascii")
        self.record = "sha256=" + digest if record is None else record
        self.editable = editable

    @property
    def entry_points(self):
        ep = FixtureEntryPoint(self.plugin_id, "catalog_test_fixture:" + self.factory, "orchpact.plugins")
        return metadata.EntryPoints((ep._for(self),))

    def read_text(self, filename):
        return {
            "METADATA": f"Name: {self.name_value}\nVersion: {self.version_value}\n",
            "entry_points.txt": f"[orchpact.plugins]\n{self.plugin_id} = {__name__}:{self.factory}\n",
            "RECORD": f"{self.payload.name},{self.record},{self.size}\n",
            "direct_url.json": '{"dir_info":{"editable":true}}' if self.editable else None,
        }.get(filename)

    def locate_file(self, name):
        return self.payload.parent / name


class PluginCatalogTests(unittest.TestCase):
    def setUp(self):
        self.wheels = []
        self.addCleanup(sys.modules.pop, "catalog_test_fixture", None)
        self.enterContext(patch("orchpact.plugins.metadata.distributions", return_value=self.wheels))
        self.enterContext(patch("orchpact.plugins._loaded_modules", WeakKeyDictionary()))
        self.catalog = PluginCatalog()

    def test_hot_install_and_uninstall_are_visible_and_versioned(self):
        self.assertIsNone(self.catalog.get("summary"))
        self.wheels.append(Wheel())
        plugin = self.catalog.get("summary")
        self.assertEqual(plugin.manifest["id"], "summary")
        self.assertEqual(plugin.manifest["version"], "1.0.0")
        self.assertIn("sample-export==1.0.0/summary:", plugin.binding.implementation_id)
        self.assertEqual(plugin.binding.invoke(prompt=None, args={"source": {"text": "result"}}), "result")
        self.assertEqual(list(self.catalog.installed()), ["summary"])
        self.wheels.clear()
        self.assertIsNone(self.catalog.get("summary"))

    def test_ambiguous_entry_points_never_pick_by_install_order(self):
        self.wheels.extend([Wheel(), Wheel(name="other-export")])
        with self.assertRaisesRegex(PluginError, "Ambiguous"):
            self.catalog.get("summary")
        self.assertEqual(self.catalog.installed(), {})

    def test_repeated_entry_declarations_with_identical_names_and_versions_are_ambiguous(self):
        self.wheels.extend([Wheel(), Wheel()])
        with self.assertRaisesRegex(PluginError, "Ambiguous"):
            self.catalog.get("summary")

    def test_preimported_module_without_a_known_wheel_stamp_cannot_be_bound(self):
        self.wheels.append(Wheel())
        sys.modules["catalog_test_fixture"] = ModuleType("catalog_test_fixture")
        with self.assertRaisesRegex(PluginError, "Restart"):
            self.catalog.get("summary")

    def test_requesting_one_id_does_not_import_an_unrelated_plugin(self):
        self.wheels.extend([Wheel(), Wheel(name="broken", plugin_id="broken", factory="broken_provider")])
        with patch(f"{__name__}.broken_provider", side_effect=RuntimeError("broken")) as broken:
            self.assertIsNotNone(self.catalog.get("summary"))
            self.assertIsNone(self.catalog.get("missing"))
            broken.assert_not_called()
            self.assertEqual(list(self.catalog.installed()), ["summary"])
            with self.assertRaises(PluginError):
                self.catalog.get("broken")

    def test_live_wheel_replacement_cannot_relabel_an_already_loaded_module(self):
        self.wheels.append(Wheel())
        original = self.catalog.get("summary")
        self.wheels[:] = [Wheel(version="1.0.1")]
        with self.assertRaisesRegex(PluginError, "Restart"):
            PluginCatalog().get("summary")
        replacement = Path(self.enterContext(TemporaryDirectory())) / Path(__file__).name
        replacement.write_bytes(Path(__file__).read_bytes() + b"\n# Replacement payload.\n")
        self.wheels[:] = [Wheel(payload=replacement)]
        with self.assertRaisesRegex(PluginError, "Restart"):
            self.catalog.get("summary")
        self.assertEqual(original.manifest["version"], "1.0.0")

    def test_modified_installed_payload_is_rejected_even_with_original_record_size_and_mtime(self):
        source = Path(self.enterContext(TemporaryDirectory())) / "provider.py"
        source.write_bytes(b"VALUE = 1\n")
        self.wheels.append(Wheel(payload=source))
        self.assertIsNotNone(self.catalog.get("summary"))
        stat = source.stat()
        source.write_bytes(b"VALUE = 2\n")
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        with self.assertRaisesRegex(PluginError, "does not match its RECORD"):
            self.catalog.get("summary")
        self.assertEqual(self.catalog.installed(), {})

    def test_restoring_known_module_object_preserves_its_verified_origin(self):
        first, second = Wheel(), Wheel(version="2.0.0")
        self.wheels.append(first)
        original = self.catalog.get("summary")
        module = sys.modules.pop("catalog_test_fixture")
        self.wheels[:] = [second]
        self.assertEqual(self.catalog.get("summary").manifest["version"], "2.0.0")
        sys.modules["catalog_test_fixture"] = module
        with self.assertRaisesRegex(PluginError, "Restart"):
            self.catalog.get("summary")
        self.wheels[:] = [first]
        self.assertEqual(self.catalog.get("summary").binding.implementation_id, original.binding.implementation_id)

    def test_editable_or_unhashed_installation_cannot_claim_a_pinned_binding(self):
        for wheel in (Wheel(editable=True), Wheel(record="")):
            with self.subTest(wheel=wheel):
                self.wheels[:] = [wheel]
                with self.assertRaises(PluginError):
                    self.catalog.get("summary")

    def test_untrusted_value_types_or_missing_artifact_effect_are_rejected(self):
        self.wheels[:] = [Wheel()]
        for descriptor in (
            replace(sample_provider(), output="Accepted<Report>"),
            replace(sample_provider(), api_version=2),
            replace(sample_provider(), effects=("read.args",)),
            replace(sample_provider(), types={"Page": {"file_media": "text/plain"}}, output="Page"),
            replace(sample_provider(), present=5),
        ):
            with self.subTest(descriptor=descriptor), patch(f"{__name__}.sample_provider", return_value=descriptor):
                with self.assertRaises(PluginError):
                    self.catalog.get("summary")

    def test_match_checks_ports_structural_types_effect_ceiling_and_usage(self):
        self.wheels[:] = [Wheel()]
        manifest = self.catalog.get("summary").manifest
        resource = {"kind": "plugin", "interface": "report.summary@1", "inputs": {"source": "Page"},
                    "output": "NonemptyText", "effects": ["plugin.summary", "plugin.alias"], "usage": "request"}
        types = {"Page": {"record": {"text": "Text"}}, "Other": {"file_media": "text/plain"}}
        self.assertTrue(compatible(manifest, resource, types))
        self.assertFalse(compatible(manifest, resource, {"Page": {"record": {"text": "NonemptyText"}}}))
        for override in ({"interface": "report.summary@2"}, {"inputs": {"x": "Page"}}, {"output": "Text"},
                         {"effects": ["plugin.alias"]}, {"usage": "tokens"}, {"kind": "core.text"}):
            with self.subTest(override=override):
                self.assertFalse(compatible(manifest, resource | override, types))
