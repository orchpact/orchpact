"""Host-installed offline providers, selected and pinned by workspace administrators."""

import re
from copy import deepcopy

from .plugins import PluginCatalog, PluginError, compatible


class WorkspacePlugins:
    def __init__(self, store, catalog=None):
        self.store = store
        self.catalog = catalog if catalog is not None else PluginCatalog()

    def bind(self, workspace_id, alias, plugin_id, *, definition=None):
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise PluginError("请选择工作空间。")
        if not isinstance(alias, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias):
            raise PluginError("绑定别名必须是有效的资源名称。")
        if not isinstance(plugin_id, str):
            raise PluginError("插件标识无效。")
        plugin = self.catalog.get(plugin_id)
        if plugin is None:
            raise PluginError(f"宿主尚未安装插件 {plugin_id}。")
        if definition and alias in definition["resources"]:
            spec = definition["resources"][alias]
            if spec["kind"] != "plugin" or not compatible(plugin.manifest, spec, definition["types"]):
                raise PluginError(f"插件与资源 {alias} 的接口契约不兼容。")
        with self.store.transaction() as conn:
            self.store.bind_plugin(conn, workspace_id, alias, plugin)
        return {"workspace_id": workspace_id, "alias": alias, "plugin_id": plugin_id,
                "implementation_id": plugin.binding.implementation_id}

    def unbind(self, workspace_id, alias):
        with self.store.transaction() as conn:
            return self.store.unbind_plugin(conn, workspace_id, alias)

    def resolved(self, conn, workspace_id, program, aliases):
        """Only load plugins on the selected partition. Hold their workspace grant for this command."""
        aliases = [name for name in aliases if program["resources"][name]["kind"] == "plugin"]
        if not aliases:
            return {}
        rows = self.store.plugin_bindings(conn, workspace_id, aliases=aliases, lock=True)
        resolved = {}
        for alias in aliases:
            row = rows.get(alias)
            if not row:
                continue
            try:
                plugin = self.catalog.get(row["plugin_id"])
            except PluginError:
                continue
            if (plugin and plugin.binding.implementation_id == row["implementation_id"]
                    and compatible(plugin.manifest, program["resources"][alias], program["types"])):
                resolved[alias] = plugin
        return resolved

    def describe(self, workspace_id, definition):
        with self.store.transaction() as conn:
            rows = self.store.plugin_bindings(conn, workspace_id)
        installed = self.catalog.installed()
        providers = {key: {**p.manifest, "bindings": []} for key, p in installed.items()}
        resources = {}
        aliases = sorted(set(rows) | set(definition["resources"]))
        for alias in aliases:
            spec = definition["resources"].get(alias)
            if spec and spec["kind"] != "plugin":
                continue
            row = rows.get(alias)
            if not row:
                resources[alias] = {"status": "unbound", "interface": spec["interface"]}
                continue
            plugin = installed.get(row["plugin_id"])
            status = "bound"
            if not plugin or plugin.binding.implementation_id != row["implementation_id"]:
                status = "unavailable"
            elif spec and not compatible(plugin.manifest, spec, definition["types"]):
                status = "incompatible"
            else:
                providers[row["plugin_id"]]["bindings"].append(alias)
            manifest = row["manifest"]
            resources[alias] = {"status": status, "plugin_id": row["plugin_id"], "name": manifest["name"],
                                "version": manifest["version"], "interface": manifest["interface"]}
        return {"workspace_id": workspace_id, "plugins": list(providers.values()), "resources": resources}

    def presentation(self, workspace_id, actor_id, view):
        """Offer the saved candidate to its pinned, still-authorized presentation provider."""
        candidate = view.get("candidate")
        if not candidate or isinstance(candidate["payload"], str):
            return {}
        with self.store.transaction() as conn:
            run = self.store.get_run(conn, workspace_id, view["run_id"], owner_id=actor_id)
            if not run:
                return {}
            program, pins = run["program"], run["bindings"]
            kind = program["types"][candidate["type"]]["payload"]
            aliases = [name for name in pins if program["resources"][name].get("output") == kind]
            plugins = self.resolved(conn, workspace_id, program, aliases)
            presenters = [p.present for name, p in plugins.items()
                          if p.present and p.binding.implementation_id == pins[name]["implementation_id"]]
            if len(aliases) == 1 and len(presenters) == 1:
                try:
                    result = presenters[0](deepcopy(candidate))
                except Exception:  # A broken preview must not hide a committed delivery.
                    return {}
                if isinstance(result, dict) and isinstance(result.get("preview_paragraphs"), list):
                    lines = result["preview_paragraphs"]
                    if all(isinstance(line, str) for line in lines):
                        return {"preview_paragraphs": lines}
        return {}
