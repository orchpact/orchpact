"""Resolve versioned data-only workflow libraries before ordinary V1 compilation."""

from copy import deepcopy
from hashlib import sha256

from psycopg.types.json import Jsonb

from .compiler import canonical_json, compile_workflow
from .flowfile_reader import MAX_BYTES
from .schema import CompileError, IDENT, PINNED, keys, named, obj, require, string, validate


def digest(source):
    return sha256(canonical_json(source).encode("utf-8")).hexdigest()


def package_header(source):
    header = obj(source, "program").get("plugin")
    keys(header, "plugin", ("id", "exports"))
    package = string(header["id"], "plugin.id", PINNED)
    exports = obj(header["exports"], "plugin.exports")
    require(exports, "plugin.exports", "expected at least one public workflow")
    for _, target, path in named(exports, "plugin.exports"):
        string(target, path, PINNED)
        require(target in obj(source.get("workflows"), "workflows"), path, "expected a local workflow")
    return package, exports


def _library_source(source):
    package, _ = package_header(source)
    # Library entries can accept event proofs and references. This neutral entry
    # makes the compiler check them as subflows under the usual subflow rules.
    entry = "verify@1"
    imports = obj(source.get("imports", {}), "imports")
    while entry in source["workflows"] or entry in imports:
        entry = "verify." + entry
    scopes = deepcopy(source)
    del scopes["plugin"]
    for key in ("application", "budget", "presentation"):
        require(key not in scopes, f"{package}.{key}", "application-only declaration")
    scopes["application"] = {"id": "verify", "entry": entry}
    scopes["workflows"][entry] = {
        "inputs": {"value": "Text"}, "output": "Text", "effects": {"allow": ["read.args"]},
        "entry": "done", "nodes": {"done": {"RETURN": "$in.value"}},
    }
    return scopes, entry


class _Linker:
    def __init__(self, lookup):
        self.lookup = lookup
        self.symbols = {}
        self.active = []
        self.aggregate_size = 0
        self.sections = {key: {} for key in ("workflows", "prompts", "policies", "types", "resources")}
        self.review = None

    def library(self, package, path):
        require(package not in self.active, path, "cyclic workflow import: " + " -> ".join([*self.active, package]))
        if package in self.symbols:
            return self.symbols[package]
        require(len(self.active) < 48 and len(self.active) + len(self.symbols) < 128, path,
                "workflow import limit exceeded")
        source = self.lookup(package)
        require(source is not None, path, f"missing workflow plugin {package}")
        found, exports = package_header(source)
        require(found == package, path, f"expected {package}, found {found}")
        content = canonical_json(source).encode("utf-8")
        self.aggregate_size += len(content)
        require(self.aggregate_size <= MAX_BYTES, path, "workflow libraries exceed 2 MiB")
        fingerprint = sha256(content).hexdigest()
        prefix = "pkg" + fingerprint
        unit, verifier = _library_source(source)
        self.active.append(package)
        names = self.unit(unit, prefix=prefix, verifier=verifier)
        self.active.pop()
        interface = {name: names[target] for name, target in exports.items()}
        self.symbols[package] = fingerprint, interface
        return fingerprint, interface

    def put(self, section, name, value, *, share=False):
        items = self.sections[section]
        require(name not in items or (share and items[name] == value), f"{section}.{name}",
                "conflicting declarations across workflow packages")
        items[name] = value

    def unit(self, source, *, prefix=None, verifier=None):
        imports = source.pop("imports", {})
        # Each file owns its local declarations. An unrelated linked package must
        # never satisfy a reference to an undeclared prompt, policy or resource.
        validate(source, allow_unresolved_calls=True)
        flows = source["workflows"]
        if verifier:
            del flows[verifier]
        names = {n: f"{prefix}.{n}" if prefix else n for n in flows}
        targets = dict(names)
        for alias, spec, path in named(imports, "imports", PINNED):
            require(alias not in flows, path, "import shadows a local workflow")
            keys(spec, path, ("package", "export"), ("digest",))
            package = string(spec["package"], path + ".package", PINNED)
            public = string(spec["export"], path + ".export", IDENT)
            fingerprint, exports = self.library(package, path)
            require("digest" not in spec or spec["digest"] == fingerprint, path + ".digest",
                    f"workflow plugin {package} content digest differs")
            require(public in exports, path + ".export", f"{package} does not export {public}")
            targets[alias] = exports[public]

        def qualify(name):
            return f"{prefix}_{name}" if prefix else name

        for section in ("prompts", "policies"):
            for name, value in source.get(section, {}).items():
                self.put(section, qualify(name), value)
        # These are the caller-visible nominal types and workspace binding aliases.
        # They can be shared only when both files declare exactly the same contract.
        for section in ("types", "resources"):
            for name, value in source[section].items():
                self.put(section, name, value, share=True)
        if "review" in source:
            require(self.review is None or self.review == source["review"], "review",
                    "incompatible review contracts across workflow packages")
            self.review = source["review"]
        for name, flow in flows.items():
            for node_name, node in flow["nodes"].items():
                if "CALL" in node:
                    call = node["CALL"]
                    target = call["target"]
                    if target in targets:
                        call["target"] = targets[target]
                    elif target not in source["resources"]:
                        raise CompileError(f"{name}/{node_name}: unknown local target or workflow import {target}",
                                           workflow=name, node=node_name, field="CALL.target", reference=target)
                    if "prompt" in call:
                        call["prompt"] = qualify(call["prompt"])
                if "ACCEPT" in node:
                    node["ACCEPT"]["policy"] = qualify(node["ACCEPT"]["policy"])
            self.put("workflows", names[name], flow)
        return names

    def application(self, source):
        require("application" in source and "plugin" not in source, "application",
                "expected an application; install a workflow plugin with plugins install-flow")
        root = deepcopy(source)
        self.unit(root)
        for section, entries in self.sections.items():
            if entries or section in root:
                root[section] = entries
        if self.review is not None:
            root["review"] = self.review
        require(len(canonical_json(root).encode("utf-8")) <= MAX_BYTES, "imports", "linked workflow exceeds 2 MiB")
        return root


