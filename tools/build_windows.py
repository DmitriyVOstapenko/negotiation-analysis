#!/usr/bin/env python3
"""Собрать установщик Windows x64 и ARM64 из текущих исходников без Git.

    python tools/build_windows.py
    python tools/build_windows.py --runtime-source путь-к-предыдущему-windows.zip

По умолчанию используются копии CPython из vendor. Если их нет, загрузка идёт с python.org.
Можно указать каталог с двумя официальными ZIP от python.org.
При повторном использовании комплекта читаются только файлы CPython.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

# Embedded CPython in isolated mode does not add the script folder to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_manifest import fingerprint
from secret_scan import scan

REPO = Path(__file__).resolve().parents[1]
PYTHON = "3.14.9"
# Архитектура python.org, SHA-256 исходного ZIP, SHA-256 списка имён и хешей
# его распакованных файлов. Второй хеш позволяет проверить автономную сборку.
RUNTIMES = {
    "x64": ("amd64", "3c01d7cfc666f746a6f064f60fb2156ab0ec464d3d738ab796371a46a9bb24a2",
            "b1ad0b81cf9984a3bdd1b01cea0baad91f179c39ad9c2dbd65055b09e09b0f7e"),
    "arm64": ("arm64", "a8212664f7622ebc0cb0f9a42d7beee36cebedab97ff47c6bba668cfd85b676d",
              "89a6d4093b75d13c7a2608bef3496d68b68d733a5d03ae4b31d0af69e9889c49"),
}
REQUIRED = (
    ".codex-plugin/plugin.json", ".claude-plugin/plugin.json", "LICENSE", "LICENSE-CONTENT.md",
    "README.md", "CHANGELOG.md", "NOTICE.md", "hooks/codex.json", "hooks/guard_writes.py",
    "hooks/check_initial_setup.py", "scripts/na.py", "scripts/na_engine/project_scope.py",
    "scripts/na_engine/cli_drafts.py", "skills/negociar-ru/data/casos.json",
)
# Не обходить весь проект: рядом с исходниками могут находиться личные базы и сборки.
SOURCES = (
    "agents/*.md", "core/**/*.json", "core/**/*.yaml", "docs/*.md", "docs/*.json",
    "hooks/*.py", "hooks/*.sh", "hooks/*.json", "licenses/**/*", "profiles/base/*.yaml",
    "profiles/examples/*/*.yaml", "scripts/*.py", "scripts/na_engine/*.py", "skills/*/*.md",
    "skills/*/references/*.md", "skills/*/scripts/*.py", "skills/*/data/canon/*.md",
    "templates/**/*.json", "templates/**/*.md", "templates/**/*.yaml",
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def embedded_python(arch: str, source: Path | None) -> dict[str, bytes]:
    machine, archive_hash, files_hash = RUNTIMES[arch]
    filename = f"python-{PYTHON}-embed-{machine}.zip"
    url = f"https://www.python.org/ftp/python/{PYTHON}/{filename}"
    bundled = REPO / "vendor" / f"cpython-{PYTHON}" / f"{arch}.zip"
    if source is None and bundled.is_file():
        with ZipFile(bundled) as archive:
            files = {item.filename: archive.read(item) for item in archive.infolist() if not item.is_dir()}
        files.pop("SOURCE.txt", None)
    elif source is None or source.is_dir():
        if source is None:
            with urlopen(url, timeout=90) as response:
                data = response.read()
        else:
            data = (source / filename).read_bytes()
        if sha(data) != archive_hash:
            raise ValueError(f"Не совпала контрольная сумма {filename}")
        with ZipFile(io.BytesIO(data)) as archive:
            files = {item.filename: archive.read(item) for item in archive.infolist() if not item.is_dir()}
    else:
        with ZipFile(source) as archive:
            prefix = f"{arch}/plugin/runtime/"
            if prefix + "python.exe" not in archive.namelist():
                prefix = f"{arch}/plugins/negotiation-analysis/runtime/"
            files = {item.filename.removeprefix(prefix): archive.read(item) for item in archive.infolist()
                     if item.filename.startswith(prefix) and not item.is_dir()}
            files.pop("SOURCE.txt", None)
    hashes = {name: sha(content) for name, content in files.items()}
    if sha(json.dumps(hashes, sort_keys=True).encode()) != files_hash:
        raise ValueError(f"Не удалось подтвердить файлы CPython {PYTHON} для {arch}")
    files["SOURCE.txt"] = (
        f"CPython {PYTHON} Windows embeddable package ({machine})\n"
        f"https://www.python.org/downloads/release/python-{PYTHON.replace('.', '')}/\n"
        f"{url}\nSHA-256: {archive_hash}\n"
        "The embedded distribution is included unmodified. See LICENSE.txt.\n"
    ).encode()
    return {f"runtime/{name}": content for name, content in files.items()}


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def windows_hooks(files: dict[str, bytes]) -> bytes:
    config = json.loads(files["hooks/codex.json"])
    for event in ("PreToolUse", "SessionStart"):
        for group in config["hooks"][event]:
            for hook in group["hooks"]:
                match = re.search(r"\$\{PLUGIN_ROOT\}/(hooks/[a-zA-Z0-9_]+\.py)", hook["command"])
                if not match or match[1] not in files:
                    raise ValueError(f"Не найден скрипт обработчика {event}")
                hook["commandWindows"] = (
                    'powershell.exe -NoLogo -NoProfile -NonInteractive -Command "& '
                    "(Join-Path ([Environment]::GetEnvironmentVariable('PLUGIN_ROOT')) 'runtime/python.exe') "
                    f"-B -X utf8 (Join-Path ([Environment]::GetEnvironmentVariable('PLUGIN_ROOT')) '{match[1]}')\""
                )
    return json_bytes(config)


def read_source(root: Path, name: str) -> bytes:
    path = root / name
    if not path.resolve().is_relative_to(root.resolve()) or scan(path):
        raise ValueError(f"Проверьте путь и отсутствие секретов в {name}")
    data = path.read_bytes()
    if name.endswith("UPSTREAM-LICENSE-ORIGINAL"):
        return data
    return data.replace(b"\r\n", b"\n")


def plugin_sources(repo: Path) -> dict[str, bytes]:
    names = set(REQUIRED)
    for pattern in SOURCES:
        names.update(p.relative_to(repo).as_posix() for p in repo.glob(pattern) if p.is_file())
    files = {name: read_source(repo, name) for name in sorted(names)}
    files["hooks/codex.json"] = windows_hooks(files)
    return files


def installer_sources(repo: Path) -> dict[str, bytes]:
    root = repo / "tools/windows"
    files = {name: read_source(root, name) for name in ("install.py", "START.md", "Install.cmd")}
    picker = b'if "%~1"=="" goto picker'
    launcher = files["Install.cmd"].replace(b"\n", b"\r\n")
    if launcher.count(picker) != 1:
        raise ValueError("В Install.cmd отсутствует однозначный выбор режима установки")
    files["Install.cmd"] = launcher
    files["Install-by-path.cmd"] = launcher.replace(picker, b'if "%~1"=="" goto paste')
    return files


def write_files(archive: ZipFile, prefix: str, files: dict[str, bytes]) -> None:
    for name, data in sorted(files.items()):
        # Не включать время локальной сборки, имена пользователей и атрибуты хоста.
        entry = ZipInfo(prefix + name)
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=6)


def build(repo: Path, runtime_source: Path | None = None, out: Path | None = None) -> Path:
    files = plugin_sources(repo)
    installer = installer_sources(repo)
    codex = json.loads(files[".codex-plugin/plugin.json"])
    claude = json.loads(files[".claude-plugin/plugin.json"])
    name, version = codex["name"], codex["version"]
    if (name, version) != (claude["name"], claude["version"]):
        raise ValueError("Манифесты Codex и Claude расходятся")
    output = out or repo / "dist" / f"{name}-{version}-windows.zip"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="na-build-") as temp:
        candidate = Path(temp) / output.name
        with ZipFile(candidate, "w") as archive:
            write_files(archive, "", installer)
            for arch in RUNTIMES:
                payload = files | embedded_python(arch, runtime_source)
                hashes = {key: fingerprint(key, data) for key, data in sorted(payload.items())}
                payload["BUILD-MANIFEST.json"] = json_bytes({"name": name, "version": version, "files": hashes})
                write_files(archive, f"{arch}/plugin/", payload)
        with ZipFile(candidate) as archive:
            if bad := archive.testzip():
                raise ValueError(f"Повреждён файл в ZIP: {bad}")
        candidate.replace(output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime-source", type=Path, help="Готовый комплект Windows или каталог с ZIP Python")
    parser.add_argument("--out", type=Path, help="Путь к ZIP, по умолчанию в dist/")
    args = parser.parse_args()
    try:
        output = build(REPO, args.runtime_source, args.out)
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        print(f"Сборка не завершена: {error}", file=sys.stderr)
        return 1
    print(f"{output}\nSHA-256: {sha(output.read_bytes())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
