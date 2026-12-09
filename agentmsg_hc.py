#!/usr/bin/env python3
"""agentmsg 的 herdr-core（hc）薄投递适配器（新版 Herdr app 的终端运行时）。

所有消息与租约逻辑仍在 agentmsg.py；本文件只解析 Agent 状态并投递固定通知。
旧 herdr 0.9.x CLI 走 agentmsg_herdr.py，两者互不相干。
"""
import json
import os
import subprocess

HC = os.environ.get("AGENTMSG_HC", "hc")  # 测试钩子：可指向 stub
READY = {"idle", "done"}  # done = 完成但人还没看，仍可接收输入；blocked / error 一律不投


def agent_status(payload):
    """仅从 hc get --json 的顶层 status 读取状态；不凭终端文字猜测。

    status 取值 idle/working/done/blocked/error；null、坏 JSON、非 dict、未知值
    一律返回 None，调用方据此 fail-closed 暂缓投递。
    """
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    return status if isinstance(status, str) and status in (
        "idle", "working", "done", "blocked", "error"
    ) else None


def submit_notification(target, message):
    """成功仅代表 hc 接受了 paste+Enter，不代表 Agent 已阅读/完成。

    hc 通过 core socket 通信，不依赖 HERDR_ENV=1（那是旧 herdr CLI 的门）。
    状态门是 best-effort：hc send 自身在 blocked 时拒绝提交（exit 9），
    作为状态检查与提交之间的 TOCTOU 兜底；绝不使用 --force 绕过权限门。
    """
    # ① 状态门：hc 不可达、超时、非 0 退出或状态未知，一律 fail-closed 不投
    try:
        snapshot = subprocess.run(
            [HC, "get", "--json", target],
            check=True, capture_output=True, text=True, timeout=15)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return False
    if agent_status(snapshot.stdout) not in READY:
        return False
    # ② 原子提交：一条命令完成 paste+Enter；异常必须冒泡，由 deliver_one_hc 回退
    subprocess.run(
        [HC, "send", "--json", target, message],
        check=True, capture_output=True, text=True, timeout=20)
    return True
