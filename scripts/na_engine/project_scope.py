"""Keep installed commands and hooks within the project selected at setup."""

from __future__ import annotations

import json
import os
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]


def project_root() -> Path | None:
    """Unbound source checkouts keep the portable CLI. Installed packages require a binding."""
    path = PLUGIN / "project-scope.json"
    try:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            if not path.is_symlink() and not (PLUGIN / "runtime/python.exe").exists():
                return None
            raise
        root = Path(json.loads(raw)["project"])
        if not root.is_absolute() or not (root / ".na-workspace").is_file():
            raise ValueError("project marker missing")
        return root.resolve(strict=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise ValueError("Привязка к проекту отсутствует или повреждена. Повторите установку через Install.cmd.") from error


def inside(root: Path, path: str | Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return False


def require_project(explicit: str | None = None) -> Path:
    root = project_root()
    if root is None:
        from .common import resolve_root

        return resolve_root(explicit)
    if not inside(root, Path.cwd()):
        raise ValueError("Откройте выбранную при установке папку проекта.")
    requested = explicit or os.environ.get("NA_WORKSPACE")
    if requested and Path(requested).expanduser().resolve() != root:
        raise ValueError("Эта установка работает только с базой выбранного проекта.")
    return root
