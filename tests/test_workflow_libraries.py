from copy import deepcopy
from io import StringIO
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from orchpact.__main__ import main
from orchpact.applications import Applications
from orchpact.canvas import CanvasAPI
from orchpact.compiler import CompileError, compile_workflow
from orchpact.executor import Executor
from orchpact.flowfile_reader import parse
from orchpact.flowfile_writer import render
from orchpact.machine import initialize, drive
from orchpact.store import PostgresStore
from orchpact.workflow_libraries import WorkflowLibraries, digest, link_application

from pg_cluster import isolated_postgres


SOURCE = """orchflow 1
plugin text-kit@1 { exports = { clean = clean@1 } }
flow clean@1 {
  inputs = { value = Text }
  output = Text
  effects = { allow = [read.args] }
  entry = go
  node go { CALL private@1(value=$in.value) -> done(value=$out) }
  node done(value=Text) { RETURN $value }
}
flow private@1 {
  inputs = { value = Text }
  output = Text
  effects = { allow = [read.args] }
  entry = done
  node done { RETURN $in.value }
}
"""
APP = """orchflow 1
app sample { entry = start@1 }
use scrub@1 { package = text-kit@1 export = clean }
flow start@1 {
  inputs = { material = Text }
  output = Text
  effects = { allow = [read.args] }
  entry = call
  node call { CALL scrub@1(value=$in.material) -> done(value=$out) }
  node done(value=Text) { RETURN $value }
}
"""


