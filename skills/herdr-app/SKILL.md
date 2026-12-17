---
name: herdr-app
description: "在 Herdr app（herdr-app + herdr-core 的 hc）里用 agentmsg 项目信箱跨 agent 发信、等待与回执，并编排 app 内的 agent。仅当用户提到 herdr-app、hc、herdr-core、在 Herdr 里开/催/收 agent，或要求把信箱接到 Herdr 时使用；只提 agentmsg / 信箱而没有 Herdr / hc 的场景不用这个 skill。"
---

# Herdr app（herdr-app + hc）· agentmsg 信箱

**两套程序，一条边界**：`herdr-app` 是窗口——空间、标签、布局、mod；`hc`（herdr-core）跑所有终端和 agent，负责消息、状态与生命周期。`herdr-app --skill` 管「人看到什么」，`hc --skill` 管「agent 干什么」。agentmsg 的投递只走 `hc`。

**权威以实时为准**：`hc --skill` 与 `hc <命令> --help` 随安装版本更新，是命令、参数和状态语义的唯一权威；`~/.config/herdr-app/AGENTS.md` 与 `herdr-app --skill` 是窗口、布局和 mod 的权威，app 每次启动重写，别编辑。本 skill 只写它们不承载的约定：信箱绑定、投递闸门、去重与话术。

## 信箱协议（tern / hc 共用）

> 本段在 `skills/tern/SKILL.md` 与 `skills/herdr-app/SKILL.md` 两份 skill 同文（改这段请两份同改）：账本、状态机、认领/租约/fencing/回退、`notify_text()` 全归 `agentmsg.py`；**transport 只做两件事：查目标状态 + 提交通知**。`tern` 与 `hc` 的差异只有这张表：

| | tern | hc |
|---|---|---|
| target | `--block <int>`（`tern_block_id`） | `--hc-target <t7\|name\|machine/t7>`（`hc_target`） |
| 状态门 | 静默门 + 黑名单 + 白名单（启发式） | `hc get --json` 的 OSC 7501 `status`，仅 `idle`/`done` |
| 提交 | `tern send paste` 再 `keys enter`（两步） | `hc send`（paste+Enter 原子，`blocked` 自拒） |
| 硬保证 | 无；要结构化硬保证用 hc | `kind:permission` 原生信号 |

### 0. 开工

```bash
python agentmsg.py init
python agentmsg.py register <我> --kind agent       # 发件人也须注册；human 免注册
python agentmsg.py doctor                            # 确认账本落点
```

账本走定位器：`--db` > `AGENTMSG_DB` > legacy `.agent-mail/mail.db` 向上查找 > `~/.agentmsg/mail.db`（全机共享，跨项目直通；不确定落点先 `doctor`，要隔离再显式 `--db`）。

### 1. 绑定：岗位名 → target

- **绑定只由编排方建立**：拿到 target 后顺手 `register`，agent 不自探测。
- 名字用岗位代号（`dev-1` / `qa-1`），`kind` 只记程序；寻址一律查 `agents` 注册表，target / block id 不进话术。
- **换绑必须显式 `--rebind`**：名字已绑别的 target 时 register 默认拒绝（防撞名静默改投）；换了新 target 加 `--rebind`，首次注册与同 target 重跑不加。
- **board 身份映射**：`register <名字> ... --board-profile <profile>` 记下 board 的 profile 名（`--as` / `BOARD_PROFILE`）；桥据此把 board 任务路由到本机 agent。不写留空。
- 完成判据：`agentmsg agents` 里 `transport` 对得上，且 target 能在工具清单（`tern ls --json` / `hc ls --json`）里找到。

### 2. 投递：watcher 的闸门

```bash
python agentmsg.py watch --all      # 单投递进程；--once 适合 cron；watch <名字> 是单 agent fallback
```

watcher 每轮做同一件事：**原子认领一封 pending → 过状态门 → 提交固定通知 → `finalize` 落 delivered**。

- 状态未知、超时或不可达 → fail-closed，消息保持 `pending` 等下一轮。
- 固定通知（`notify_text`）只有两行：msg ID + 取信命令；正文、主题、发件人绝不注入终端。
- `delivered` 只表示工具接受了输入，**不等于已读，也不等于已执行**；回执以 `reply` / `done` 为准。
- 绑定信箱后投递走 watcher，**不要手敲通知**；手动 `send` / `keys` 只留给未接信箱的临时 pane（或排障）。

### 3. 回执与话术

- 请求-回执：收件方 `read <id>` → 干活 → `reply <id> "结果"` → `done <id> --by <我>`。
- 派活正文四要素：做什么 / 完成后怎么交 / **谁消费后续回信** / 水位线与线程约定；**不写死 msg id**。
- 单向通知（UDP 语义）：`--kind notify` 发完即走，不 `wait`；接收方 `read` 后不用回信。
- 按消息 ID 去重：重复通知不是第二次任务授权。
- 收口：`wait <我> --after-id <发出的 msg id> [--thread ...]`。
- 模板：`docs/agentmsg-方案.md` §5.4 / §5.6。

### 4. 边界

