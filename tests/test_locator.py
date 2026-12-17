#!/usr/bin/env python3
"""S0 定位器/通知/doctor 测试（unittest，仅标准库）。

覆盖：resolve_db 四种来源优先级 / legacy 向上查找 / 集成解析 /
notify_text 的 cwd 无关取信命令（shim 与无 shim 两种形态）/
取信命令在任意 cwd 真实可执行 / legacy deprecation 提示 / doctor 输出。
不碰真实 tern/hc，不写真实 ~/.agentmsg。
"""
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

warnings.simplefilter("ignore", ResourceWarning)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import agentmsg as am  # noqa: E402


def clean_env(tmp):
    """抹掉会影响定位器解析的真实环境变量，只保留测试注入的。"""
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGENTMSG_DB", "AGENTMSG_HOME")}
    env["PATH"] = str(tmp / "bin")  # 空 bin：shutil.which("agentmsg") 必扑空，形态确定
    (tmp / "bin").mkdir(exist_ok=True)
    return env


class TestResolveDb(unittest.TestCase):
    """纯函数优先级：--db > AGENTMSG_DB > legacy（向上）> $AGENTMSG_HOME/mail.db。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentmsg-locator-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, **kw):
        return kw

    def test_explicit_wins_over_everything(self):
        legacy = self.tmp / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        p, src = am.resolve_db("/explicit/x.db", cwd=self.tmp,
                               env=self.env(AGENTMSG_DB="/env/y.db", AGENTMSG_HOME="/home1"))
        self.assertEqual((str(p), src), ("/explicit/x.db", "explicit"))

    def test_env_wins_when_no_explicit(self):
        p, src = am.resolve_db(None, cwd=self.tmp,
                               env=self.env(AGENTMSG_DB="/env/y.db", AGENTMSG_HOME="/home1"))
        self.assertEqual((str(p), src), ("/env/y.db", "env"))

    def test_legacy_in_cwd_beats_home(self):
        legacy = self.tmp / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        p, src = am.resolve_db(None, cwd=self.tmp, env=self.env(AGENTMSG_HOME="/home1"))
        self.assertEqual((p, src), (legacy, "legacy"))

    def test_legacy_found_by_walking_up(self):
        """在 legacy 项目的子目录里，向上找到项目根的 .agent-mail/mail.db。"""
        legacy = self.tmp / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        sub = self.tmp / "src" / "deep"
        sub.mkdir(parents=True)
        p, src = am.resolve_db(None, cwd=sub, env=self.env(AGENTMSG_HOME="/home1"))
        self.assertEqual((p, src), (legacy, "legacy"))

    def test_env_beats_legacy(self):
        legacy = self.tmp / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        p, src = am.resolve_db(None, cwd=self.tmp,
                               env=self.env(AGENTMSG_DB="/env/y.db", AGENTMSG_HOME="/home1"))
        self.assertEqual((str(p), src), ("/env/y.db", "env"))

    def test_home_default(self):
        p, src = am.resolve_db(None, cwd=self.tmp, env=self.env())
        self.assertEqual(src, "home")
        self.assertEqual(p, Path.home() / ".agentmsg" / "mail.db")

    def test_agentmsg_home_override(self):
        p, src = am.resolve_db(None, cwd=self.tmp, env=self.env(AGENTMSG_HOME="/custom-home"))
        self.assertEqual((p, src), (Path("/custom-home/mail.db"), "home"))

    def test_empty_legacy_dir_does_not_count(self):
        """.agent-mail/ 目录存在但 mail.db 不存在 → 不算 legacy，落 home。"""
        (self.tmp / ".agent-mail").mkdir()
        p, src = am.resolve_db(None, cwd=self.tmp, env=self.env(AGENTMSG_HOME="/home1"))
        self.assertEqual((p, src), (Path("/home1/mail.db"), "home"))


class Base(unittest.TestCase):
    """走 CLI 的集成测试：环境受控，不落真实 home。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentmsg-locator-cli-"))
        self.home = self.tmp / "home"
        self.env = clean_env(self.tmp)
        self.env["AGENTMSG_HOME"] = str(self.home)
        self.cwd = Path.cwd()
        self.work = self.tmp / "work"
        self.work.mkdir()
        os.chdir(self.work)
        self.env_patch = mock.patch.dict(os.environ, self.env, clear=True)
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *args):
        ns = am.build().parse_args([str(a) for a in args])
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                ns.fn(ns)
        except SystemExit as e:
            if e.code:
                raise
        finally:
            am.close_open_conns()
        return out.getvalue(), err.getvalue()

    def sql(self, db, q, p=()):
        import sqlite3
        c = sqlite3.connect(str(db))
        c.row_factory = sqlite3.Row
        rows = c.execute(q, p).fetchall()
        c.close()
        return rows

    def home_db(self):
        return self.home / "mail.db"


