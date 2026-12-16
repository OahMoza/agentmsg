#!/usr/bin/env python3
"""S2 身份声明测试（unittest，仅标准库）。

--as / AGENTMSG_AS 是声明而非验证（本机互信前提）：声明后 read/reply 校验
调用者是否收件人（human 豁免可读全部）；未声明走 legacy 宽容路径。
通知的取信命令自带收件人地址。human 代读不扰动收件人状态机。
"""
import io
import os
import shutil
import sqlite3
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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentmsg-identity-"))
        self.db = self.tmp / "mail.db"
        # 抹掉真实环境里可能存在的 AGENTMSG_AS，保证用例确定
        self.env_patch = mock.patch.dict(os.environ,
                                         {k: v for k, v in os.environ.items() if k != "AGENTMSG_AS"},
                                         clear=True)
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, *args):
        ns = am.build().parse_args(["--db", str(self.db), *[str(a) for a in args]])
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

    def sql(self, q, p=()):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        rows = c.execute(q, p).fetchall()
        c.commit()
        c.close()
        return rows

    def prepare(self):
        self.call("register", "dev")
        self.call("register", "tester")
        self.call("send", "dev", "tester", "机密正文")

    def status(self, mid=1):
        return self.sql("SELECT status FROM messages WHERE id=?", (mid,))[0]["status"]


class TestReadIdentity(Base):
    def test_recipient_read_marks_read(self):
        self.prepare()
        self.call("read", 1, "--as", "tester")
        self.assertEqual(self.status(), "read")

    def test_wrong_identity_refused(self):
        """声明了别人：拒读，且消息状态不被扰动。"""
        self.prepare()
        with self.assertRaises(SystemExit) as cm:
            self.call("read", 1, "--as", "dev")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertNotEqual(self.status(), "read")

    def test_wrong_identity_cannot_read_body(self):
        self.prepare()
        try:
            o, _ = self.call("read", 1, "--as", "dev")
        except SystemExit:
            o = ""
        self.assertNotIn("机密正文", o)

    def test_human_reads_anything_without_disturbing_state(self):
        """human 豁免可读全部（CONTEXT：人可读账本上所有信件），但不等于收件方读过。"""
        self.prepare()
        o, _ = self.call("read", 1, "--as", "human")
        self.assertIn("机密正文", o)
        self.assertEqual(self.status(), "pending")  # 不翻 read，收件人的状态机不受影响

    def test_no_identity_legacy_permissive(self):
        """未声明走 legacy 宽容路径：可读且按收件人语义翻 read。"""
        self.prepare()
        o, _ = self.call("read", 1)
        self.assertIn("机密正文", o)
        self.assertEqual(self.status(), "read")

    def test_env_identity(self):
        self.prepare()
        with mock.patch.dict(os.environ, {"AGENTMSG_AS": "dev"}):
            with self.assertRaises(SystemExit):
                self.call("read", 1)
        with mock.patch.dict(os.environ, {"AGENTMSG_AS": "tester"}):
            o, _ = self.call("read", 1)
            self.assertIn("机密正文", o)


class TestReplyIdentity(Base):
    def prepare_thread(self):
        self.prepare()
        self.call("read", 1, "--as", "tester")  # 制造已读上下文

    def test_recipient_reply_ok(self):
        self.prepare_thread()
        self.call("reply", 1, "收到", "--as", "tester")
        rows = self.sql("SELECT sender,kind FROM messages WHERE id=2")
        self.assertEqual(rows[0]["sender"], "tester")

    def test_wrong_identity_reply_refused(self):
        self.prepare_thread()
        with self.assertRaises(SystemExit) as cm:
            self.call("reply", 1, "冒名", "--as", "dev")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertFalse(self.sql("SELECT 1 FROM messages WHERE id=2"))

    def test_no_identity_reply_legacy(self):
        self.prepare_thread()
        self.call("reply", 1, "宽容路径")
        self.assertTrue(self.sql("SELECT 1 FROM messages WHERE id=2"))


class TestNotifyCarriesIdentity(Base):
    def test_read_command_embeds_as(self):
        """CONTEXT：取信命令自带收件人地址。"""
        self.prepare()
        conn = am.connect(am.build().parse_args(["--db", str(self.db), "agents"]), register=False)
        row = conn.execute("SELECT * FROM messages WHERE id=1").fetchone()
        cmd = am.read_command(1, self.db, recipient=row["recipient"])
        note = am.notify_text(row, am.conn_db_file(conn))
        conn.close()
        self.assertIn("--as tester", cmd)
        self.assertIn("--as tester", note)
        self.assertNotIn("tester →", note)   # 仍然不泄露元数据，只有地址声明
        self.assertNotIn("机密正文", note)


if __name__ == "__main__":
    unittest.main()
