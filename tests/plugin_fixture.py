"""Install the standalone sample wheel outside the project environment for integration tests."""

from contextlib import contextmanager
from importlib import invalidate_caches
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory


PLUGINS = Path(__file__).resolve().parents[1] / "plugins"


def installed_word(*, version=None):
    return installed_plugin("word-export", version=version)


@contextmanager
def installed_plugin(plugin_id, *, version=None, source_dir=None):
    """Yield a Python import target containing a real local installation of the wheel."""
    distribution = "orchpact-" + plugin_id
    module = distribution.replace("-", "_")
    with TemporaryDirectory(prefix="orchpact-plugin-test-") as directory:
        root = Path(directory)
        wheels, site = root / "wheels", root / "site"
        source = Path(source_dir) if source_dir is not None else PLUGINS / plugin_id
        if version is not None:
            # Build a second genuine distribution to exercise an upgrade across restarts.
            source = Path(copytree(source, root / "source"))
            spec = source / "pyproject.toml"
            spec.write_text(spec.read_text().replace('version = "1.0.0"', f'version = "{version}"'))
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
