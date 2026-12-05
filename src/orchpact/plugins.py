"""SDK and discovery of trusted, host-installed workflow plugins."""

from base64 import urlsafe_b64encode
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
import csv
from dataclasses import dataclass, field, replace
from functools import lru_cache
from hashlib import file_digest, sha256
from importlib import invalidate_caches, metadata
import io
import json
from os import fstat
from pathlib import Path
import re
import sys
from threading import RLock
from weakref import WeakKeyDictionary

from .bindings import OfflineBinding
from .schema import IDENT, MEDIA_TYPE, NAME, PATH, PINNED, TEXT_MODEL_INTERFACE, _Declarations, named, string, strings


ENTRY_POINT_GROUP = "orchpact.plugins"


class PluginError(ValueError):
    """The installed package cannot supply a usable V1 capability."""


@dataclass(frozen=True, kw_only=True)
class Plugin:
    """Return this descriptor from a zero-argument entry-point factory.

    replay_safe handlers are local, deterministic and safe to repeat after rollback.
    provider_receipt model handlers run only through the durable dispatch boundary.
    present(candidate) may describe the saved output.
    """

    name: str
    interface: str
    inputs: dict
    output: str
    types: dict
    effects: tuple[str, ...] | list[str]
    usage: str
    invoke: Callable
    present: Callable | None = None
    api_version: int = 1
    install_inputs: dict = field(default_factory=dict)
    recovery: str = "replay_safe"
    configure: Callable | None = None
    receive_task: Callable | None = None


