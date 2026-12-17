#!/usr/bin/env python3
"""agentmsg 的 herdr-core（hc）薄投递适配器（Herdr app 的终端运行时）。

所有消息与租约逻辑仍在 agentmsg.py；本文件只解析 Agent 状态并投递固定通知。
"""
import json
import os
import subprocess

HC = os.environ.get("AGENTMSG_HC", "hc")  # 测试钩子：可指向 stub
READY = {"idle", "done"}  # done = 完成但人还没看，仍可接收输入；blocked / error 一律不投


def _parse_status(payload):
    """返回 (state, kind)（都可能为 None）。兼容 hc 两种 schema（2026-12-17 真机实测 hc 0.1.23）：
    - `hc get`：status 是对象——`{"app":"claude-code","state":"idle"}`，审批态
      `{"kind":"permission","msg":"trust this folder","state":"blocked"}`
    - `hc ls`/旧版：status 是扁平字符串 `"done"`
    未知形态（字段改名/多出新键/缺 state）→ (None, None)，调用方 fail-closed，绝不抛异常。
    """
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    status = data.get("status")
    if isinstance(status, dict):  # hc get 真机形态
        state = status.get("state")
        kind = status.get("kind")
        return (state if isinstance(state, str) else None,
                kind if isinstance(kind, str) else None)
    if isinstance(status, str):  # hc ls / 旧版扁平形态
        return status, None
    return None, None


def agent_status(payload):
    """仅从 hc get --json 的顶层 status 读取状态；不凭终端文字猜测。

    status 取值 idle/working/done/blocked/error；null、坏 JSON、非 dict、未知值
    一律返回 None，调用方据此 fail-closed 暂缓投递。
    """
    state, _ = _parse_status(payload)
    return state if state in ("idle", "working", "done", "blocked", "error") else None


def submit_notification(target, message):
    """返回 (accepted, reason)。accepted=True 仅代表 hc 接受了 paste+Enter，不代表 Agent 已阅读/完成。

    hc 通过 core socket 通信，无环境变量门。
    状态门是 best-effort：hc send 自身在 blocked 时拒绝提交（exit 9），
    作为状态检查与提交之间的 TOCTOU 兜底；绝不使用 --force 绕过权限门。
    """
    # ① 状态门：hc 不可达、超时、非 0 退出或状态未知，一律 fail-closed 不投
    try:
        snapshot = subprocess.run(
            [HC, "get", "--json", target],
            check=True, capture_output=True, text=True, timeout=15)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False, "hc 不可达/超时/退出非 0"
    state, kind = _parse_status(snapshot.stdout)
    if kind == "permission" or state == "blocked":
        # 结构化审批信号（比 tern 词表可靠的硬门）：明确说出为什么，不让调用方猜 None
        return False, f"审批/权限拦截（hc 结构化硬门 kind={kind!r} state={state!r}）"
    if state not in READY:
        return False, f"状态非 idle/done 或未知（state={state!r}）"
    # ② 原子提交：一条命令完成 paste+Enter；异常必须冒泡，由 deliver_one_hc 回退
    subprocess.run(
        [HC, "send", "--json", target, message],
        check=True, capture_output=True, text=True, timeout=20)
    return True, ""
