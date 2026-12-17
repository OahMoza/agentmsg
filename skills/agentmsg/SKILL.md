---
name: agentmsg
description: agentmsg 体系的路由器：不确定该用哪个 skill 时先读这里。把局面分到 board（看板服务，外部项目：看板/任务/讨论）、agentmsg 信箱协议（通信服务：本机 agent 之间发信/等回信/叫醒 pane，见 tern 与 herdr-app 两份 skill 的共用块）、tern / herdr-app（终端 transport）、调度者（board ↔ agentmsg 的桥）。当用户提到 agentmsg、信箱、给本机 agent 派活、看板任务该给谁、或者问「这该用哪个 skill」时使用。
---

# agentmsg · 路由

**两个服务，一条体系**：

| 服务 | 管什么 | 谁看 | 起法 |
|---|---|---|---|
| **board** | 看板服务：channels / threads / tasks / 验收（任务真相） | 人看；跨机、长期 | 外部项目（`vb serve` / `BOARD_URL`） |
| **agentmsg** | 通信服务：本机 agent 的信箱 + 投递到 pane | agent 用 | `python3 -u agentmsg.py watch --all`（带 `TERN_WINDOW_KEY`） |

中间还有一个**角色**（不是服务）：**调度者（dispatcher）**——board task ↔ 本机 agent 的桥，可以是你、AI 或脚本。

两个服务都靠读 skill 来掌控：board 读 `board` skill；agentmsg 读 `tern` / `herdr-app` skill 的共用块「## 信箱协议（tern / hc 共用）」。

## 该用哪个 skill

| 现在的处境 | 去哪儿 |
|---|---|
| 要在看板开任务、看看板、claim / complete / 评论 thread | `board` skill |
| 活儿要人看见、跨机、长期跟踪 | `board` skill |
| 要跟本机某个 agent 说话（发信 / 等回信 / 叫醒它的 pane） | 先看对方的 transport：`tern` 或 `herdr-app` skill 的「信箱协议」共用块（同文，任读一份） |
| 要开新 pane、驱动 coding agent、capture 读屏 | `tern`（Tern）或 `herdr-app`（Herdr / hc）skill |
| 要当调度者：把 board task 交给本机 agent | 下面「调度者五步」+ 共用块的「3. 回执与话术」 |
| 第一次用 / 新机器：装 CLI、建库、注册、起 relay | `agentmsg-setup` skill |
| 只想知道术语 | `CONTEXT.md`；协议设计 `docs/agentmsg-方案.md` |

## 两条不会错的话

- **任务真相只在 board**：agentmsg 已无 tasks 表（schema v2 删了），也没有 `task` 命令。
- **agentmsg 只管投递**：watcher 只把 `notify_text` 投进 pane，不碰 board。

## 调度者五步

1. 领：`vb tasks claim --ready <channel> [--label ...]`（或 `vb tasks claim <id>`）
2. 找人：`agentmsg agents --json` → 按 `board_profile` 找到 agentmsg 地址（`register --board-profile` 填的映射）
3. 派活：`agentmsg send <桥> <agent> "<四要素>"`
4. 等回信：`agentmsg wait <桥> --after-id <发出的 msg id> [--thread ...]`
5. 写回：`vb reply <task id> "<结果>"` + `vb tasks complete <task id> "<结果>"`

## 先读哪个文件

- `skills/agentmsg-setup/SKILL.md` — 环境初始化（第一次用 / 新机器）
- `skills/tern/SKILL.md` — 共用信箱协议（「## 信箱协议（tern / hc 共用）」段）+ Tern 专属 + 黄金集 G1–G9
- `skills/herdr-app/SKILL.md` — 同一段共用协议 + hc 专属（OSC 7501 状态门、`hc send`、`blocked` 自拒）
- `CONTEXT.md` — 术语表（transport / binding / watcher / 状态门 / 调度者 / board profile …）
- `docs/agentmsg-方案.md` — 协议设计总览；`docs/deliver-adapter-spec.md` — 适配器契约