- 消息不是任务授权：信箱消息与 `status`/`log` 只是协调记录（工作项/任务在 board）。
- **何时用谁**：人机看板与任务队列归外部项目 board（channels/threads/tasks：claim/租约/验收，人要看得见）；agentmsg 只做本机 agent 之间的通信与投递。需要人可见、跨机或长期跟踪的活儿去 board；本机 agent 之间的派活、回信、叫醒用 agentmsg。agentmsg 已无 tasks 表，工作项只在 board。
- **调度者（dispatcher）**：board ↔ 本机 agent 的桥。领 board task → 按 `agents.board_profile` 找到 agentmsg 地址 → `agentmsg send` 派活（四要素）→ 等回信 → 写回 board（`vb reply`、`vb tasks complete`）。可以是人、AI 或脚本；watcher 只管投递，不碰 board。
- **非目标**：不做跨机协作；不造看板（看板归 board）；不存任务（无 tasks 表）；不做人机审批/授权系统（状态门只是 best-effort 安全网）。
- 超时/失败 ≠ 未送达；投递成功 ≠ 已处理；状态检查不是 OS 级权限隔离。
- 绑定易碎：终端换 target（pane 换 block）后重绑；旧 target 不复用。
- 完整清单：`docs/deliver-adapter-spec.md` §8。

### hc 专属细节

**开工前两步**（接上面「0. 开工」）：
1. `hc --version`，再 `hc ls --json` 拿到本机 core 的真实终端清单。core 不可达就停下告知用户，target 只从输出里读。
2. 读 `hc --skill`（本版本手册）。只有要改窗口视图时，才读 `herdr-app --skill` 与 `~/.config/herdr-app/AGENTS.md`。

完成判据：`hc ls --json` 列出真实 target，且 `agentmsg agents` 里能看到自己的注册名。

- target 从 `hc ls --json` / `herdr-app ls` 读：`t7`、名字、远程的 `machine/t7`。`$HC_TERMINAL_ID` 是**自己**的终端 target；app 的 `pane` id 不是 hc 目标。
- 注册：`python agentmsg.py register dev-1 --kind claude --hc-target <target>`。名字用岗位代号（`dev-1`/`qa-1`，角色即标签），`kind` 只记程序。
- 新开 agent：`hc run --bg --name <名字> --cwd <项目> -- <agent 程序> "首个任务"`——首任务放进 `run`，给正在启动的 agent `send` 可能丢。要让人在窗口里看见，才用 `herdr-app do tab.new --argv '["claude"]' --task "..."`。
- 终端重启或换 target 后，重新 `hc ls --json` 并 `register --hc-target <新target> --rebind` 重绑；旧 target 不复用。
- hc 状态门 = `hc get <t> --json` 读 OSC 7501 的 `status`，只有 `idle`/`done` 才 `hc send <t> <固定通知>`。它是调用 `hc` 的普通进程，通过 core socket 工作，不必待在 app 的 pane 里。
- 这里读的是程序自报的 OSC 7501 状态（`idle/working/done/blocked/error`），与信箱自己的 `agents.state`（`idle/working/blocked/done/offline`，路由/心跳用）不是一回事，别混用；词表对照见 `docs/observation-discipline.md` §4。
- `blocked` 表示有人在等权限或提问——状态门先拦下、保留 pending，把界面交给用户裁决；即便检查后状态才变化，hc 也会拒绝提交（exit 9）。**`--force` 是绕过这道门的开关，永不使用**。
- `hc send` 是「粘贴文本 + 回车」的原子提交：程序启用 bracketed paste 时，两行固定通知作为一个 paste 块送达，中间换行不会提前提交。
- `working`/`error`、状态为 null、JSON 损坏、命令超时或不可达：一律 fail-closed，保持 pending 等下一轮。
- `delivered` 只表示 hc 接受了输入，**不等于已读，也不等于已执行**；是否执行、是否完成，以信箱回执为准。
- `hc` 走 core socket，无环境变量门。
- 远程机器：`hc run --on <machine>` 的 agent target 是 `machine/t7`，投递照常；但账本不能放网络文件系统（WAL 不支持 NFS/SMB，共享目录会损坏库），跨机器不共享账本——远程各记各的账，或用 `hc` 的报告通道而非信箱。
- 只清理自己开的终端（`hc kill`/`hc rm`）；`hc server stop/restart` 会影响用户所有终端，未经要求不执行。
- 读屏是排障工具：`hc read <t> --lines N`，不当监控、不当内容回收（内容回收走信箱）；监控用 `hc wait <t>` / `hc wait --children any`。读屏纪律见 `docs/observation-discipline.md`。
- 手工叫醒（未接信箱或排障时）只发一行：`有新消息：#<id>，请查收信箱，按信里说的做`。

## 5. 验证与参考

- 冒烟：`python -B -m unittest tests.test_agentmsg_hc -v`（全 mock，不碰真实终端）；真实回环须在用户许可的临时终端做。
- 实时权威：`hc --skill`、`hc <命令> --help`、`herdr-app --skill`、`herdr-app commands`、`~/.config/herdr-app/AGENTS.md`。
- 仓库内：`docs/deliver-adapter-spec.md`（适配器契约）、`docs/observation-discipline.md`（读屏纪律）、`docs/agentmsg-方案.md` §5.4/§5.6、`skills/tern/SKILL.md`（黄金集 G1–G9，协议部分通用）。