class WorkflowLibraryTests(TestCase):
    def test_export_report_subflow_carries_only_its_private_dependencies(self):
        report = Path(__file__).parent / "fixtures/report-assistant/report-assistant.orchflow"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "writing.orchflow"
            self.assertEqual(main(["export-plugin", str(report), "--workflow", "write@2", "--package",
                                   "report-writing@1", "--entry", "draft", "-o", str(path)]), 0)
            library = parse(path.read_text())
        self.assertEqual(library["plugin"]["exports"], {"draft": "write@2"})
        self.assertEqual(set(library["resources"]), {"writer"})
        self.assertEqual(set(library["types"]), {"Draft"})
        self.assertEqual(set(library["prompts"]), {"write"})
        self.assertNotIn("review", library)
        app = parse(report.read_text())
        del app["workflows"]["write@2"]
        app["imports"] = {"write@2": {"package": "report-writing@1", "export": "draft"}}
        linked = link_application(app, {"report-writing@1": library}.get)
        self.assertEqual(compile_workflow(linked)["partitions"]["report@3"][0]["required_resources"],
                         compile_workflow(parse(report.read_text()))["partitions"]["report@3"][0]["required_resources"])

    def test_link_is_deterministic_and_snapshot_runs_without_library(self):
        app, library = parse(APP), parse(SOURCE)
        self.assertEqual(parse(render(library)), library)
        self.assertEqual(parse(render(app)), app)
        libraries = {"text-kit@1": library}
        linked = link_application(app, libraries.get)
        self.assertNotIn("imports", linked)
        standalone = parse(render(linked))
        ir = compile_workflow(standalone)
        self.assertEqual(ir, compile_workflow(app, libraries=libraries))
        self.assertIn(digest(library), ir["instructions"][0]["operand"]["target"])
        state = initialize(ir, {"material": "原材料"})
        drive(ir, state, {}, "trial")
        self.assertEqual((state["status"], state["result"]), ("completed", "原材料"))
        self.assertEqual(app, parse(APP))

    def test_missing_private_cycle_and_digest_mismatch(self):
        library = parse(SOURCE)
        for source, libraries, error in (
            (APP, {}, "missing workflow plugin"),
            (APP.replace("export = clean", "export = private"), {"text-kit@1": library}, "does not export"),
            (APP.replace("export = clean", "export = clean digest = wrong"), {"text-kit@1": library}, "digest differs"),
            (APP, {"text-kit@1": parse(SOURCE.replace("flow clean@1", "use loop@1 { package = text-kit@1 export = clean }\nflow clean@1"))}, "cyclic"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(CompileError, error):
                compile_workflow(parse(source), libraries=libraries)

    def test_private_name_cannot_be_guessed_and_native_contracts_still_checked(self):
        library = parse(SOURCE)
        app = parse(APP)
        private = f"pkg{digest(library)}.private@1"
        app["workflows"]["start@1"]["nodes"]["call"]["CALL"]["target"] = private
        with self.assertRaisesRegex(CompileError, "unknown local target"):
            compile_workflow(app, libraries={"text-kit@1": library})
        for edited, expected in ((APP.replace("scrub@1(value=", "scrub@1(mistyped="), "input|argument"),
                                  (APP.replace("[read.args]", "[]"), "effects")):
            with self.subTest(expected=expected), self.assertRaisesRegex(CompileError, expected) as error:
                compile_workflow(parse(edited), libraries={"text-kit@1": library})
            self.assertEqual(error.exception.diagnostic["node"], "call")

    def test_two_versions_private_names_are_isolated_and_transitive_calls_resolve(self):
        first = parse(SOURCE)
        second = parse(SOURCE.replace("plugin text-kit@1", "plugin text-kit@2")
                       .replace("flow clean@1", "use previous@1 {package=text-kit@1 export=clean}\nflow clean@1")
                       .replace("CALL private@1", "CALL previous@1"))
        app = parse(APP.replace("package = text-kit@1", "package = text-kit@2"))
        ir = compile_workflow(app, libraries={"text-kit@1": first, "text-kit@2": second})
        self.assertEqual(len([f for f in ir["workflows"] if f.endswith(".private@1")]), 2)
        state = initialize(ir, {"material": "source"})
        drive(ir, state, {}, "trial")
        self.assertEqual(state["result"], "source")

    def test_caller_must_allow_capability_used_only_in_private_library_flow(self):
        source = SOURCE.replace("flow clean@1", """
resource filter { kind=plugin interface=text.filter@1 inputs={value=Text} output=Text
                  effects=[plugin.filter] usage=request }
flow clean@1""").replace("[read.args]", "[read.args,plugin.filter]").replace(
            "node done { RETURN $in.value }",
            "node done { CALL filter(value=$in.value) -> result(value=$out) }\n"
            "node result(value=Text) { RETURN $value }")
        library = {"text-kit@1": parse(source)}
        with self.assertRaisesRegex(CompileError, "plugin.filter") as error:
            compile_workflow(parse(APP), libraries=library)
        self.assertEqual(error.exception.diagnostic["workflow"], "start@1")
        ir = compile_workflow(parse(APP.replace("[read.args]", "[read.args,plugin.filter]")), libraries=library)
        self.assertEqual(ir["partitions"]["start@1"][0]["required_resources"], ["filter"])

    def test_compiler_cli_local_explicit_library_and_portable_import(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            app, lib, output = [Path(directory) / p for p in ("app.orchflow", "lib.orchflow", "app.json")]
            app.write_text(APP)
            lib.write_text(SOURCE)
            self.assertEqual(main(["import", str(app), "--library", str(lib), "-o", str(output)]), 0)
            lib.unlink()
            self.assertEqual(main(["compile", str(output)]), 0)


class WorkflowLibraryRegistryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres())
        cls.store = PostgresStore(cls.dsn)
        cls.store.install()

    def test_picker_materializes_only_selected_pinned_closure_on_an_unfinished_draft(self):
        workspace = str(uuid4())
        registry = WorkflowLibraries(self.store, workspace)
        library = parse(SOURCE)
        library["plugin"]["exports"]["unused"] = "unrelated@1"
        library["workflows"]["unrelated@1"] = deepcopy(library["workflows"]["private@1"])
        library["resources"]["unrelated"] = {"kind": "plugin", "interface": "other.export@1",
                                             "inputs": {"value": "Text"}, "output": "Text",
                                             "effects": ["plugin.other"], "usage": "request"}
        installed = registry.install(library)
        apps = Applications(self.store, workspace, "editor", None)
        original = apps.create({"id": "blank", "title": "Blank"})["definition"]
        selection = {"package": installed["package"], "digest": installed["digest"], "export": "clean"}
        entry = registry.materialize(original, **selection)
        draft, target = entry["definition"], entry["target"]
        root = original["application"]["entry"]
        self.assertEqual(draft["workflows"][root], original["workflows"][root])
        self.assertEqual(draft["workflows"][root]["nodes"], {})
        self.assertEqual(set(draft["workflows"]), {root, target, f"pkg{installed['digest']}.private@1"})
        self.assertEqual(draft["resources"], original["resources"])
        self.assertEqual(registry.materialize(draft, **selection), entry)
        self.assertEqual(apps.draft("blank")["definition"], original)
        for scope, args, problem in ((registry, {**selection, "export": "private"}, "does not export"),
                                     (registry, {**selection, "digest": "a" * 64}, "digest differs"),
                                     (WorkflowLibraries(self.store, str(uuid4())), selection, "missing workflow plugin")):
            with self.subTest(problem=problem), self.assertRaisesRegex(CompileError, problem):
                scope.materialize(original, **args)
        changed = deepcopy(draft)
        changed["workflows"][target]["nodes"]["done"]["RETURN"] = "$in.value"
        with self.assertRaisesRegex(CompileError, "conflict with editable draft"):
            registry.materialize(changed, **selection)
        # Wire it normally and run the resulting standalone source.
        flow = parse(APP)["workflows"]["start@1"]
        flow["nodes"]["call"]["CALL"]["target"] = target
        draft["workflows"][root] = flow
        draft["application"].pop("input_labels", None)
        ir = compile_workflow(draft)
        state = initialize(ir, {"material": "connected"})
        drive(ir, state, {}, "trial")
        self.assertEqual(state["result"], "connected")

    def test_cli_workspace_registry_and_app_import(self):
        workspace = str(uuid4())
        libraries = WorkflowLibraries(self.store, workspace)
        original = parse(SOURCE)
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()), patch.dict(
                "os.environ", {"ORCHPACT_DATABASE_URL": self.dsn}):
            package = Path(directory) / "text-kit.orchflow"
            package.write_text(SOURCE)
            self.assertEqual(main(["plugins", "install-flow", str(package), "--workspace", workspace]), 0)
        self.assertEqual(libraries.install(original), libraries.list()[0])
        changed = deepcopy(original)
        changed["prompts"]["different"] = "New content"
        with self.assertRaisesRegex(CompileError, "increment its version"):
            libraries.install(changed)
        other = WorkflowLibraries(self.store, str(uuid4()))
        self.assertEqual(other.list(), [])
        with self.assertRaisesRegex(CompileError, "missing workflow plugin"):
            other.link(parse(APP))
        application = Applications(self.store, workspace, "author", None)
        imported = application.import_file({"id": "new", "document": APP})
        copy = imported["definition"]
        self.assertNotIn("imports", copy)
        editor = CanvasAPI(None, Executor(self.store, {}), workspace_id=workspace, actor_id="author")
        path = "/api/applications/new"
        compiled = editor.dispatch("POST", path + "/compile", {"definition": copy})["program_sha256"]
        run = editor.dispatch("POST", path + "/runs", {"program_sha256": compiled, "definition": copy,
                                                     "inputs": {"material": "trial"}})["run_id"]
        changed = deepcopy(copy)
        changed["workflows"]["start@1"]["nodes"]["done"]["RETURN"] = "$in.material"
        editor.dispatch("POST", path + "/draft", {"revision": imported["revision"], "definition": changed})
        snapshot = editor.dispatch("GET", f"{path}/trials/{run}/export")
        self.assertEqual(snapshot["program_sha256"], compiled)
        portable = other.link(parse(snapshot["document"]))
        self.assertEqual(portable, copy)
        ir = compile_workflow(portable)
        state = initialize(ir, {"material": "ready"})
        drive(ir, state, {}, "trial")
        self.assertEqual(state["result"], "ready")
