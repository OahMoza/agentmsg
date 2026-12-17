#!/usr/bin/env python3
"""hc transport 测试：仅 mock CLI，不接触用户的 herdr-core 终端。

所有 hc 调用都替换成 MockHc；不运行真实 hc get / send / run，也不碰
~/.config/herdr-app/ 或任何已有终端。
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agentmsg as am
import agentmsg_hc as ah


class MockHc:
    """只认 hc get / hc send 两条命令；其余一律视为不该发生的调用。

    默认 payload 按真机 hc 0.1.23 `hc get` 的对象形态造（2026-12-17 SUMMARY-4c 抓包）：
        {"status": {"app": "claude-code", "state": "idle"}}
        {"status": {"kind": "permission", "msg": "trust this folder", "state": "blocked"}}
    flat=True 退回 `hc ls`/旧版的扁平字符串形态（向后兼容路径，骗过旧 mock 的就是它）。"""

    def __init__(self, status="idle", kind=None, flat=False, get_payload=None, get_exc=None, send_exc=None):
        self.status = status
        self.kind = kind
        self.flat = flat
        self.get_payload = get_payload
        self.get_exc = get_exc
        self.send_exc = send_exc
        self.calls = []

    def _default_payload(self):
        if self.flat:
            return json.dumps({"status": self.status})
        obj = {"app": "claude-code", "state": self.status}
        if self.kind:
            obj = {"kind": self.kind, "msg": "trust this folder", "state": self.status}
        return json.dumps({"status": obj})

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if cmd[1] == "get":
            if self.get_exc is not None:
                raise self.get_exc
            payload = (self.get_payload if self.get_payload is not None
                       else self._default_payload())
            return subprocess.CompletedProcess(cmd, 0, payload, "")
        if cmd[1] == "send":
            if self.send_exc is not None:
                raise self.send_exc
            return subprocess.CompletedProcess(cmd, 0, '{"ok":true}', "")
        raise AssertionError(cmd)

    def gets(self):
        return [c for c in self.calls if c[1] == "get"]

    def sends(self):
        return [c for c in self.calls if c[1] == "send"]


class TestHcTransport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "mail.db")

    def tearDown(self):
        try:
            self.temp.cleanup()
        except PermissionError:
            pass

    def call(self, *args):
        parsed = am.build().parse_args(["--db", self.db, *[str(i) for i in args]])
        try:
            with redirect_stdout(io.StringIO()):
                parsed.fn(parsed)
        finally:
            am.close_open_conns()

    def conn(self):
        return am.connect(am.build().parse_args(["--db", self.db, "agents"]), register=False)

    def prepare(self, name="tester", target="t7"):
        """注册一个 hc 绑定的收件人并投一封 pending，返回 (连接, msg id)。"""
        self.call("register", name, "--kind", "omp", "--hc-target", target)
        self.call("register", "dev", "--kind", "test")
        self.call("send", "dev", name, "敏感内容" * 100)
        c = self.conn()
        mid = c.execute("SELECT id FROM messages WHERE recipient=?", (name,)).fetchone()["id"]
        return c, mid

    def deliver(self, c, name, cli, env=None):
        """默认把 HERDR_ENV 置空：证明 hc transport 不依赖环境变量门。"""
        with mock.patch.object(ah.subprocess, "run", cli), mock.patch.dict(
                os.environ, {"HERDR_ENV": ""} if env is None else env):
            return am.deliver_one(c, name)

    def msg_status(self, c, mid):
        return c.execute("SELECT status FROM messages WHERE id=?", (mid,)).fetchone()["status"]

    def test_status_parser(self):
        for s in ("idle", "working", "done", "blocked", "error"):
            with self.subTest(status=s):
                self.assertEqual(ah.agent_status(json.dumps({"status": s})), s)
        for payload in ('{"status":null}', '{"state":"live"}', '{"result":{"status":"idle"}}',
                        'malformed JSON', 'null', '[]', '"idle"', '{"status":"success"}',
                        '{"status":123}', '', None):
            with self.subTest(payload=payload):
                self.assertIsNone(ah.agent_status(payload))

    def test_status_parser_real_shape(self):
        """真机 hc 0.1.23 `hc get` 对象形态（改前恒 None——hc 投递 100% 失效的根因）。"""
        idle = json.dumps({"status": {"app": "claude-code", "state": "idle"}})
        done = json.dumps({"status": {"app": "claude-code", "state": "done"}})
        blocked = json.dumps({"status": {"kind": "permission", "msg": "trust this folder", "state": "blocked"}})
        self.assertEqual(ah.agent_status(idle), "idle")
        self.assertEqual(ah.agent_status(done), "done")
        self.assertEqual(ah.agent_status(blocked), "blocked")

    def test_unknown_dict_shape_failclosed(self):
        """字段改名/多出新键/缺 state → fail-closed None，不抛异常。"""
        for payload in ('{"status":{"app":"x"}}',              # 缺 state
                        '{"status":{"state":null}}',
                        '{"status":{"state":123}}',            # state 非字符串
                        '{"status":{"app":"x","state":"idle","extra":1},"v":2}',  # 多新键但 state 合法 → 仍可用
                        ):
            with self.subTest(payload=payload):
                r = ah.agent_status(payload)
                self.assertIn(r, (None, "idle"))  # 绝不抛；合法 state 照读
        self.assertIsNone(ah.agent_status('{"status":{"app":"x"}}'))
        # 多出未知键但 state 合法：宽容读取（硬门只管 permission/blocked）
        self.assertEqual(ah.agent_status('{"status":{"app":"x","state":"idle","extra":1},"v":2}'), "idle")

    def test_register_and_switch(self):
        # hc → tern → hc，每次重注册都只留一种绑定
        cases = [
            (["--hc-target", "t7"], ("hc", None, "t7")),
            (["--block", 111, "--rebind"], ("tern", 111, None)),
            (["--hc-target", "vps/t9", "--rebind"], ("hc", None, "vps/t9")),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                self.call("register", "tester", "--kind", "omp", *argv)
                c = self.conn()
                try:
                    r = c.execute(
                        "SELECT transport,tern_block_id,hc_target "
                        "FROM agents WHERE name='tester'").fetchone()
                    self.assertEqual(
                        (r["transport"], r["tern_block_id"], r["hc_target"]), expected)
                finally:
                    c.close()

    def test_register_rejects_multiple_targets(self):
        with self.assertRaises(SystemExit):
            self.call("register", "tester", "--hc-target", "t7", "--block", 111)

    def test_removed_herdr_binding_is_unbound_and_resettable(self):
        c = self.conn()
        c.execute(
            "INSERT INTO agents(name,kind,tern_block_id,hc_target,transport,state) "
            "VALUES('tester','omp',NULL,NULL,'herdr','idle')")
        c.commit()
        self.call("register", "dev", "--kind", "test")
        self.call("send", "dev", "tester", "hello")
        cli = MockHc()
        try:
            with mock.patch.object(ah.subprocess, "run", cli):
                self.assertEqual(am.deliver_one(c, "tester"), "unbound")
            self.assertEqual(cli.calls, [])
        finally:
            c.close()
        # 重注册（不带 target）把遗留的 herdr transport 归一为未绑定的 tern
        self.call("register", "tester", "--kind", "omp")
        c = self.conn()
        try:
            r = c.execute(
                "SELECT transport,tern_block_id,hc_target FROM agents WHERE name='tester'").fetchone()
            self.assertEqual((r["transport"], r["tern_block_id"], r["hc_target"]), ("tern", None, None))
        finally:
            c.close()

    def test_idle_and_done_deliver(self):
        for status, name in (("idle", "idle-agent"), ("done", "done-agent")):
            with self.subTest(status=status):
                c, mid = self.prepare(name)
                cli = MockHc(status=status)
                try:
                    self.assertEqual(self.deliver(c, name, cli), "delivered")
                    self.assertEqual(cli.gets(), [[ah.HC, "get", "--json", "t7"]])
                    self.assertEqual(len(cli.sends()), 1)
                    send = cli.sends()[0]
                    self.assertEqual(
                        send, [ah.HC, "send", "--json", "t7", am.notify_text({"id": mid, "recipient": name}, Path(self.db))])
                    self.assertIn(f"read {mid}", send[4])
                    self.assertIn(str(self.db), send[4])  # 取信命令自带绝对 --db
                    self.assertNotIn("敏感内容", send[4])
                    self.assertNotIn("--force", send)
                    self.assertNotIn("--if", send)
                    self.assertEqual(self.msg_status(c, mid), "delivered")
                finally:
                    c.close()

    def test_nonready_states_skip(self):
        cases = {
            "working": MockHc(status="working"),
            "blocked": MockHc(status="blocked"),
            "error": MockHc(status="error"),
            "null": MockHc(get_payload='{"status":null}'),
            "bad-json": MockHc(get_payload="not json"),
            "unknown": MockHc(get_payload='{"status":"success"}'),
            "get-error": MockHc(get_exc=subprocess.CalledProcessError(1, ["hc", "get"])),
            "get-timeout": MockHc(get_exc=subprocess.TimeoutExpired(["hc", "get"], 15)),
        }
        for label, cli in cases.items():
            with self.subTest(case=label):
                name = "case-" + label
                c, mid = self.prepare(name)
                try:
                    self.assertEqual(self.deliver(c, name, cli), "skipped")
                    self.assertEqual(cli.sends(), [])
                    self.assertEqual(self.msg_status(c, mid), "pending")
                finally:
                    c.close()

    def test_flat_string_schema_still_works(self):
        """hc ls/旧版扁平字符串形态向后兼容（真机 hc ls 的 status 就是扁平 "done"）。"""
        c, mid = self.prepare("flat-agent")
        cli = MockHc(status="done", flat=True)
        try:
            self.assertEqual(self.deliver(c, "flat-agent", cli), "delivered")
        finally:
            c.close()

    def test_permission_hard_gate_explicit_reason(self):
        """结构化审批信号是硬门：kind=permission 或 state=blocked → skip 且原因写明审批拦截。"""
        cases = {
            "kind-permission-idle": MockHc(status="idle", kind="permission"),  # state 再闲也拦
            "blocked-permission": MockHc(status="blocked", kind="permission"),
            "blocked-plain": MockHc(status="blocked"),
        }
        import io as _io
        from contextlib import redirect_stderr
        for label, cli in cases.items():
            with self.subTest(case=label):
                name = "gate-" + label
                c, mid = self.prepare(name)
                err = _io.StringIO()
                try:
                    with redirect_stderr(err):
                        r = self.deliver(c, name, cli)
                    self.assertEqual(r, "skipped")
                    self.assertEqual(cli.sends(), [])  # 硬门：submit 都没发生
                    self.assertEqual(self.msg_status(c, mid), "pending")
                    self.assertIn("审批", err.getvalue())  # 原因是审批拦截，不是含糊的「未知」
                finally:
                    c.close()

    def test_send_failure_reverts(self):
        cases = {
            "called-process-error": subprocess.CalledProcessError(1, ["hc", "send"]),
            "timeout": subprocess.TimeoutExpired(["hc", "send"], 20),
        }
        for label, exc in cases.items():
            with self.subTest(case=label):
                name = "fail-" + label
                c, mid = self.prepare(name)
                cli = MockHc(send_exc=exc)
                try:
                    self.assertEqual(self.deliver(c, name, cli), "failed")
                    self.assertEqual(len(cli.sends()), 1)
                    self.assertEqual(self.msg_status(c, mid), "pending")
                finally:
                    c.close()

    def test_empty_hc_target_is_unbound(self):
        self.call("register", "tester", "--kind", "omp", "--hc-target", "")
        self.call("register", "dev", "--kind", "test")
        self.call("send", "dev", "tester", "hello")
        c = self.conn()
        cli = MockHc()
        try:
            self.assertEqual(self.deliver(c, "tester", cli), "unbound")
            self.assertEqual(cli.calls, [])
            self.assertEqual(
                c.execute("SELECT status FROM messages").fetchone()["status"], "pending")
        finally:
            c.close()

    def test_no_herdr_env_gate(self):
        """hc 走 core socket，不依赖 HERDR_ENV。"""
        c, mid = self.prepare()
        cli = MockHc()
        try:
            self.assertEqual(self.deliver(c, "tester", cli, {"HERDR_ENV": ""}), "delivered")
            self.assertEqual(len(cli.sends()), 1)
            self.assertEqual(self.msg_status(c, mid), "delivered")
        finally:
            c.close()
        with mock.patch.object(ah.subprocess, "run", MockHc()), mock.patch.dict(
                os.environ, {"HERDR_ENV": ""}):
            self.assertTrue(ah.submit_notification("t7", "hi"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
