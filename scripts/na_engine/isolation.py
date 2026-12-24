"""Read-only checks of a bound Windows project's plugin and context settings."""

from __future__ import annotations

import json
import os
from pathlib import Path


def _settings(path: Path) -> dict:
    import tomllib  # Only bound Windows packages need this. They include Python 3.14.

    try:
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


def check_isolation(plugin: Path, root: Path) -> dict | None:
    """Inspect local configuration, never infer actual host activation from a cache."""
    if not (plugin / "runtime/python.exe").is_file():
        return None
    issues = []
    try:
        scope = json.loads((plugin / "project-scope.json").read_bytes())
        own = scope["plugin_id"]
        tools = set(scope["file_tools"])
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        user = _settings(home / "config.toml")
        local = _settings(root / ".codex/config.toml")
        plugins = local.get("plugins", {})
        if plugins.get(own, {}).get("enabled") is not True:
            issues.append("плагин переговоров не включён в настройках папки")
        if plugins.get("_default", {}).get("enabled") is not False:
            issues.append("нет ограничения для новых плагинов")
        inherited = user.get("plugins", {})
        foreign = (set(inherited) | set(plugins)) - tools - {own, "_default"}
        conflicts = sum(plugins.get(key, {}).get("enabled", inherited.get(key, {}).get("enabled")) is True
                        for key in foreign)
        if conflicts:
            issues.append(f"в настройках разрешены посторонние плагины ({conflicts})")
        if any(local.get("memories", {}).get(key) is not False
               for key in ("use_memories", "generate_memories")):
            issues.append("в настройках проекта не отключена общая память Codex")

        expected = (plugin / "templates/project-rules.md").read_text(encoding="utf-8").strip()
        for name in ("AGENTS.override.md", "AGENTS.md"):
            path = root / name
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("redirected rules")
            if path.is_file() and (text := path.read_text(encoding="utf-8-sig").strip()):
                if text.count(expected) != 1:
                    issues.append(f"проверьте правила в {name}")
                break
        else:
            issues.append("нет правил проекта")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, RuntimeError):
        issues.append("не удалось прочитать настройки изоляции")

    if issues:
        return {"state": "warning", "issues": issues,
                "message": "Проверьте изоляцию проекта. " + ". ".join(s[:1].upper() + s[1:] for s in issues)
                + ". Повторите установку в ту же папку и начните новый чат."}
    return {"state": "ok", "issues": [],
            "message": "Настройки изоляции проекта проверены по файлам. Фактическую загрузку проверяйте в новом чате."}
