"""Проверки сборки Windows без Git, сети и запуска установщика."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZipFile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
try:
    import build_windows as builder
finally:
    sys.path.pop(0)


class WindowsBuildTests(unittest.TestCase):
    def test_official_url_and_integrity_checks(self):
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("python.exe", b"fixture")
        data = stream.getvalue()
        hashes = {"python.exe": hashlib.sha256(b"fixture").hexdigest()}
        file_hash = hashlib.sha256(json.dumps(hashes).encode()).hexdigest()
        for arch, (machine, _, _) in builder.RUNTIMES.items():
            # Exercise the download path even when the checkout has both offline ZIPs.
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as clean, \
                    mock.patch.object(builder, "REPO", Path(clean)):
                fixture = (machine, hashlib.sha256(data).hexdigest(), file_hash)
                with mock.patch.dict(builder.RUNTIMES, {arch: fixture}), \
                        mock.patch.object(builder, "urlopen", return_value=io.BytesIO(data)) as download:
                    runtime = builder.embedded_python(arch, None)
                    self.assertEqual(runtime["runtime/python.exe"], b"fixture")
                    url = f"https://www.python.org/ftp/python/3.14.9/python-3.14.9-embed-{machine}.zip"
                    download.assert_called_once_with(url, timeout=90)
                    self.assertIn(url.encode(), runtime["runtime/SOURCE.txt"])
                with mock.patch.object(builder, "urlopen", return_value=io.BytesIO(data)):
                    with self.assertRaisesRegex(ValueError, "контрольная сумма"):
                        builder.embedded_python(arch, None)

    def test_both_bundled_runtimes_are_verified_offline(self):
        with mock.patch.object(builder, "urlopen", side_effect=AssertionError("offline")):
            for arch in builder.RUNTIMES:
                runtime = builder.embedded_python(arch, None)
                self.assertTrue(runtime["runtime/python.exe"].startswith(b"MZ"))
                self.assertIn("runtime/LICENSE.txt", runtime)

    def test_untrusted_offline_runtime_does_not_overwrite_previous_build(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.zip"
            output = Path(temp) / "windows.zip"
            output.write_bytes(b"previous")
            with ZipFile(source, "w") as archive:
                archive.writestr("x64/plugin/runtime/python.exe", b"wrong runtime")
            with self.assertRaisesRegex(ValueError, "подтвердить файлы CPython"):
                builder.build(REPO, source, output)
            self.assertEqual(output.read_bytes(), b"previous")

    def test_both_platforms_reproduce_current_sources_and_manifest(self):
        def runtime(arch, source):
            return {"runtime/python.exe": arch.encode()}

        with tempfile.TemporaryDirectory() as temp, mock.patch.object(builder, "embedded_python", runtime):
            output = Path(temp) / "Сборка Windows.zip"
            builder.build(REPO, out=output)
            digest = hashlib.sha256(output.read_bytes()).hexdigest()
            builder.build(REPO, out=output)
            self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), digest)
            with ZipFile(output) as archive:
                self.assertIn(b'if "%~1"=="" goto paste\r\n', archive.read("Install-by-path.cmd"))
                self.assertIn(b'if "%~1"=="" goto picker\r\n', archive.read("Install.cmd"))
                for arch in ("x64", "arm64"):
                    prefix = f"{arch}/plugin/"
                    manifest = json.loads(archive.read(prefix + "BUILD-MANIFEST.json"))
                    names = {name.removeprefix(prefix) for name in archive.namelist() if name.startswith(prefix)}
                    self.assertEqual(names, set(manifest["files"]) | {"BUILD-MANIFEST.json"})
                    self.assertNotIn("project-scope.json", names)
                    self.assertEqual(archive.read(prefix + "runtime/python.exe"), arch.encode())
                    self.assertEqual(archive.read(prefix + "scripts/na_engine/cli_drafts.py"),
                                     (REPO / "scripts/na_engine/cli_drafts.py").read_bytes().replace(b"\r\n", b"\n"))
                    for name, hashes in manifest["files"].items():
                        self.assertEqual(hashlib.sha256(archive.read(prefix + name)).hexdigest(), hashes["sha256"])
                    hooks = json.loads(archive.read(prefix + "hooks/codex.json"))["hooks"]
                    for event, script in (("PreToolUse", "guard_writes.py"), ("SessionStart", "check_initial_setup.py")):
                        command = hooks[event][0]["hooks"][0]["commandWindows"]
                        self.assertIn("runtime/python.exe", command)
                        self.assertIn(f"hooks/{script}", command)


if __name__ == "__main__":
    unittest.main()
