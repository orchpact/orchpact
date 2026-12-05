"""Install the standalone sample wheel outside the project environment for integration tests."""

from contextlib import contextmanager
from importlib import invalidate_caches
import os
from pathlib import Path
import re
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory


PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def installed_word(*, version=None):
    return installed_plugin("word-export", version=version)


@contextmanager
def legacy_policy_installed():
    """Make the optional legacy policy available only to tests of historical paid effects."""
    from unittest.mock import patch
    source = PLUGINS.parent / "compat" / "legacy-metering"
    with installed_plugin("legacy-metering", source_dir=source) as site:
        path = os.pathsep.join([site, os.environ["PYTHONPATH"]]) if os.getenv("PYTHONPATH") else site
        with patch.dict(os.environ, {"PYTHONPATH": path}):
            yield


@contextmanager
def installed_plugin(plugin_id, *, version=None, source_dir=None):
    """Yield a Python import target containing a real local installation of the wheel."""
    distribution = "orchpact-" + plugin_id
    module = distribution.replace("-", "_")
    with TemporaryDirectory(prefix="orchpact-plugin-test-") as directory:
        root = Path(directory)
        wheels, site = root / "wheels", root / "site"
        if source_dir is None:
            base = Path(__file__).parent / "fixtures/plugins" if plugin_id in {"action-owner-check", "picturebook-media"} else PLUGINS
            source = base / plugin_id
        else:
            source = Path(source_dir)
        if version is not None:
            # Build a second genuine distribution to exercise an upgrade across restarts.
            source = Path(copytree(source, root / "source"))
            spec = source / "pyproject.toml"
            spec.write_text(re.sub(r'^version = "[^"]+"$', f'version = "{version}"', spec.read_text(), count=1, flags=re.M))
        env = dict(os.environ, UV_OFFLINE="1", UV_NO_PYTHON_DOWNLOADS="1", UV_CACHE_DIR=str(root / "cache"))
        for args in (
            ["uv", "build", "--no-sources", "--wheel", "--out-dir", str(wheels), str(source)],
            ["uv", "pip", "install", "--no-deps", "--python", sys.executable, "--target", str(site),
             "--no-index", "--find-links", str(wheels), distribution],
        ):
            result = subprocess.run(args, capture_output=True, text=True, env=env)
            if result.returncode:
                raise RuntimeError(f"Could not prepare {plugin_id} plugin fixture:\n{result.stderr}")

        target = str(site)
        saved = sys.modules.pop(module, None)
        sys.path.insert(0, target)
        invalidate_caches()
        try:
            yield target
        finally:
            sys.modules.pop(module, None)
            if saved is not None:
                sys.modules[module] = saved
            sys.path.remove(target)
            invalidate_caches()


def word_at(target):
    from orchpact.plugins import PluginCatalog

    provider = PluginCatalog(paths=[target]).get("word-export")
    if provider is None:
        raise AssertionError("Installed Word wheel did not publish its entry point")
    return provider
