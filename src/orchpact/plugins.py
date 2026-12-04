"""SDK and discovery of trusted, host-installed offline workflow plugins."""

from base64 import urlsafe_b64encode
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
import csv
from dataclasses import dataclass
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
from .schema import IDENT, NAME, PATH, PINNED, _Declarations, named, string, strings


ENTRY_POINT_GROUP = "orchpact.plugins"


class PluginError(ValueError):
    """The installed package cannot supply a usable V1 offline capability."""


@dataclass(frozen=True, kw_only=True)
class Plugin:
    """Return this descriptor from a zero-argument entry-point factory.

    invoke(prompt=..., args=...) must be a deterministic, local function that is
    safe to repeat after rollback. present(candidate) may describe the saved output.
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


@dataclass(frozen=True)
class InstalledPlugin:
    manifest: dict
    binding: OfflineBinding
    present: Callable | None


def _contract(plugin):
    if not isinstance(plugin, Plugin) or type(plugin.api_version) is not int or plugin.api_version != 1:
        raise PluginError("Unsupported plugin SDK version or entry-point descriptor.")
    if not callable(plugin.invoke) or (plugin.present is not None and not callable(plugin.present)):
        raise PluginError("Invalid plugin handler.")
    # Share the compiler's nominal type and media rules. Plugins can only export
    # data; candidates, events, revision handles and acceptances belong to the host.
    types = _Declarations({"types": plugin.types})
    types.types()
    if types.candidates:
        raise PluginError("Plugin signatures may only declare data types.")
    string(plugin.name, "plugin.name")
    string(plugin.interface, "plugin.interface", PINNED)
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
    return {
        "name": plugin.name, "interface": plugin.interface, "inputs": dict(plugin.inputs),
        "output": plugin.output, "types": used_types, "effects": sorted(effects), "usage": plugin.usage,
    }


def compatible(manifest, resource, types):
    """Check an installed provider against a compiled resource's types and effect ceiling."""
    return (
        resource.get("kind") == "plugin"
        and all(manifest[key] == resource.get(key) for key in ("interface", "inputs", "output", "usage"))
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
        return InstalledPlugin(manifest, OfflineBinding(plugin.interface, identity, plugin.invoke), plugin.present)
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
