"""Binding configuration is workspace-local, pinned, and disjoint from runtime arguments."""

from base64 import b64decode, b64encode
from io import BytesIO
from unittest import TestCase
from uuid import uuid4
from zipfile import ZipFile

from orchpact.plugins import PluginCatalog, PluginError
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin, installed_word


def signature(provider):
    manifest = provider.manifest
    return {"kind": "plugin", **{key: manifest[key] for key in ("interface", "inputs", "output", "effects", "usage")}}


class PluginConfigurationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()

    def test_templates_are_private_pinned_install_inputs(self):
        workspace, other = str(uuid4()), str(uuid4())
        with installed_word() as location:
            catalog = PluginCatalog(paths=[location])
            ws = WorkspacePlugins(self.store, catalog)
            renderer = catalog.get("word-template")
            basic = catalog.get("word-export")
            program = {"resources": {"word": signature(renderer)}, "types": renderer.manifest["types"]}

            def bind(scope, title):
                template = basic.binding.invoke(prompt=None, args={"title": title, "body": "{{body}}"})
                return ws.bind(scope, "word", "word-template", definition=program, configuration={"template": template})

            def resolve(scope, pins=None):
                with self.store.transaction() as conn:
                    return ws.resolved(conn, scope, program, ["word"], pins=pins)

            with self.assertRaisesRegex(PluginError, "template"):
                ws.bind(workspace, "word", "word-template", definition=program)
            with self.assertRaisesRegex(PluginError, "title"):
                bind(workspace, "缺少标题占位")
            self.assertEqual(resolve(workspace), {})
            grant_a = bind(workspace, "A / {{title}}")
            pin = {"word": {"implementation_id": grant_a["implementation_id"]}}
            grant_b = bind(workspace, "B / {{title}}")
            self.assertNotEqual(grant_a["configuration_revision"], grant_b["configuration_revision"])
            self.assertEqual(bind(workspace, "B / {{title}}"), grant_b)
            self.assertEqual(resolve(other, pin), {})
            bind(other, "B / {{title}}")
            self.assertEqual(resolve(other, pin), {})
            listing = ws.describe(workspace, program)
            self.assertEqual(listing["resources"]["word"]["configuration_revision"], grant_b["configuration_revision"])
            self.assertNotIn("base64", str(listing))
            self.assertNotIn("'data':", str(listing))
            args = {"title": "测试", "body": "第一行\n第二行"}
            current = resolve(workspace)["word"]
            old = resolve(workspace, pin)["word"]
            for prefix, selected in (("A", old), ("B", current)):
                file = selected.binding.invoke(prompt=None, args=args)
                self.assertEqual(file, selected.binding.invoke(prompt=None, args=args))
                self.assertEqual(selected.present({"payload": file})["preview_paragraphs"],
                                 [prefix + " / 测试", args["body"]])
            ws.unbind(workspace, "word")
            self.assertEqual(resolve(workspace, pin), {})

    def test_placeholders_survive_word_run_boundaries(self):
        with installed_word() as location:
            catalog = PluginCatalog(paths=[location])
            file = catalog.get("word-export").binding.invoke(prompt=None, args={"title": "{{title}}", "body": "{{body}}"})
            output = BytesIO()
            with ZipFile(BytesIO(b64decode(file["data"]))) as src, ZipFile(output, "w") as dst:
                for info in src.infolist():
                    data = src.read(info)
                    if info.filename == "word/document.xml":
                        # Insert a second run as Word does after a formatting change.
                        data = data.replace(b"{{title}}", b"{{ti</ns0:t></ns0:r><ns0:r><ns0:t>tle}}")
                        self.assertIn(b"tle}}", data)
                    dst.writestr(info, data)
            file["data"] = b64encode(output.getvalue()).decode()
            provider = catalog.get("word-template").with_configuration({"template": file})
            args = {"title": "Title & <tag>", "body": "{{title}}"}
            rendered = provider.binding.invoke(prompt=None, args=args)
            self.assertEqual(provider.present({"payload": rendered})["preview_paragraphs"], list(args.values()))

    def test_rule_config_cannot_be_set_from_call_ports(self):
        with installed_plugin("field-rules") as location:
            catalog = PluginCatalog(paths=[location])
            check = catalog.get("nonempty-text")
            self.assertEqual(check.manifest["inputs"], {"value": "Text"})
            self.assertIn("FieldIssue", check.manifest["types"])
            self.assertNotIn("value", check.manifest["install_inputs"])
            with self.assertRaisesRegex(PluginError, "value"):
                check.with_configuration({"value": "运行参数"})
            provider = check.with_configuration({"field": "material"})
            issue = provider.binding.invoke(prompt=None, args={"value": "  "})
            self.assertEqual(issue["verdict"], "needs_input")
            self.assertEqual(issue["issues"], [{"field": "material", "reason": issue["reason"]}])
            self.assertEqual(provider.binding.invoke(prompt=None, args={"value": "已补件"})["issues"], [])
            check_enum = catalog.get("enum-text").with_configuration({}).binding.invoke
            self.assertEqual(check_enum(prompt=None, args={"value": "txt", "allowed": "txt\ndocx"})["verdict"], "pass")
            self.assertEqual(check_enum(prompt=None, args={"value": "pdf", "allowed": "txt\ndocx"})["verdict"],
                             "needs_input")
