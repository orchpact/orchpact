"""Resolve the optional browser distribution only when an HTML/asset route is visited."""

import os
from importlib.resources import files
from pathlib import Path

from .app_http import RequestError


def assets(server):
    directory = getattr(server, "frontend_dir", None) or os.getenv("ORCHPACT_FRONTEND_DIR")
    if directory:
        root = Path(directory)
        if root.is_absolute() and root.is_dir():
            return root
        raise RequestError(503, "前端资源路径不可用。")
    try:
        return files("orchpact_frontend").joinpath("assets")
    except ModuleNotFoundError as exc:
        raise RequestError(503, "尚未安装 orchpact-frontend。API 客户端可通过 /api/session 建立会话。") from exc
