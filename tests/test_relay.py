#!/usr/bin/env python3
"""S1 单投递进程（watch --all / relay）测试（unittest，仅标准库，全部 mock tern）。

覆盖：一轮投多 agent / 单 agent 忙不阻塞他人（故障隔离）/ 非 tern|hc
transport 不碰（dsh 归自己的投递进程）/ 每收件人每轮一封保序 / relay 单例锁 /
未绑定不刷屏只warn一次 / relay_round 重查注册表。
"""
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

warnings.simplefilter("ignore", ResourceWarning)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import agentmsg as am  # noqa: E402


class FakeTern:
    """可按 block 分别控制忙闲的替身 tern。"""

    def __init__(self, busy_blocks=(), capture_text="\n❯\n"):  # 默认空闲输入框，过正向白名单
        self.calls = []
        self.busy_blocks = {str(b) for b in busy_blocks}
        self.capture_text = capture_text

    def __call__(self, cmd, check=True, timeout=15, capture_output=True, text=True):
        self.calls.append(list(cmd))
        if cmd[1] == "capture":
            return subprocess.CompletedProcess(cmd, 0, stdout=self.capture_text, stderr="")
        if cmd[1] == "wait":
            rc = 124 if cmd[2] in self.busy_blocks else 0
            return subprocess.CompletedProcess(cmd, rc, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def pastes(self):
        return [c for c in self.calls if c[1] == "send" and c[3] == "paste"]

    def pasted_blocks(self):
        return sorted({c[2] for c in self.pastes()})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentmsg-relay-"))
        self.db = self.tmp / "mail.db"
        self._env = mock.patch.dict(os.environ, {"AGENTMSG_LOCK_DIR": str(self.tmp / "locks")})
        self._env.start()  # 全局 target 锁隔离进临时目录，不碰真实 ~/.agentmsg/locks

    def tearDown(self):
        self._env.stop()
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

    def reg(self, name, block=None):
        self.call("register", name, *(["--block", block] if block else []))

    def send(self, frm, to, body="hi"):
        if frm != "human" and not self.sql("SELECT 1 FROM agents WHERE name=?", (frm,)):
            self.reg(frm)
        self.call("send", frm, to, body)

    def statuses(self, name):
        return [r["status"] for r in self.sql(
            "SELECT status FROM messages WHERE recipient=? ORDER BY id", (name,))]


class TestRelay(Base):
    def test_one_round_delivers_to_multiple_agents(self):
        """S1 核心：一个 relay 进程一轮服务多个 agent，不再一人一进程。"""
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        self.send("human", "a1", "for-a1")
        self.send("human", "a2", "for-a2")
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            self.call("watch", "--all", "--once")
        self.assertEqual(tern.pasted_blocks(), ["111", "222"])
        self.assertEqual(self.statuses("a1"), ["delivered"])
        self.assertEqual(self.statuses("a2"), ["delivered"])

    def test_busy_agent_does_not_block_others(self):
        """故障隔离：a1 的 pane 忙（静默门超时）→ 保持 pending；a2 照常投递。"""
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        self.send("human", "a1")
        self.send("human", "a2")
        tern = FakeTern(busy_blocks={111})
        with mock.patch.object(am.subprocess, "run", tern):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["pending"])
        self.assertEqual(self.statuses("a2"), ["delivered"])

    def test_non_terminal_transports_untouched(self):
        """dsh 等 transport 归自己的投递进程；relay 只碰 tern/hc，不认领不告警。"""
        self.reg("a1", block=111)
        self.reg("d1")
        self.sql("UPDATE agents SET transport='dsh' WHERE name='d1'")
        self.send("human", "a1")
        self.send("human", "d1")
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            o, err = self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("d1"), ["pending"])  # 未被认领更未被投
        self.assertEqual(self.statuses("a1"), ["delivered"])
        self.assertNotIn("d1", err)

    def test_once_drains_queue_in_order(self):
        """--once 抽干可投队列（对齐 per-agent watch）：同一收件人严格按先后顺序逐封。"""
        self.reg("a1", block=111)
        self.send("human", "a1", "first")
        self.send("human", "a1", "second")
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["delivered", "delivered"])
        self.assertIn("msg 1", tern.pastes()[0][4])  # 先投最旧一封
        self.assertIn("msg 2", tern.pastes()[1][4])

    def test_once_leaves_skipped_for_next_cron(self):
        """--once 遇到忙 pane 不死磕：保持 pending 退出，留给下一次 cron。"""
        self.reg("a1", block=111)
        self.send("human", "a1")
        tern = FakeTern(busy_blocks={111})
        with mock.patch.object(am.subprocess, "run", tern):
            self.call("watch", "--all", "--once")  # 若死磕则此调用永不返回
        self.assertEqual(self.statuses("a1"), ["pending"])

    def test_relay_single_instance_lock(self):
        """relay.lock 被持有 → 第二个 relay 拒绝启动；残留文件本身（无人持锁）不拒绝。"""
        self.reg("a1", block=111)
        self.call("init")  # 确保 db 目录存在
        lock = self.db.parent / "relay.lock"
        fd = am.acquire_lock(lock)  # 本进程持锁模拟活 relay——10 分钟后也不会被误判残留
        self.assertIsNotNone(fd)
        try:
            with self.assertRaises(SystemExit) as cm:
                self.call("watch", "--all")  # 常驻模式：锁冲突是真配置错误，非 0 退出
            self.assertNotEqual(cm.exception.code, 0)
        finally:
            am.release_lock(fd)
        # 释放后（含 kill -9 残骸场景：文件在、锁不在）立即可以起跑
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            self.call("watch", "--all", "--once")

    def test_relay_skips_recipient_owned_by_watcher(self):
        """统一互斥域：watch-<name>.lock 被 per-agent fallback 持有 → relay 本轮跳过该收件人，
        绝不并发投递；其余收件人照常。锁释放后 relay 恢复服务。"""
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        self.send("human", "a1")
        self.send("human", "a2")
        fd = am.acquire_lock(self.db.parent / "watch-a1.lock")  # 模拟 fallback watcher 持锁
        self.assertIsNotNone(fd)
        try:
            tern = FakeTern()
            with mock.patch.object(am.subprocess, "run", tern):
                self.call("watch", "--all", "--once")
            self.assertEqual(self.statuses("a1"), ["pending"])    # relay 没碰
            self.assertEqual(self.statuses("a2"), ["delivered"])  # 他人不受影响
            self.assertEqual(tern.pasted_blocks(), ["222"])
        finally:
            am.release_lock(fd)
        with mock.patch.object(am.subprocess, "run", FakeTern()):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["delivered"])  # 锁释放后恢复

    def test_target_lock_serializes_cross_db_paste(self):
        """跨库同 pane 全局互斥：target 锁被持有 → fail-closed 暂缓（保持 pending），
        绝不并发 paste；释放后正常投递。"""
        self.reg("a1", block=111)
        self.send("human", "a1")
        lockdir = Path(os.environ["AGENTMSG_LOCK_DIR"])
        lockdir.mkdir(parents=True, exist_ok=True)  # 父目录由 acquire_target_lock 负责建，直拿底层锁得自己建
        fd = am.acquire_lock(lockdir / "target-tern-111.lock")  # 模拟另一账本的投递进程在 paste
        self.assertIsNotNone(fd)
        try:
            tern = FakeTern()
            with mock.patch.object(am.subprocess, "run", tern):
                _, err = self.call("watch", "--all", "--once")
            self.assertEqual(self.statuses("a1"), ["pending"])
            self.assertEqual(tern.pastes(), [])  # 一次 paste 都没发生
            self.assertIn("占用", err)
        finally:
            am.release_lock(fd)
        with mock.patch.object(am.subprocess, "run", FakeTern()):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["delivered"])

    def test_single_recipient_exception_does_not_kill_relay(self):
        """收容：a1 的 claim 炸了（binding/claim 段异常）→ 记 failed 跳过；
        a2 照常投递，relay_round 整体不抛。"""
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        self.send("human", "a1")
        self.send("human", "a2")
        real_claim = am.claim_one

        def boom_claim(conn, name):
            if name == "a1":
                raise sqlite3.OperationalError("simulated binding/claim failure")
            return real_claim(conn, name)

        tern = FakeTern()
        with mock.patch.object(am, "claim_one", boom_claim), \
                mock.patch.object(am.subprocess, "run", tern):
            ns = am.build().parse_args(["--db", str(self.db), "agents"])
            conn = am.connect(ns, register=False)
            try:
                r = am.relay_round(conn)  # 不抛即收容
            finally:
                conn.close()
        self.assertEqual(r.get("a1"), "failed")
        self.assertEqual(r.get("a2"), "delivered")
        self.assertEqual(self.statuses("a2"), ["delivered"])
        # a1 的消息不被吞：pending 或等租约回收的 claimed，绝不丢
        self.assertIn(self.statuses("a1")[0], ("pending", "claimed"))

    def test_deliver_one_survives_broken_connection(self):
        """binding 查询本身炸（连接已断）→ deliver_one 返回 failed 而不是把异常甩给 relay。"""
        self.reg("a1", block=111)
        self.send("human", "a1")
        ns = am.build().parse_args(["--db", str(self.db), "agents"])
        conn = am.connect(ns, register=False)
        conn.close()  # 断开的连接：任何查询都 ProgrammingError
        self.assertEqual(am.deliver_one(conn, "a1"), "failed")

    def test_revert_never_raises(self):
        """revert 自己失败（连接断开）也不许抛——租约到期由 recover_claims 兜底。"""
        ns = am.build().parse_args(["--db", str(self.db), "agents"])
        conn = am.connect(ns, register=False)
        conn.close()
        self.assertFalse(am.revert(conn, 1, "tok"))  # 不抛即通过

    def test_dead_block_distinguished_from_busy(self):
        """exit 124 = 真超时（忙）；exit 1 等其它非 0 = block 不存在（死 pane）。
        两者必须走不同分支：忙 skip 措辞「疑似忙」，死走 dead 且日志带重绑提示。"""
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        self.send("human", "a1")
        self.send("human", "a2")

        class MixedTern(FakeTern):
            """111 死（exit 1 + no block is called），222 忙（exit 124 超时）。"""
            def __call__(self, cmd, check=True, timeout=15, capture_output=True, text=True):
                if cmd[1] == "wait" and cmd[2] == "111":
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="tern wait: no block is called 111")
                if cmd[1] == "wait" and cmd[2] == "222":
                    return subprocess.CompletedProcess(cmd, 124, stdout="", stderr="")
                return super().__call__(cmd, check=check, timeout=timeout, capture_output=capture_output, text=text)

        with mock.patch.object(am.subprocess, "run", MixedTern()):
            # relay_round 层：dead 与 skipped 是不同的状态值
            ns = am.build().parse_args(["--db", str(self.db), "agents"])
            conn = am.connect(ns, register=False)
            try:
                r = am.relay_round(conn)
            finally:
                conn.close()
        self.assertEqual(r["a1"], "dead")       # 死 ≠ 忙
        self.assertEqual(r["a2"], "skipped")    # 忙仍是 skipped
        self.assertNotEqual(r["a1"], r["a2"])
        # cmd_relay 层（watch --all --once）：跃迁 warn 带重绑提示
        with mock.patch.object(am.subprocess, "run", MixedTern()):
            _, e = self.call("watch", "--all", "--once")
        self.assertIn("重绑", e)                # 死 pane 日志必须教人怎么救
        self.assertIn("111", e)
        self.assertIn("--rebind", e)
        self.assertIn("疑似忙", e)              # 忙的措辞不变，两者文案不同
        self.assertEqual(self.statuses("a1"), ["pending"])  # 都不丢信
        self.assertEqual(self.statuses("a2"), ["pending"])

    def test_once_lock_contention_exits_zero(self):
        """cron 场景的 --once：常驻 relay 正在投不是失败——exit 0 + 一句说明，不污染 cron 误报。
        常驻模式（非 --once）保持非 0 退出（真配置冲突）。"""
        self.reg("a1", block=111)
        self.call("init")
        fd = am.acquire_lock(self.db.parent / "relay.lock")
        self.assertIsNotNone(fd)
        try:
            o, err = self.call("watch", "--all", "--once")  # 不 raise 即 exit 0（call 对非 0 会抛）
            self.assertIn("另一个 relay", err)
        finally:
            am.release_lock(fd)

    def test_unbound_agent_warns_without_crash(self):
        """未绑定 pane 的 agent：warn 但不影响他人，消息保持 pending。"""
        self.reg("a1")  # 无 block
        self.reg("a2", block=222)
        self.send("human", "a1")
        self.send("human", "a2")
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            _, err = self.call("watch", "--all", "--once")
        self.assertIn("a1", err)
        self.assertEqual(self.statuses("a1"), ["pending"])
        self.assertEqual(self.statuses("a2"), ["delivered"])

    def test_relay_round_requeries_agents(self):
        """relay_round 每轮重查注册表：新注册的 agent 下一轮即被服务。"""
        self.reg("a1", block=111)
        self.send("human", "a1")
        conn = am.connect(am.build().parse_args(["--db", str(self.db), "agents"]), register=False)
        tern = FakeTern()
        with mock.patch.object(am.subprocess, "run", tern):
            r1 = am.relay_round(conn)
            self.assertEqual(r1, {"a1": "delivered"})
            self.reg("a2", block=222)
            self.send("human", "a2")
            r2 = am.relay_round(conn)
        conn.close()
        self.assertIn("a2", r2)
        self.assertEqual(r2["a2"], "delivered")

    def test_relay_serves_hc_agents_too(self):
        """hc 与 tern 是同一契约的两个实现：relay 一轮同时服务两种 transport。"""
        import json as jsonlib

        class BothCli:
            """subprocess.run 是模块单例，只能打一次补丁：按 cmd[0] 分流 tern/hc。"""

            def __init__(self):
                self.hc_sends = []
                self.tern = FakeTern()

            def __call__(self, cmd, **kw):
                if cmd[0] == "hc":
                    if cmd[1] == "get":
                        return subprocess.CompletedProcess(cmd, 0, jsonlib.dumps({"status": "idle"}), "")
                    if cmd[1] == "send":
                        self.hc_sends.append(list(cmd))
                        return subprocess.CompletedProcess(cmd, 0, '{"ok":true}', "")
                    raise AssertionError(cmd)
                return self.tern(cmd, **kw)

        self.reg("t1", block=111)
        self.call("register", "h1", "--hc-target", "t7")
        self.send("human", "t1")
        self.send("human", "h1")
        cli = BothCli()
        with mock.patch.object(am.subprocess, "run", cli):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("t1"), ["delivered"])
        self.assertEqual(self.statuses("h1"), ["delivered"])
        self.assertEqual(len(cli.hc_sends), 1)

    def test_watch_requires_name_or_all(self):
        with self.assertRaises(SystemExit) as cm:
            self.call("watch", "--once")
        self.assertNotEqual(cm.exception.code, 0)

    def test_crash_leaves_nothing_stuck(self):
        """投递中途异常 → 回退 pending；relay 重启（重连即 recover）后仍可投。"""
        self.reg("a1", block=111)
        self.send("human", "a1")

        class BoomTern(FakeTern):
            def __call__(self, cmd, **kw):
                if cmd[1] == "send" and cmd[3] == "paste":
                    raise subprocess.CalledProcessError(1, cmd)
                return super().__call__(cmd, **kw)

        with mock.patch.object(am.subprocess, "run", BoomTern()):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["pending"])  # 失败已回退
        rows = self.sql("SELECT status FROM messages WHERE recipient='a1'")
        self.assertNotIn("claimed", [r["status"] for r in rows])
        with mock.patch.object(am.subprocess, "run", FakeTern()):
            self.call("watch", "--all", "--once")
        self.assertEqual(self.statuses("a1"), ["delivered"])


