"""Host-side commands for discovering wheels and managing workspace grants."""

from configparser import ConfigParser, Error as ConfigError
from email.parser import BytesParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import BadZipFile, ZipFile

from .plugins import ENTRY_POINT_GROUP, PluginCatalog, PluginError
from .store import PostgresStore
from .workspace_plugins import WorkspacePlugins


def add_commands(parser):
    plugins = parser.add_parser("plugins", help="Install trusted local plugin wheels and manage workspace bindings")
    commands = plugins.add_subparsers(dest="plugin_command", required=True)
    install = commands.add_parser("install", help="Install a trusted local wheel into this interpreter")
    install.add_argument("wheel", type=Path)
    flow = commands.add_parser("install-flow", help="Install a versioned data-only .orchflow library")
    flow.add_argument("file", type=Path)
    flow.add_argument("--workspace", required=True)
    flows = commands.add_parser("list-flows", help="List installed workflow library versions and public exports")
    flows.add_argument("--workspace", required=True)
    listing = commands.add_parser("list", help="List installed plugins, optionally with workspace grants")
    listing.add_argument("--workspace")
    bind = commands.add_parser("bind", help="Pin an installed implementation under a workspace alias")
    bind.add_argument("plugin_id")
    bind.add_argument("--workspace", required=True)
    bind.add_argument("--as", required=True, dest="alias")
    bind.add_argument("--config", type=Path, help="JSON file with this binding’s installation inputs")
    unbind = commands.add_parser("unbind", help="Remove a workspace grant")
    unbind.add_argument("--workspace", required=True)
    unbind.add_argument("--as", required=True, dest="alias")


def _wheel_plugins(path):
    try:
        with ZipFile(path) as wheel:
            entries = [name for name in wheel.namelist() if re.fullmatch(r"[^/]+\.dist-info/entry_points\.txt", name)]
            if len(entries) != 1:
                raise PluginError("安装包需要包含插件入口声明。")
            config = ConfigParser(interpolation=None)
            config.optionxform = str
            config.read_string(wheel.read(entries[0]).decode("utf-8"))
            if not config.has_section(ENTRY_POINT_GROUP) or not config.options(ENTRY_POINT_GROUP):
                raise PluginError(f"安装包未声明 {ENTRY_POINT_GROUP} 入口。")
            metadata = BytesParser().parsebytes(wheel.read(entries[0].rsplit("/", 1)[0] + "/METADATA"))
            name = re.sub(r"[-_.]+", "-", metadata["Name"]).lower()
            return name, metadata["Version"], config.options(ENTRY_POINT_GROUP)
    except (BadZipFile, ConfigError, UnicodeError, KeyError, TypeError) as error:
        raise PluginError("无法读取插件 wheel 的元数据。") from error


def execute(args):
    if args.plugin_command == "install":
        wheel = args.wheel.resolve(strict=True)
        if not wheel.is_file() or wheel.suffix != ".whl":
            raise PluginError("安装参数应为本机可信的 .whl 文件。")
        distribution, version, expected = _wheel_plugins(wheel)
        # uv handles wheel validation and dependency resolution; sibling wheels can supply offline dependencies.
        completed = subprocess.run(["uv", "pip", "install", "--python", sys.executable,
                                    "--find-links", str(wheel.parent), str(wheel)])
        if completed.returncode:
            return completed.returncode
    catalog = PluginCatalog()
    if args.plugin_command == "install":
        output = []
        for plugin_id in expected:
            plugin = catalog.get(plugin_id)
            if not plugin or (plugin.manifest["distribution"], plugin.manifest["version"]) != (distribution, version):
                raise PluginError(f"安装后未发现预期的插件 {plugin_id}。")
            output.append(plugin.manifest)
    elif args.plugin_command == "list" and not args.workspace:
        output = [p.manifest for p in catalog.installed().values()]
    else:
        dsn = os.environ.get("ORCHPACT_DATABASE_URL") or os.environ.get("ORCHPACT_DEMO_DATABASE_URL")
        if not dsn:
            raise PluginError("请用 ORCHPACT_DATABASE_URL 指定专用工作空间数据库。")
        store = PostgresStore(dsn)
        store.install()
        plugins = WorkspacePlugins(store, catalog)
        if args.plugin_command in ("install-flow", "list-flows"):
            from .workflow_libraries import WorkflowLibraries
            registry = WorkflowLibraries(store, args.workspace)
            if args.plugin_command == "install-flow":
                from .flowfile_reader import parse, MAX_BYTES
                if args.file.suffix.lower() != ".orchflow":
                    raise PluginError("请选择 .orchflow 文件。")
                with args.file.open("rb") as stream:
                    data = stream.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise PluginError(".orchflow 文件超过 2 MiB。")
                output = registry.install(parse(data.decode("utf-8")))
            else:
                output = registry.list()
        elif args.plugin_command == "bind":
            config = {}
            if args.config:
                try:
                    config = json.loads(args.config.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, ValueError) as error:
                    raise PluginError("无法读取安装配置 JSON 文件。") from error
            output = plugins.bind(args.workspace, args.alias, args.plugin_id, configuration=config)
        elif args.plugin_command == "unbind":
            output = {"removed": plugins.unbind(args.workspace, args.alias)}
        else:
            output = plugins.describe(args.workspace, {"resources": {}})
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0