def link_application(source, lookup=None):
    """Return a portable, fully expanded application; lookup may only read declared package IDs."""
    if "imports" not in source and "plugin" not in source:
        return source
    return _Linker(lookup or (lambda package: None)).application(source)


def verify_library(source, lookup):
    unit, _ = _library_source(source)
    compile_workflow(_Linker(lookup).application(unit))


class WorkflowLibraries:
    def __init__(self, store, workspace):
        self.store, self.workspace = store, workspace

    def _lookup(self, conn, package):
        row = conn.execute("""
            SELECT definition FROM orchpact_workflow_libraries WHERE workspace_id=%s AND package=%s
        """, (self.workspace, package)).fetchone()
        return row["definition"] if row else None

    def link(self, source):
        if "imports" not in source and "plugin" not in source:
            return source
        with self.store.transaction() as conn:
            return link_application(source, lambda package: self._lookup(conn, package))

    def list(self):
        with self.store.transaction() as conn:
            return conn.execute("""
                SELECT package, digest, definition->'plugin'->'exports' AS exports
                FROM orchpact_workflow_libraries WHERE workspace_id=%s ORDER BY package
            """, (self.workspace,)).fetchall()

    def materialize(self, definition, *, package, export, digest):
        """Add one pinned public entry and its closure to an editable, possibly unfinished draft."""
        from .workflow_export import export_workflow_plugin

        string(package, "package", PINNED)
        string(export, "export", IDENT)
        string(digest, "digest", r"[0-9a-f]{64}")
        draft = deepcopy(obj(definition, "definition"))
        require(draft.get("format") == "orchpact.v1" and isinstance(draft.get("application"), dict)
                and "plugin" not in draft, "definition", "expected an application draft")
        with self.store.transaction() as conn:
            linker = _Linker(lambda target: self._lookup(conn, target))
            fingerprint, public = linker.library(package, "package")
        require(fingerprint == digest, "digest", "workflow plugin content digest differs")
        require(export in public, "export", f"{package} does not export {export}")
        target = public[export]
        linked = {"format": draft["format"], **linker.sections}
        if linker.review is not None:
            linked["review"] = linker.review
        closure = export_workflow_plugin(linked, workflow=target, package=package, entry=export)
        for section in ("types", "resources", "prompts", "workflows", "policies"):
            if not closure.get(section):
                continue
            existing = obj(draft.setdefault(section, {}), section)
            for name, value in closure[section].items():
                require(name not in existing or existing[name] == value, f"{section}.{name}",
                        "conflict with editable draft; existing declaration was preserved")
                existing[name] = value
        if "review" in closure:
            require("review" not in draft or draft["review"] == closure["review"], "review",
                    "incompatible review contract in editable draft")
            draft["review"] = closure["review"]
        require(len(canonical_json(draft).encode("utf-8")) <= MAX_BYTES, "definition", "draft exceeds 2 MiB")
        return {"definition": draft, "target": target}

    def install(self, source):
        package, exports = package_header(source)
        fingerprint = digest(source)
        with self.store.transaction() as conn:
            verify_library(source, lambda key: self._lookup(conn, key))
            conn.execute("""
                INSERT INTO orchpact_workflow_libraries(workspace_id, package, digest, definition)
                VALUES (%s,%s,%s,%s) ON CONFLICT (workspace_id,package) DO NOTHING
            """, (self.workspace, package, fingerprint, Jsonb(source)))
            stored = self._lookup(conn, package)
            require(stored == source, "plugin.id", f"{package} is already installed with different content; increment its version")
        return {"package": package, "digest": fingerprint, "exports": exports}
