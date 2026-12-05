"""Host-installed offline providers, selected and pinned by workspace administrators."""

import re
from copy import deepcopy
from uuid import UUID

from .plugins import PluginCatalog, PluginError, compatible


class WorkspacePlugins:
    def __init__(self, store, catalog=None):
        self.store = store
        self.catalog = catalog if catalog is not None else PluginCatalog()

    def bind(self, workspace_id, alias, plugin_id, *, definition=None, configuration=None):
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
        config = {} if configuration is None else configuration
        try:
            configured = plugin.with_configuration(config)
        except PluginError as error:
            raise PluginError(f"工作空间 {workspace_id}，插件 {alias}：{error}") from error
        with self.store.transaction() as conn:
            if plugin.manifest["interface"] == "model.text.generate@1":
                connection = configured.configuration.get("connection", "")
                try:
                    if not connection.startswith("workspace-model:"):
                        raise ValueError
                    model_id = UUID(connection.removeprefix("workspace-model:"))
                except (ValueError, AttributeError) as error:
                    raise PluginError(f"{alias}.connection 需要当前工作空间的模型配置修订。") from error
                if not self.store.text_model(conn, workspace_id, model_id):
                    raise PluginError(f"{alias}.connection 未绑定到本工作空间的模型配置。")
            self.store.bind_plugin(conn, workspace_id, alias, plugin, configuration=configured.configuration,
                                   revision=configured.configuration_revision)
        return {"workspace_id": workspace_id, "alias": alias, "plugin_id": plugin_id,
                "implementation_id": configured.binding.implementation_id,
                "configuration_revision": configured.configuration_revision}

    def unbind(self, workspace_id, alias):
        with self.store.transaction() as conn:
            return self.store.unbind_plugin(conn, workspace_id, alias)

    def resolved(self, conn, workspace_id, program, aliases, *, pins=None):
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
                if not plugin or plugin.binding.implementation_id != row["implementation_id"]:
                    continue
                if not compatible(plugin.manifest, program["resources"][alias], program["types"]):
                    continue
                revision = row["configuration_revision"]
                if pins is not None and alias in pins:
                    pinned = pins[alias]["implementation_id"]
                    base_id = plugin.binding.implementation_id
                    if pinned == base_id:
                        revision = None
                    elif pinned.startswith(base_id + "/config:"):
                        revision = pinned[len(base_id + "/config:"):]
                    else:
                        continue
                if revision is not None:
                    config = self.store.plugin_configuration(conn, workspace_id, alias, row["implementation_id"], revision)
                    if config is None:
                        continue
                    plugin = plugin.with_configuration(config)
                    if revision != plugin.configuration_revision:
                        continue
                elif plugin.configure is not None:
                    continue
                resolved[alias] = plugin
            except PluginError:
                continue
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
                                "version": manifest["version"], "interface": manifest["interface"],
                                "configuration_revision": row["configuration_revision"]}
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
            plugins = self.resolved(conn, workspace_id, program, aliases, pins=pins)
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
