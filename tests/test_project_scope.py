"""Проверка привязки, первого запуска и черновиков в изолированной копии плагина."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
SEARCH = "skills/negociar-ru/scripts/buscar.py"


class ProjectScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="na-scope-")
        self.addCleanup(temp.cleanup)
        area = Path(temp.name).resolve()
        self.plugin = area / "plugin"
        self.root = area / "Первый проект"
        self.other = area / "Первый проект 2"
        for project in (self.root, self.other):
            project.mkdir()
            (project / ".na-workspace").touch()
        self.child = self.root / "Встречи"
        self.child.mkdir()
        for folder in ("scripts", "hooks", "core", ".codex-plugin", ".claude-plugin"):
            shutil.copytree(REPO / folder, self.plugin / folder, ignore=shutil.ignore_patterns("__pycache__"))
        (self.plugin / SEARCH).parent.mkdir(parents=True)
        shutil.copyfile(REPO / SEARCH, self.plugin / SEARCH)
        data = self.plugin / "skills/negociar-ru/data"
        data.mkdir()
        (data / "casos.json").write_text('[{"title":"Учебный случай"}]', encoding="utf-8")
        self.scope = self.plugin / "project-scope.json"
        version = json.loads((self.plugin / ".codex-plugin/plugin.json").read_bytes())["version"]
        self.scope.write_text(json.dumps({"project": str(self.root), "version": version, "manifest": "0" * 64}),
                              encoding="utf-8")

    def invoke(self, script, *args, cwd=None, event=None, expected=0, workspace=None):
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
               "PLUGIN_ROOT": str(self.plugin), "CLAUDE_PLUGIN_ROOT": str(self.plugin)}
        env.pop("NA_WORKSPACE", None)
        if workspace is not None:
            env["NA_WORKSPACE"] = str(workspace)
        proc = subprocess.run([sys.executable, "-B", str(self.plugin / script), *map(str, args)],
                              input=json.dumps(event) if event is not None else "", cwd=cwd or self.root,
                              env=env, capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        return proc.stdout.strip()

    def cli(self, *args, **kwargs):
        return json.loads(self.invoke("scripts/na.py", "--json", *args, **kwargs))

    def startup(self, cwd, source="startup"):
        event = {"hook_event_name": "SessionStart", "source": source, "cwd": str(cwd)}
        raw = self.invoke("hooks/check_initial_setup.py", cwd=cwd, event=event)
        if not raw:
            return ""
        output = json.loads(raw)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "SessionStart")
        return output["additionalContext"]

    def guard(self, cwd, target):
        event = {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": str(cwd),
                 "tool_input": {"file_path": str(target / "knowledge/people/check.md"), "content": "x"}}
        raw = self.invoke("hooks/guard_writes.py", cwd=cwd, event=event)
        return json.loads(raw)["hookSpecificOutput"]["permissionDecision"] if raw else None

    def test_bound_cli_and_search_require_the_selected_project(self):
        self.assertEqual(Path(self.cli("status", cwd=self.child)["root"]), self.root)
        self.assertIn("error", self.cli("status", cwd=self.other, expected=2))
        self.assertIn("error", self.cli("--root", self.other, "status", expected=2))
        self.assertIn("error", self.cli("status", workspace=self.other, expected=2))
        self.assertIn("Учебный случай", self.invoke(SEARCH, "--show", "1", cwd=self.child))
        self.invoke(SEARCH, "--show", "1", cwd=self.other, expected=2)
        self.assertEqual(list(self.other.iterdir()), [self.other / ".na-workspace"])

    def test_invalid_binding_does_not_fall_back_to_another_workspace(self):
        marker = self.root / ".na-workspace"
        marker.unlink()
        self.assertIn("error", self.cli("status", expected=2))
        self.assertFalse(self.startup(self.root))
        self.assertFalse(marker.exists())
        marker.touch()
        self.scope.write_text("{", encoding="utf-8")
        self.assertIn("error", self.cli("status", expected=2))
        self.assertFalse(self.startup(self.root))
        self.scope.unlink()
        (self.plugin / "runtime").mkdir()
        (self.plugin / "runtime/python.exe").touch()
        self.assertIn("error", self.cli("status", expected=2))
        self.assertFalse(self.startup(self.root))

    def test_guard_is_scoped_and_unbound_development_still_works(self):
        self.assertEqual(self.guard(self.root, self.root), "deny")
        self.assertIsNone(self.guard(self.root, self.other))
        self.assertIsNone(self.guard(self.other, self.other))
        self.scope.unlink()
        self.assertEqual(Path(self.cli("--root", self.other, "status")["root"]), self.other)
        self.assertEqual(self.guard(self.other, self.other), "deny")
        self.assertFalse(self.startup(self.other))

    def test_startup_only_prompts_for_missing_profile_parts(self):
        hooks = json.loads((self.plugin / "hooks/codex.json").read_bytes())["hooks"]
        group, = hooks["SessionStart"]
        self.assertEqual(group["matcher"], "^startup$")
        for platform in ("command", "commandWindows"):
            self.assertIn("check_initial_setup.py", group["hooks"][0][platform])
        self.assertIn("роль и приоритеты", self.startup(self.child))
        self.assertFalse(self.startup(self.root, "resume"))
        self.assertFalse(self.startup(self.other))
        profile = self.root / "profile"
        self.assertFalse(profile.exists())
        profile.mkdir()
        shutil.copyfile(REPO / "profiles/base/role.yaml", profile / "role.yaml")
        (profile / "policy.yaml").write_text("", encoding="utf-8")
        message = self.startup(self.root)
        self.assertNotIn("роль и приоритеты", message)
        self.assertIn("правила конфиденциальности", message)
        for kind in ("organization", "policy"):
            shutil.copyfile(REPO / f"profiles/base/{kind}.yaml", profile / f"{kind}.yaml")
        self.assertFalse(self.startup(self.root))

    @unittest.skipIf(sys.version_info < (3, 11), 'Windows runtime uses tomllib')
    def test_installed_project_checks_isolation_without_editing_settings_or_leaking_rules(self):
        home = self.root.parent / 'Test home'
        home.mkdir()
        user = home / 'config.toml'
        local = self.root / '.codex/config.toml'
        local.parent.mkdir()
        (self.plugin / 'runtime').mkdir()
        (self.plugin / 'runtime/python.exe').touch()
        (self.plugin / 'templates').mkdir()
        rules = REPO / 'templates/project-rules.md'
        shutil.copyfile(rules, self.plugin / 'templates/project-rules.md')
        shutil.copyfile(rules, self.root / 'AGENTS.md')
        shutil.copytree(REPO / 'profiles/base', self.root / 'profile')
        scope = json.loads(self.scope.read_bytes())
        scope.update(plugin_id='negotiation-analysis@na-test', file_tools=['pdf@openai-primary-runtime'])
        self.scope.write_text(json.dumps(scope), encoding='utf-8')
        user.write_text('[plugins."adviser@market"]\nenabled = true\n'
                        '[plugins."pdf@openai-primary-runtime"]\nenabled = true\n', encoding='utf-8')
        config = ('[plugins._default]\nenabled = false\n'
                  '[plugins."negotiation-analysis@na-test"]\nenabled = true\n'
                  '[plugins."adviser@market"]\nenabled = false\n'
                  '[memories]\nuse_memories = false\ngenerate_memories = false\n')
        local.write_text(config, encoding='utf-8')
        with mock.patch.dict(os.environ, {'CODEX_HOME': str(home)}):
            healthy = self.startup(self.root)
            self.assertIn('negotiation-system', healthy)
            self.assertNotIn('Проверьте изоляцию', healthy)
            self.assertNotIn('начальные настройки', healthy)
            self.assertFalse(self.startup(self.other))
            self.assertFalse(self.startup(self.root, 'resume'))
            self.assertEqual(self.cli('doctor', '--host', 'codex')['checks']['isolation']['state'], 'ok')

            with user.open('a', encoding='utf-8') as f:
                f.write('[plugins."new-assistant@market"]\nenabled = true\n')
            before = user.read_bytes(), local.read_bytes()
            warning = self.startup(self.child)
            self.assertIn('посторонние плагины (1)', warning)
            self.assertNotIn('new-assistant', warning)
            self.assertIn('isolation', self.cli('doctor', '--host', 'codex')['warnings'])
            self.assertIn('Проверьте изоляцию', self.invoke('scripts/na.py', 'doctor', '--host', 'codex'))
            self.assertEqual(before, (user.read_bytes(), local.read_bytes()))
            self.assertFalse(self.startup(self.other))

            local.write_text(config.replace('use_memories = false', 'use_memories = true'), encoding='utf-8')
            (self.root / 'AGENTS.override.md').write_text('new rules', encoding='utf-8')
            warning = self.startup(self.root)
            self.assertIn('память Codex', warning)
            self.assertIn('AGENTS.override.md', warning)
            local.write_text('invalid toml', encoding='utf-8')
            self.assertIn('Проверьте изоляцию', self.startup(self.root))

    def test_draft_reminders_persist_without_applying_or_changing_proposals(self):
        shutil.copytree(REPO / "profiles/base", self.root / "profile")
        meetings = self.root / "negotiations"
        for name in ("first", "second", "unchanged", "applied"):
            folder = meetings / name
            folder.mkdir(parents=True)
            proposal = json.dumps({"meeting_id": name, "files": [], "records": []}).encode()
            (folder / "knowledge_proposal.json").write_bytes(proposal)
            digest = hashlib.sha256(proposal).hexdigest()
            if name == "unchanged":
                (folder / "knowledge_diff.md").write_text(
                    f"sha256 `{digest}`\n## Изменений нет\n", encoding="utf-8")
            if name == "applied":
                (folder / "knowledge_apply.json").write_text(
                    json.dumps({"applied_proposals": [digest]}), encoding="utf-8")

        def listing(*args):
            rows = self.cli("drafts", "list", *args)["drafts"]
            return {item["meeting_id"]: item["reminders_muted"] for item in rows}

        path = meetings / "first/knowledge_proposal.json"
        original = path.read_bytes()
        self.assertEqual(listing(), {"first": False, "second": False})
        self.assertIn("ожидающие решения: 2", self.startup(self.root))
        self.assertFalse(self.startup(self.root, "resume"))
        self.assertFalse(self.startup(self.other))
        for _ in range(2):
            self.assertTrue(self.cli("drafts", "mute", "--meeting", "first")["reminders_muted"])
        self.assertEqual(listing(), {"second": False})
        self.assertEqual(listing("--include-muted"), {"first": True, "second": False})
        self.assertIn("ожидающие решения: 1", self.startup(self.root))
        self.assertFalse(self.cli("drafts", "unmute", "--meeting", "first")["reminders_muted"])
        self.assertEqual(listing(), {"first": False, "second": False})
        self.assertIn("ожидающие решения: 2", self.startup(self.root))
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse((path.parent / "knowledge_apply.json").exists())
        for name in ("unchanged", "applied"):
            self.assertIn("error", self.cli("drafts", "mute", "--meeting", name, expected=2))
