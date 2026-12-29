"""The launcher shell and the model's execution shell are independent."""

from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from sevolo import bash, handbook, plan, prompt
from sevolo.extensions import permission_gate


class ShellTests(unittest.TestCase):
    def test_windows_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Program Files/Git"
            (root / "bin").mkdir(parents=True)
            launch = root / "bin/bash.exe"
            launch.touch()
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/msys-2.0.dll").touch()
            wsl = Path(tmp) / "System32/bash.exe"
            self.assertEqual(bash.windows_shell(None, None, wsl, "pwsh.exe"), "pwsh.exe")
            # Windows can expose TEMP under both an 8.3 alias and its resolved long name.
            for git in ("cmd/git.exe", "mingw64/bin/git.exe"):
                selected = Path(bash.windows_shell(None, root / git, wsl, "pwsh.exe"))
                self.assertTrue(selected.samefile(launch), selected)
            selected = Path(bash.windows_shell(None, None, wsl, "pwsh.exe", [root.parent]))
            self.assertTrue(selected.samefile(launch), selected)
            self.assertEqual(
                bash.windows_shell("/c/custom/bash.exe", None, None, "pwsh.exe"), "c:/custom/bash.exe"
            )
            with self.assertRaises(SystemExit):
                bash.windows_shell(None, None, wsl, None)

    def test_powershell_read_only_rules_and_prompt(self):
        with (
            patch.object(bash, "POWERSHELL", True),
            patch.object(bash, "SHELL_NAME", "PowerShell 7 (pwsh)"),
        ):
            for command in [
                "Get-Location",
                "git status",
                "Get-Content -LiteralPath 'C:/资料/O''Brien x' -Raw",
            ]:
                self.assertIsNone(plan.violation(command))
            for cmd in [
                "Get-Content $env:SECRET",
                "cat 'a' | Set-Content b",
                "ls; Remove-Item a",
                "cat 'a' > b",
                "cat 'env:SECRET'",
                "ls 'x’ ; Remove-Item a; #'",
                "git show $(pwd)",
            ]:
                self.assertTrue(plan.violation(cmd), cmd)
            with patch("sevolo.ui.confirm", return_value=False) as confirm:
                for cmd in ["Remove-Item -Recurse x", "DEL file", "git.exe PUSH"]:
                    self.assertTrue(permission_gate.check(None, dict(args=dict(command=cmd))))
                self.assertEqual(confirm.call_count, 3)
            self.assertIn("Use PowerShell syntax", prompt.runtime(Path.cwd(), None))
            self.assertIn("Get-Content -LiteralPath", handbook.index())

    def test_powershell_process_and_exit_codes(self):
        pwsh = shutil.which("pwsh")
        if not pwsh:
            self.skipTest("PowerShell 7 not installed")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(bash, "BASH", pwsh),
            patch.object(bash, "POWERSHELL", True),
        ):
            root = Path(tmp) / "工作 folder"
            root.mkdir()
            (root / "test.txt").write_text("中文 'quoted'", encoding="utf-8")
            self.assertEqual(
                bash.run_bash("Get-Content -LiteralPath './test.txt'", root).strip(),
                "exit=0\n中文 'quoted'",
            )
            exe = Path(sys.executable).as_posix().replace("'", "''")
            self.assertTrue(
                bash.run_bash(f"& '{exe}' -c 'import sys; sys.exit(7)'", root).startswith("exit=7\n")
            )
            self.assertTrue(
                bash.run_bash("Get-Content -LiteralPath './absent'", root).startswith("exit=1\n")
            )

    def test_failure_does_not_retry_in_another_shell(self):
        with patch.object(bash.subprocess, "Popen", side_effect=FileNotFoundError) as start:
            with self.assertRaises(FileNotFoundError):
                bash.run_bash("anything", Path.cwd())
            start.assert_called_once()
