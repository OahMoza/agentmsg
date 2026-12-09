#!/usr/bin/env python3
"""tern skill tab 落点用例：stub tern，不碰真实 pane。

钉住的契约（skill 的 new-tab.sh）：新 tab 落在运行 pane 的 session；
pane 外落到项目同名的 session；都没有才新建同名 session。
「当前展示的 session」永远不当默认——这正是误落 crm-test 的那条路。
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "tern" / "new-tab.sh"

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$TERN_CALLS"
if [ "$1 $2" = "ls --json" ]; then cat "$TERN_STATE"; else echo '{}'; fi
"""


def session(sid, name, block, shown=False):
    return {
        "id": sid,
        "name": name,
        "shown": shown,
        "tabs": [{"id": sid * 10, "blocks": [{"id": block}]}],
    }


class TernTabPlacementTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.state = self.root / "state.json"
        tern = self.bin / "tern"
        tern.write_text(STUB)
        tern.chmod(0o755)

    def tearDown(self):
        self._tmp.cleanup()

    def run_script(self, sessions, cwd, pane=None, args=(), pass_cwd=True):
        self.state.write_text(json.dumps({"sessions": sessions}))
        self.calls.write_text("")
        env = dict(os.environ)
        env["PATH"] = f"{self.bin}:{env['PATH']}"
        env["TERN_STATE"] = str(self.state)
        env["TERN_CALLS"] = str(self.calls)
        env.pop("TERN_PANE", None)
        if pane is not None:
            env["TERN_PANE"] = str(pane)
        argv = ["bash", str(SCRIPT)]
        if pass_cwd:
            argv += ["--cwd", str(cwd)]
        argv += list(args)
        proc = subprocess.run(
            argv, cwd=str(cwd), env=env, capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = self.calls.read_text().splitlines()
        return [c for c in calls if c.startswith(("new tab", "new session"))]

    def test_never_lands_in_the_shown_session(self):
        """回归：crm-test 被展示时，pane 在 system 的 tab 必须只在 system 开。"""
        cwd = self.root / "agentmsg"
        cwd.mkdir()
        calls = self.run_script(
            [
                session(12, "crm-test", block=2, shown=True),
                session(11, "system", block=1),
            ],
            cwd,
            pane=1,
        )
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("new tab 11 "), calls[0])
        self.assertNotIn("new tab 12 ", calls[0])

    def test_outside_pane_uses_project_session(self):
        cwd = self.root / "proj"
        cwd.mkdir()
        calls = self.run_script(
            [
                session(12, "crm-test", block=2, shown=True),
                session(9, "proj", block=3),
            ],
            cwd,
            pane=None,
        )
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("new tab 9 "), calls[0])

    def test_outside_pane_creates_project_session(self):
        cwd = self.root / "proj"
        cwd.mkdir()
        calls = self.run_script([session(12, "crm-test", block=2, shown=True)], cwd)
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("new session proj --cwd "), calls[0])

    def test_stale_pane_falls_back_to_project_session(self):
        """$TERN_PANE 来自别的窗口/已关闭块时，也不能退回展示 session。"""
        cwd = self.root / "proj"
        cwd.mkdir()
        calls = self.run_script(
            [
                session(12, "crm-test", block=2, shown=True),
                session(9, "proj", block=3),
            ],
            cwd,
            pane=99,
        )
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("new tab 9 "), calls[0])

    def test_launch_args_pass_through(self):
        cwd = self.root / "proj"
        cwd.mkdir()
        calls = self.run_script(
            [session(9, "proj", block=3)], cwd, args=("--keep-open", "--", "pi")
        )
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(calls[0], f"new tab 9 --cwd {cwd} --json --keep-open -- pi")

    def test_cwd_defaults_to_pwd(self):
        cwd = self.root / "proj"
        cwd.mkdir()
        calls = self.run_script(
            [session(9, "proj", block=3)], cwd, pass_cwd=False
        )
        self.assertEqual(len(calls), 1, calls)
        self.assertTrue(calls[0].startswith("new tab 9 "), calls[0])


if __name__ == "__main__":
    unittest.main()