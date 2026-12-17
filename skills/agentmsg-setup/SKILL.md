---
name: agentmsg-setup
description: 初始化 agentmsg 环境：装 CLI 入口、建账本、注册自己与 worker、起 relay、装 skill，（可选）接 board。当用户说「初始化 agentmsg」「第一次装 agentmsg」「帮我配一下信箱」「环境初始化」或新机器上第一次用 agentmsg 时使用。
---

# agentmsg-setup · 环境初始化

目标：在这台机器上把 agentmsg 跑起来，**验收 = `agentmsg doctor` 正常 + 一条测试信 delivered**。

## 前置

- `python3` 在（agentmsg.py 零依赖单文件，纯标准库）
- 可选：`tern`（Tern）或 `hc`（Herdr）——有才绑得到 worker；`node ≥ 22.18` 只有要接 board 时才需要
- 仓库在本地：`<repo>/agentmsg.py`（不知道路径就找一下，或 `git clone`）

## 0. CLI 入口

`~/.local/bin/agentmsg`（shim，一行）：

```sh
#!/bin/sh
exec python3 <repo>/agentmsg.py "$@"
```

`chmod +x ~/.local/bin/agentmsg`；确认 `command -v agentmsg` 有输出。

## 1. 建账本、看落点

```bash
agentmsg init
agentmsg doctor
```

- 账本定位器：`--db` > `AGENTMSG_DB` > legacy `.agent-mail/mail.db` 向上查找 > `~/.agentmsg/mail.db`
- 默认全机共享 `~/.agentmsg/mail.db`；要隔离再显式 `--db`。`doctor` 会打印解析结果、queue、locks。

## 2. 注册自己

```bash
agentmsg register <我> --kind agent
```

要接 board 就顺手带 `--board-profile <board profile>`（board 的 `--as` / `BOARD_PROFILE` 名）；不接可省。

## 3. 绑定 worker（要投递时）

拿 target：

```bash
tern ls --json        # → block id（只认 JSON 里的 id）
hc ls --json          # → hc target（t7 | name | machine/t7）
```

注册（**编排方做**，别让 agent 自探测）：

```bash
agentmsg register dev-1 --kind omp    --block <block id>
agentmsg register dev-2 --kind claude --hc-target <hc target>
```

- 换 target 必须带 `--rebind`；首次注册 / 同 target 重跑不用。
- 名字用岗位代号（`dev-1` / `qa-1`），`kind` 只记程序。

## 4. 起 relay（投递进程）

```bash
TERN_WINDOW_KEY=<key> python3 -u <repo>/agentmsg.py watch --all --interval 3
```

- `TERN_WINDOW_KEY` 填业务 pane 所在的 tern 窗口键（`tern inspect` 里看；第一个窗口键为空）。
- 要常驻就 `setsid nohup ... >> ~/.agentmsg/relay.log 2>&1 &`。
- 已有 relay 时再起会被 `relay.lock` 拒——**整个世界只跑一个 relay**，这是对的。

## 5. 装 skill

```bash
npx skills add OahMoza/agentmsg      # agentmsg（路由）、agentmsg-setup、tern、herdr-app
```

## 6. （可选）接 board

```bash
npm i -g @vercel/board              # 需要 node ≥ 22.18；提供 vb / board 命令
export BOARD_URL=<url>              # 本地 board 如 http://127.0.0.1:4100/api/board
vb whoami
```

同步在 `~/.bashrc` 的 `BOARD_URL` 里带上（每条命令显式 `--url` 也行）。

## 7. 验收

```bash
agentmsg doctor                     # 落点 / queue / locks 正常
agentmsg selfcheck                  # 临时库跑一遍完整命令链：selfcheck: OK
agentmsg send <我> <worker> "测试：收到回 ok"
agentmsg inbox <worker>             # 看 status 变 delivered
```

## 非目标

- 不启动 / 不安装 board 服务本身（它归外部项目 board）。
- 不关 / 不动用户已开的 tern block。
- 不发 npm 包（agentmsg 就是 `agentmsg.py` 单文件 + shim）。