class TestLocatorIntegration(Base):
    def test_no_db_anywhere_writes_to_home(self):
        """无 --db、无 legacy：命令落进 $AGENTMSG_HOME/mail.db，cwd 下不建空库。"""
        self.call("init")
        self.assertTrue(self.home_db().is_file())
        self.assertFalse((self.work / ".agent-mail").exists())

    def test_subdirectory_does_not_create_empty_db(self):
        """S0 退出标准关键用例：cwd 换到无关子目录，read 仍然打到同一个库。"""
        self.call("register", "dev")
        self.call("register", "tester")
        self.call("send", "dev", "tester", "正文abc")
        sub = self.tmp / "elsewhere"
        sub.mkdir()
        os.chdir(sub)
        try:
            o, _ = self.call("read", 1)
        finally:
            os.chdir(self.work)
        self.assertIn("正文abc", o)
        self.assertFalse((sub / ".agent-mail").exists())

    def test_legacy_db_still_wins_with_deprecation_note(self):
        """旧项目行为不变：cwd 有 legacy 库时沿用，并在 stderr 打印迁移提示。"""
        legacy = self.work / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        self.call("register", "dev")
        rows = self.sql(legacy, "SELECT name FROM agents")
        self.assertEqual([r["name"] for r in rows], ["dev"])
        self.assertFalse(self.home_db().exists())
        _, err = self.call("agents")
        self.assertIn("legacy", err)

    def test_legacy_from_subdirectory(self):
        """旧项目的子目录也沿用 legacy 库（向上查找）。"""
        legacy = self.work / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        sub = self.work / "src"
        sub.mkdir()
        os.chdir(sub)
        try:
            self.call("register", "dev")
        finally:
            os.chdir(self.work)
        self.assertTrue(self.sql(legacy, "SELECT name FROM agents"))
        self.assertFalse((sub / ".agent-mail").exists())

    def test_explicit_db_beats_legacy(self):
        legacy = self.work / ".agent-mail" / "mail.db"
        legacy.parent.mkdir(parents=True)
        legacy.touch()
        other = self.tmp / "other.db"
        self.call("--db", str(other), "register", "dev")
        self.assertTrue(self.sql(other, "SELECT name FROM agents"))
        self.assertEqual(legacy.stat().st_size, 0)  # legacy 空文件未被写入


class FakeTern:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, check=True, timeout=15, capture_output=True, text=True):
        self.calls.append(list(cmd))
        if cmd[1] == "capture":
            return subprocess.CompletedProcess(cmd, 0, stdout="\n❯\n", stderr="")  # 空闲输入框，过正向白名单
        if cmd[1] == "wait":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def pastes(self):
        return [c[4] for c in self.calls if c[1] == "send" and c[3] == "paste"]


