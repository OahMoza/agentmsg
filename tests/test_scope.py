#!/usr/bin/env python3
"""S3 project 维度 + scope 寻址测试（unittest，仅标准库）。

全部走「先加能力不改默认」：裸名注册照旧是 legacy 全局地址；scope 只经由
显式 project/name、--project 或 AGENTMSG_PROJECT 进入。解析规则（research §4.5）：
含 / → 完整地址；不含 → 当前 project scope 优先，再全局搜，多处命中报歧义。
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
        self.tmp = Path(tempfile.mkdtemp(prefix="agentmsg-scope-"))
        self.db = self.tmp / "mail.db"
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENTMSG_AS", "AGENTMSG_PROJECT")}
        self.env_patch = mock.patch.dict(os.environ, env, clear=True)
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

    def names(self):
        return [r["name"] for r in self.sql("SELECT name FROM agents ORDER BY name")]


class TestSchemaAndRegister(Base):
    def test_project_columns_exist(self):
        self.call("init")
        acols = [r["name"] for r in self.sql("PRAGMA table_info(agents)")]
        mcols = [r["name"] for r in self.sql("PRAGMA table_info(messages)")]
        self.assertIn("project", acols)
        self.assertIn("sender_project", mcols)
        self.assertIn("recipient_project", mcols)

    def test_bare_register_stays_legacy(self):
        """不改默认：裸名注册照旧是裸名，project 列留空。"""
        self.call("register", "dev-1")
        self.assertEqual(self.names(), ["dev-1"])
        row = self.sql("SELECT project FROM agents WHERE name='dev-1'")[0]
        self.assertIsNone(row["project"])

    def test_explicit_scoped_register(self):
        self.call("register", "itcr/dev-1")
        self.assertEqual(self.names(), ["itcr/dev-1"])
        row = self.sql("SELECT project FROM agents WHERE name='itcr/dev-1'")[0]
        self.assertEqual(row["project"], "itcr")

    def test_project_flag_scopes_bare_name(self):
        self.call("register", "dev-1", "--project", "itcr")
        self.assertEqual(self.names(), ["itcr/dev-1"])

    def test_scoped_names_normalized_lowercase(self):
        self.call("register", "ITCR/Dev-1")
        self.assertEqual(self.names(), ["itcr/dev-1"])

    def test_bare_names_keep_case_legacy(self):
        """legacy 裸名保持原样（历史兼容；新混乱不进 scope 名）。"""
        self.call("register", "Dev")
        self.assertEqual(self.names(), ["Dev"])

    def test_reserved_names_rejected(self):
        for bad in ("human", "relay", "system", "board"):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit) as cm:
                    self.call("register", bad)
                self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(self.names(), [])

    def test_rebinding_scoped_address_keeps_project(self):
        """重注册换绑不改地址：project 列保持。"""
        self.call("register", "itcr/dev-1", "--block", 111)
        self.call("register", "itcr/dev-1", "--block", 222, "--rebind")
        rows = self.sql("SELECT name,project,tern_block_id FROM agents")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project"], "itcr")
        self.assertEqual(rows[0]["tern_block_id"], 222)


class TestResolution(Base):
    """resolve_name(conn, input, project) 纯逻辑。"""

    def resolve(self, inp, project=None):
        conn = am.connect(am.build().parse_args(["--db", str(self.db), "agents"]), register=False)
        try:
            return am.resolve_name(conn, inp, project)
        finally:
            conn.close()

    def populate(self):
        self.call("register", "dev")              # legacy 裸名
        self.call("register", "itcr/dev")         # scope A
        self.call("register", "otherproj/qa")     # scope B 唯一角色

    def test_full_address_passthrough(self):
        self.populate()
        self.assertEqual(self.resolve("itcr/dev", "whatever"), "itcr/dev")

    def test_exact_legacy_never_shadowed(self):
        """地址不可变：legacy 裸名精确命中永远优先，不被 scope 同名静默重定向。
        （与 research §4.5 的 scope 优先字面序不同——后者会让已存在地址换义、
        并让 reply 对 legacy 地址的重发被改姓；决策留痕见交接报告。）"""
        self.populate()
        self.assertEqual(self.resolve("dev", "itcr"), "dev")  # 裸名 dev 已注册，精确命中

    def test_scoped_hit_when_no_exact_legacy(self):
        self.populate()
        # 裸名 qa 未注册 → 无精确命中；全局唯一 otherproj/qa 命中
        self.assertEqual(self.resolve("qa", "itcr"), "otherproj/qa")

    def test_scoped_wins_when_only_scoped_exists(self):
        self.call("register", "itcr/dev")
        self.assertEqual(self.resolve("dev", "itcr"), "itcr/dev")
        self.assertEqual(self.resolve("dev", "other"), "itcr/dev")  # 全局唯一同角色

    def test_global_unique_role_match(self):
        self.populate()
        # 裸名 qa 不存在；otherproj/qa 全局唯一角色命中
        self.assertEqual(self.resolve("qa", "itcr"), "otherproj/qa")

    def test_ambiguity_dies_with_candidates(self):
        self.call("register", "projA/dev")
        self.call("register", "projB/dev")
        with self.assertRaises(SystemExit) as cm:
            self.resolve("dev", "projC")
        self.assertNotEqual(cm.exception.code, 0)

    def test_unknown_returns_input_for_need_agent(self):
        self.populate()
        # 查无此人时原样返回，让 need_agent 的「未注册」报错去兜底
        self.assertEqual(self.resolve("nosuch", "itcr"), "nosuch")


class TestSendAndInboxScoped(Base):
    def test_send_writes_project_columns(self):
        self.call("register", "itcr/dev")
        self.call("register", "itcr/qa")
        self.call("send", "itcr/dev", "itcr/qa", "正文")
        row = self.sql("SELECT sender_project, recipient_project FROM messages WHERE id=1")[0]
        self.assertEqual(row["sender_project"], "itcr")
        self.assertEqual(row["recipient_project"], "itcr")

    def test_send_bare_resolves_scoped_with_project_flag(self):
        """--project itcr 下 send dev qa：两端都解析到 itcr scope。"""
        self.call("register", "itcr/dev")
        self.call("register", "itcr/qa")
        self.call("--project", "itcr", "send", "dev", "qa", "hi")
        row = self.sql("SELECT sender, recipient FROM messages WHERE id=1")[0]
        self.assertEqual((row["sender"], row["recipient"]), ("itcr/dev", "itcr/qa"))

    def test_cross_project_direct(self):
        """跨项目直达：itcr/dev → ops/qa，inbox 按全地址可见。"""
        self.call("register", "itcr/dev")
        self.call("register", "ops/qa")
        self.call("send", "itcr/dev", "ops/qa", "跨项目")
        o, _ = self.call("inbox", "ops/qa")
        self.assertIn("跨项目", self.sql("SELECT body FROM messages WHERE id=1")[0]["body"])
        self.assertIn("pending", o)

    def test_inbox_project_filter(self):
        """inbox --project X = 只看 sender_project=X 的来信（recipient 侧对同一收件人是常量）。
        跨项目来信 sender_project 不同 → 被滤掉。"""
        self.call("register", "itcr/dev")
        self.call("register", "itcr/qa")
        self.call("register", "ops/x")
        self.call("send", "itcr/qa", "itcr/dev", "a", "--subject", "内部信")
        self.call("send", "ops/x", "itcr/dev", "b", "--subject", "外来信")
        o, _ = self.call("inbox", "itcr/dev", "--project", "itcr")
        self.assertIn("内部信", o)
        self.assertNotIn("外来信", o)
        o2, _ = self.call("inbox", "itcr/dev")  # 不带过滤：都可见
        self.assertIn("内部信", o2)
        self.assertIn("外来信", o2)

    def test_reply_to_legacy_not_redirected_to_scoped(self):
        """回归：legacy 裸名 tester 收到信后 reply，即使存在 itcr/tester，
        回信发件人也必须仍是 legacy tester（地址不可变）。"""
        self.call("register", "dev")
        self.call("register", "tester")
        self.call("register", "itcr/tester")  # scope 同名存在
        self.call("send", "dev", "tester", "hi")
        self.call("reply", 1, "回信")
        row = self.sql("SELECT sender, recipient FROM messages WHERE id=2")[0]
        self.assertEqual((row["sender"], row["recipient"]), ("tester", "dev"))

    def test_legacy_flow_untouched(self):
        """全程不用 scope 的 legacy 用法逐字节不变。"""
        self.call("register", "dev")
        self.call("register", "tester")
        self.call("send", "dev", "tester", "hi")
        row = self.sql("SELECT sender, recipient, sender_project FROM messages WHERE id=1")[0]
        self.assertEqual((row["sender"], row["recipient"]), ("dev", "tester"))
        self.assertIsNone(row["sender_project"])


class TestProjectDetection(Base):
    def test_git_root_basename(self):
        repo = self.tmp / "myrepo"
        (repo / ".git").mkdir(parents=True)
        sub = repo / "src" / "deep"
        sub.mkdir(parents=True)
        self.assertEqual(am.guess_project(sub), "myrepo")

    def test_no_git_falls_back_to_cwd_name(self):
        d = self.tmp / "loose-dir"
        d.mkdir()
        self.assertEqual(am.guess_project(d), "loose-dir")


if __name__ == "__main__":
    unittest.main()