@dataclass(frozen=True)
class InstalledPlugin:
    manifest: dict
    binding: OfflineBinding
    present: Callable | None
    configure: Callable | None = None
    configuration_revision: str | None = None
    configuration: dict = field(default_factory=dict, repr=False)

    def with_configuration(self, configuration):
        contract = self.manifest.get("install_inputs", {})
        if not isinstance(configuration, dict):
            raise PluginError("插件安装配置必须是对象。")
        unknown = sorted(configuration.keys() - contract.keys())
        if unknown:
            raise PluginError("未声明的安装字段：" + "、".join(unknown))
        values = {}
        for name, spec in contract.items():
            if name not in configuration and "default" not in spec:
                if spec["required"]:
                    raise PluginError(f"缺少必填安装字段 {name}。")
                continue
            value = configuration.get(name, spec.get("default"))
            _check_install_value(name, spec, value)
            values[name] = value
        if self.configure is None:
            return self
        try:
            handler = self.configure(deepcopy(values))
        except ValueError as error:
            raise PluginError(str(error)) from error
        if not callable(handler):
            raise PluginError("配置后的插件处理器不可调用。")
        raw = json.dumps(values, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        revision = sha256(raw.encode()).hexdigest()
        binding = replace(self.binding, implementation_id=f"{self.binding.implementation_id}/config:{revision}",
                          handler=handler)
        return replace(self, binding=binding, configuration_revision=revision, configuration=deepcopy(values))


def _check_install_value(name, spec, value):
    if spec["type"] == "file":
        # Use exactly the workflow runtime's MIME, base64 and decoded-size checks.
        from .machine import _file_bytes
        try:
            _file_bytes(value, spec["media_type"])
        except ValueError as error:
            raise PluginError(f"安装字段 {name}: {error}") from error
    elif not isinstance(value, str) or (spec["type"] == "nonempty_text" and not value.strip()):
        raise PluginError(f"安装字段 {name} 应为有效文本。")
    elif "choices" in spec and value not in spec["choices"]:
        raise PluginError(f"安装字段 {name} 超出允许选项。")


def _install_contract(plugin):
    if not isinstance(plugin.install_inputs, dict):
        raise PluginError("Invalid install_inputs descriptor.")
    if plugin.configure is not None and not callable(plugin.configure):
        raise PluginError("Invalid configuration factory.")
    if plugin.install_inputs and plugin.configure is None:
        raise PluginError("Configurable plugins must provide a configuration factory.")
    fields = {}
    for name, spec, path in named(plugin.install_inputs, "plugin.install_inputs"):
        if name in plugin.inputs:
            raise PluginError(f"{path}: installation fields cannot be runtime ports")
        if not isinstance(spec, dict) or not {"type", "label", "required"} <= spec.keys():
            raise PluginError(f"{path}: expected type, label and required")
        kind = spec["type"]
        if kind not in ("text", "nonempty_text", "file") or type(spec["required"]) is not bool:
            raise PluginError(f"{path}: invalid type or required flag")
        string(spec["label"], path + ".label")
        allowed = {"type", "label", "required"}
        if kind == "file":
            string(spec.get("media_type"), path + ".media_type", MEDIA_TYPE)
            allowed.add("media_type")
        else:
            allowed.update(("default", "choices"))
            if "choices" in spec:
                strings(spec["choices"], path + ".choices", nonempty=True)
            if "default" in spec:
                _check_install_value(name, spec, spec["default"])
        if spec.keys() - allowed:
            raise PluginError(f"{path}: unknown installation descriptor fields")
        fields[name] = deepcopy(spec)
    return fields


def _contract(plugin):
    if not isinstance(plugin, Plugin) or type(plugin.api_version) is not int or plugin.api_version != 1:
        raise PluginError("Unsupported plugin SDK version or entry-point descriptor.")
    if not callable(plugin.invoke) or (plugin.present is not None and not callable(plugin.present)):
        raise PluginError("Invalid plugin handler.")
    if plugin.interface == "human.task.open@1" and not callable(plugin.receive_task):
        raise PluginError("A human task channel must implement receive_task.")
    if plugin.interface != "human.task.open@1" and plugin.receive_task is not None:
        raise PluginError("receive_task belongs to a human task channel.")
    # Share the compiler's nominal type and media rules. Plugins can only export
    # data; candidates, events, revision handles and acceptances belong to the host.
    types = _Declarations({"types": plugin.types})
    types.types()
    if types.candidates:
        raise PluginError("Plugin signatures may only declare data types.")
    string(plugin.name, "plugin.name")
    string(plugin.interface, "plugin.interface", PINNED)
    expected_recovery = "provider_receipt" if plugin.interface == TEXT_MODEL_INTERFACE else "replay_safe"
    if plugin.recovery != expected_recovery:
        raise PluginError(f"{plugin.interface}: supported recovery declaration is {expected_recovery!r}.")
    string(plugin.usage, "plugin.usage", IDENT)
    for _, kind, location in named(plugin.inputs, "plugin.inputs"):
        types.data_type(kind, location)
    types.data_type(plugin.output, "plugin.output")
    raw_effects = list(plugin.effects) if isinstance(plugin.effects, tuple) else plugin.effects
    effects = strings(raw_effects, "plugin.effects", pattern=PATH, nonempty=True)
    if not any(effect.startswith("plugin.") for effect in effects):
        raise PluginError("Plugins must declare a plugin.<capability> effect.")
    if types.contains_file(plugin.output) and "artifact.create" not in effects:
        raise PluginError("File-producing plugins must declare artifact.create.")
    used_types = {}
    pending = [*plugin.inputs.values(), plugin.output]
    while pending:
        kind = pending.pop()
        if kind in plugin.types and kind not in used_types:
            definition = plugin.types[kind]
            used_types[kind] = deepcopy(definition)
            pending.extend(definition.get("record", {}).values())
            if "list" in definition:
                pending.append(definition["list"])
    return {
        "name": plugin.name, "interface": plugin.interface, "inputs": dict(plugin.inputs),
        "install_inputs": _install_contract(plugin),
        "recovery": plugin.recovery,
        "output": plugin.output, "types": used_types, "effects": sorted(effects), "usage": plugin.usage,
    }


def compatible(manifest, resource, types):
    """Check an installed provider against a compiled resource's types and effect ceiling."""
    return (
        resource.get("kind") == "plugin"
        and manifest["interface"] == resource.get("interface")
        and manifest["usage"] == resource.get("usage")
        and (manifest["interface"] == "model.text.generate@1"
             or all(manifest[key] == resource.get(key) for key in ("inputs", "output")))
        and set(manifest["effects"]) <= set(resource.get("effects", ()))
        and all(types.get(name) == definition for name, definition in manifest["types"].items())
    )


def _file_state(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=1024)
def _file_hash(path, state):
    # Cache verified file reads across catalog lookups. An edit, replacement or
    # timestamp restoration changes the inode or its nanosecond change time.
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").digest()
        if _file_state(fstat(stream.fileno())) != state:
            raise PluginError(f"Plugin file changed during verification: {path.name}.")
    return "sha256=" + urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _payload_stamp(dist):
    """Verify installed bytes against wheel RECORD and fingerprint the payload."""
    record = dist.read_text("RECORD")
    if not record:
        raise PluginError("Install plugins from wheels with a hashed RECORD.")
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    if direct.get("dir_info", {}).get("editable"):
        raise PluginError("Install a plugin wheel to pin its executable contents.")
    entries = {}
    for path, digest, size in csv.reader(io.StringIO(record)):
        parts = Path(path).parts
        if any(p.endswith(".dist-info") for p in parts):
            continue
        if not digest and "__pycache__" in parts and path.endswith(".pyc"):
            continue  # Installers may record generated interpreter caches without a hash.
        if not digest.startswith("sha256=") or path in entries:
            raise PluginError(f"Expected a unique SHA-256 RECORD entry for {path}.")
        payload = Path(dist.locate_file(path))
        stat = payload.stat()
        if (size and size != str(stat.st_size)) or _file_hash(payload, _file_state(stat)) != digest:
            raise PluginError(f"Installed plugin file does not match its RECORD: {path}.")
        entries[path] = digest
    if not entries:
        raise PluginError("Plugin distribution has no hashed payload.")
    fingerprint = sha256(json.dumps(sorted(entries.items()), separators=(",", ":")).encode()).hexdigest()
    return fingerprint, entries.keys()


# Installing a new distribution is visible immediately. If pip replaces an imported
# plugin in place, Python retains its old modules. Never issue a new identity for
# such a callable. A fresh host process can resolve the new wheel unambiguously.
_load_lock = RLock()
_loaded_modules = WeakKeyDictionary()


def _resolve(ep):
    if not re.fullmatch(NAME, ep.name):
        raise PluginError(f"Invalid plugin ID {ep.name!r}.")
    try:
        dist = ep.dist
        package = re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower()
        version = dist.version
        if not package or not version:
            raise PluginError("Missing distribution identity.")
        fingerprint, payload_files = _payload_stamp(dist)
        origin = (package, version, fingerprint)
        with _load_lock:
            known_code = False
            for loaded, (name, module, previous) in _loaded_modules.items():
                if (name == package or module == ep.module) and sys.modules.get(module) is loaded:
                    if previous != origin:
                        raise PluginError(f"{ep.name}: installed code has changed. Restart the host to load the new version.")
                    if module == ep.module:
                        known_code = True
            if ep.module in sys.modules and not known_code:
                raise PluginError(f"{ep.name}: plugin module was imported outside discovery. Restart the host to verify its version.")
            factory = ep.load()
            module = sys.modules[ep.module]
            source = Path(module.__file__).resolve().relative_to(Path(dist.locate_file("")).resolve())
            if source.as_posix() not in payload_files:
                raise PluginError(f"{ep.name}: entry point does not belong to this wheel's payload.")
            _loaded_modules[module] = (package, ep.module, origin)
            plugin = factory()
            manifest = _contract(plugin)
        manifest.update(id=ep.name, version=version, distribution=package)
        identity = f"{package}=={version}/{ep.name}:{ep.value}#{fingerprint}"
        binding = OfflineBinding(plugin.interface, identity, plugin.invoke, receive_task=plugin.receive_task)
        return InstalledPlugin(manifest, binding, plugin.present, plugin.configure)
    except PluginError:
        raise
    except Exception as error:
        raise PluginError(f"{ep.name}: unable to load plugin ({error}).") from error


class PluginCatalog:
    """Discover distributions in this interpreter. Paths can restrict distribution search."""

    def __init__(self, paths=None):
        self.paths = None if paths is None else tuple(map(str, paths))

    def _entries(self):
        invalidate_caches()
        paths = sys.path if self.paths is None else self.paths
        search = list(dict.fromkeys(str(Path(p).resolve()) for p in paths if isinstance(p, (str, Path))))
        found = defaultdict(list)
        # metadata.entry_points() silently deduplicates distributions by name;
        # distinct providers must never win an interface by installation order.
        for dist in metadata.distributions(path=search):
            try:
                providers = dist.entry_points.select(group=ENTRY_POINT_GROUP)
            except (OSError, ValueError):
                # An unrelated distribution with unreadable metadata has no usable providers.
                continue
            for ep in providers:
                found[ep.name].append(ep)
        return found

    @staticmethod
    def _select(plugin_id, entries):
        if not entries:
            return None
        if len(entries) != 1:
            raise PluginError(f"Ambiguous installed plugin ID {plugin_id!r}.")
        return _resolve(entries[0])

    def get(self, plugin_id):
        """Resolve only the requested provider. Missing IDs do not import any plugins."""
        return self._select(plugin_id, self._entries().get(plugin_id, ()))

    def installed(self):
        """Return the usable installations; get(id) exposes resolution errors to the operator."""
        result = {}
        for plugin_id, entries in self._entries().items():
            try:
                result[plugin_id] = self._select(plugin_id, entries)
            except PluginError:
                continue
        return result