class TestRelayConcurrency(Base):
    """research §5.6-4：N 线程、100 封消息、一个共享库，每封恰好一次 paste。"""

    def test_exactly_once_at_scale(self):
        import threading
        self.reg("a1", block=111)
        self.reg("a2", block=222)
        for i in range(50):
            self.send("human", "a1", f"m{i}")
            self.send("human", "a2", f"m{i}")
        fake = FakeTern()
        start = threading.Barrier(10)

        def worker():
            ns = am.build().parse_args(["--db", str(self.db), "agents"])
            conn = am.connect(ns, register=False)
            start.wait()
            for _ in range(600):  # 收件人互斥锁下投递跨线程串行化（设计意图），
                am.relay_round(conn)   # 固定轮数预算不可靠——抽到无 pending 为止；
                if not conn.execute(   # 在投的 claimed 会随本轮 finalize 落完
                    "SELECT 1 FROM messages WHERE status='pending'").fetchone():
                    break
            conn.close()

        with mock.patch.object(am.subprocess, "run", fake):
            ts = [threading.Thread(target=worker) for _ in range(10)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(len(fake.pastes()), 100)  # 每封恰好一次，不多不少
        st = self.sql("SELECT status, COUNT(*) n FROM messages GROUP BY status")
        self.assertEqual({r["status"]: r["n"] for r in st}, {"delivered": 100})


if __name__ == "__main__":
    unittest.main()