class TestNotifyText(Base):
    def _deliver_one(self):
        """注册并发信，用 FakeTern 投一封，返回 paste 进终端的通知文本。"""
        self.call("register", "dev")
        self.call("register", "tester", "--block", 111)
        self.call("send", "dev", "tester", "hello-body")
        tern = FakeTern()
        conn = am.connect(am.build().parse_args(["agents"]), register=False)
        with mock.patch.object(am.subprocess, "run", tern):
            st = am.deliver_one(conn, "tester")
        conn.close()
        self.assertEqual(st, "delivered")
        self.assertEqual(len(tern.pastes()), 1)
        return tern.pastes()[0]

    def test_notify_embeds_db_and_is_cwd_independent(self):
        """通知里的取信命令自带绝对 --db，不依赖终端当时所在目录。"""
        note = self._deliver_one()
        self.assertNotIn("python agentmsg.py read", note)  # 旧的 cwd 依赖形态必须消失
        line = [l for l in note.splitlines() if l.startswith("取信: ")][0]
        cmd = shlex.split(line[len("取信: "):])
        self.assertIn("--db", cmd)
        dbarg = Path(cmd[cmd.index("--db") + 1])
        self.assertTrue(dbarg.is_absolute())
        self.assertEqual(dbarg, self.home_db())
        self.assertEqual(cmd[-4:], ["read", "1", "--as", "tester"])  # 命令自带身份声明

    def test_notify_command_executes_from_foreign_cwd(self):
        """S0 退出标准：把通知里的命令原样拿到陌生 cwd 执行，能读到正文。"""
        note = self._deliver_one()
        line = [l for l in note.splitlines() if l.startswith("取信: ")][0]
        cmd = shlex.split(line[len("取信: "):])
        foreign = self.tmp / "foreign"
        foreign.mkdir()
        # 用几乎空的环境执行：无 AGENTMSG_HOME/AGENTMSG_DB，全靠命令自带的 --db
        r = subprocess.run(cmd, cwd=foreign, capture_output=True, text=True,
                           env=clean_env(self.tmp), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("hello-body", r.stdout)
        self.assertFalse((foreign / ".agent-mail").exists())  # 不得在陌生 cwd 建空库

    def test_notify_prefers_shim_when_on_path(self):
        """PATH 里有 agentmsg shim 时用短形态 agentmsg --db ... read。"""
        shim = self.tmp / "bin" / "agentmsg"
        shim.write_text("#!/bin/sh\nexec echo shim-called \"$@\"\n")
        shim.chmod(0o755)
        self.call("register", "dev")
        self.call("send", "dev", "dev", "x")
        conn = am.connect(am.build().parse_args(["agents"]), register=False)
        row = conn.execute("SELECT * FROM messages WHERE id=1").fetchone()
        note = am.notify_text(row, self.home_db())
        conn.close()
        line = [l for l in note.splitlines() if l.startswith("取信: ")][0]
        self.assertTrue(line.startswith("取信: agentmsg --db "), line)


class TestDoctor(Base):
    def test_doctor_does_not_create_db(self):
        db = self.home_db()
        o, _ = self.call("doctor")
        self.assertIn(str(db), o)
        self.assertIn("home", o)  # resolution source
        self.assertFalse(db.exists())

    def test_doctor_reports_queue_and_agents(self):
        self.call("register", "dev")
        self.call("register", "tester", "--block", 111)
        self.call("send", "dev", "tester", "x")
        o, _ = self.call("doctor")
        self.assertIn("pending=1", o)
        self.assertIn("dev", o)
        self.assertIn("wal", o.lower())

    def test_doctor_json(self):
        self.call("register", "dev")
        o, _ = self.call("doctor", "--json")
        data = json.loads(o)
        self.assertEqual(data["db"], str(self.home_db()))
        self.assertEqual(data["source"], "home")
        self.assertEqual(data["agents"]["total"], 1)


class TestDbPermissions(Base):
    """新建账本默认 0600（信箱内容按私密处理）；存量库不动——不 chmod 用户的文件。"""

    def test_new_db_created_0600(self):
        self.call("init")
        mode = self.home_db().stat().st_mode & 0o777
        self.assertEqual(mode, 0o600, oct(mode))

    def test_existing_db_permissions_untouched(self):
        self.call("init")
        os.chmod(self.home_db(), 0o644)  # 用户自己放宽过 / 存量库
        self.call("register", "dev")     # 再次连接不得动权限
        mode = self.home_db().stat().st_mode & 0o777
        self.assertEqual(mode, 0o644, oct(mode))


if __name__ == "__main__":
    unittest.main()
