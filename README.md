# agentmsg

项目内多 agent 信箱：SQLite 单文件、零依赖（纯 Python 3 标准库），让多个 coding agent 互发消息、互相等待，**不经过主控会话转手**——日常协调 0 主控 token。

## 快速开始

```bash
# 每个项目初始化一次，建 ./.agent-mail/mail.db（记得把 .agent-mail/ 加进 .gitignore）
python agentmsg.py init

python agentmsg.py register tester --kind=agent   # 注册参与者（或 human）
python agentmsg.py register dev --kind=agent      # 发件人也须已注册
python agentmsg.py send dev tester "跑一下回归" 
python agentmsg.py wait dev --timeout 600         # 阻塞等回信，不烧 token
python agentmsg.py inbox tester                   # 查收件箱
python agentmsg.py reply 42 "全绿"                # 按 id 回信
python agentmsg.py done 42 --by dev               # 仅收件人可标记完成
```

agent 侧常驻 watcher，把新消息投进各自终端/面板：

```bash
python agentmsg.py watch tester          # 轮询 ./.agent-mail，5s 间隔
python agentmsg.py watch tester --once   # 投完当前 pending 即退出，适合 cron
```

## 命令一览

| 命令 | 作用 |
|---|---|
| `init` | 建库（`<cwd>/.agent-mail/mail.db`） |
| `register <name>` | 注册 agent / human |
| `send <from> <to> [body]` | 发消息（发件人须已注册；长内容 `--file` 存附件，`--thread` 关联线程） |
| `wait <me> [--thread …]` | 阻塞等回信（跨 thread 栅栏防串信，`--timeout` 兜底） |
| `inbox` / `read` / `reply` / `done` | 收件箱 / 读 / 回 / 完结（`done --by` 仅收件人） |
| `task new/list/set` | 轻量任务板 |
| `status` / `log` | 状态上报与查询（status_log 只留近 30 天） |
| `sweep` | 清理过期附件/租约 |
| `watch <me>` | 常驻投递循环（Tern / 旧 Herdr / hc 三通道，失败自动回退 pending） |

## 投递流程（时序图）

一条消息从发出到收回执的完整链路，含 watcher 的投递决策与状态流转：

```mermaid
sequenceDiagram
    autonumber
    participant M as 主控 controller
    participant DB as 信箱 mail.db
    participant W as watcher 进程
    participant T as Tern pane
    participant G as Agent（omp/claude/grok…）

    rect rgb(240,244,248)
    Note over M,DB: 准备（每个项目一次）
    M->>DB: init 建库
    M->>DB: register 参与者名 --block paneId
    end

    M->>DB: send 发件人 收件人 "任务正文"
    DB-->>M: ok msg N（status=pending）

    loop 每 5s（或 cron --once）
        W->>DB: claim_one：pending → claimed（租约+token）
        W->>T: tern wait 静默门 idle=1500
        alt pane 忙 或 命中审批词表
            W->>DB: revert → pending（skip，等下一轮）
        else 可投递
            W->>T: tern send paste "[agentmsg] 新消息 msg N"
            W->>T: tern send keys enter
            W->>DB: finalize：claimed → delivered
        end
    end

    G->>T: 在 pane 内看到通知
    G->>DB: python agentmsg.py read N（→ read）
    G->>G: 执行任务（工具调用）
    G->>DB: reply N "结果"（→ done）

    M->>DB: wait 我 --after-id N（阻塞收执）
    DB-->>M: 收到回信
    M->>DB: inbox / read 取正文与产物
```

状态机一览：`pending → claimed → delivered → read → done`。
异常路径统一回退：未静默、审批框、pane 已死、进程崩溃（超租约）都回到 `pending` 重投，靠 `claim_token` 做 fencing 防重复投递。

## 可靠性设计（v2.1）

- **原子认领 + 租约**：watcher 认领消息带 2 分钟租约与 `claim_token`，多 watcher 并发不重复投递。
- **fencing 防复活**：只有租约仍归属本 token 才能落 delivered；被回收重认领后，旧持有者的 finalize 是 no-op。
- **失败回退**：投递失败（含 pane 已死）→ 带回 pending + warn；`--once` 模式停手而非无限重试。

## 测试

```bash
python -B -m unittest -v                      # 全部套件（discover: tests/）
python -B -m unittest tests.test_agentmsg -v  # 只跑可靠性回归
```

`tests/` 下四个套件全部 mock、不碰真实 pane，从仓库根目录执行。主套件覆盖并发领取、崩溃恢复、重复投递防护、旧库迁移等。

tern skill 的 tab 落点用例（stub tern，不碰真实 pane）：`python -B -m unittest tests.test_tern_new_tab -v`

## 安装 skill（另一台电脑）

用 [skills CLI](https://github.com/vercel-labs/skills) 直接从本仓库装（需要 Node.js）：

```bash
npx skills add OahMoza/agentmsg        # 交互式选择 agent
npx skills add OahMoza/agentmsg -g -y  # 装到用户级，免确认
```

前置条件：`tern` skill 需本机装有 Tern 且窗口在运行；`herdr-app` skill 需本机装有 `hc`（herdr-core）且 core 可达；旧 `herdr` skill 面向 0.9.x CLI。`agentmsg.py` 本身是零依赖单文件，直接 clone 或复制即可用。

## 设计文档

见 [docs/agentmsg-方案.md](docs/agentmsg-方案.md)。

## Herdr app 适配（新版：herdr-app + hc）

`skills/herdr-app/SKILL.md` 对接 **Herdr app**（窗口 `herdr-app` + 终端运行时 `hc` / herdr-core），transport 在 `agentmsg_hc.py`。它与下面的旧 `herdr` 0.9.x CLI 是两套程序：`hc --skill` 是新版命令与状态的权威，`herdr-app --skill` 只管窗口布局。消息 DB / Claim / Thread / Wait 仍由 `agentmsg.py` 统一维护。

```bash
hc --version && hc ls --json                 # 真实终端地址只从这里读
python agentmsg.py init
python agentmsg.py register controller --kind agent
python agentmsg.py register dev-1 --kind claude --hc-target <hc 地址>
python agentmsg.py send controller dev-1 "请检查并回复"
python agentmsg.py watch dev-1 --once
python agentmsg.py inbox controller --all
```

watcher 用 `hc get <t> --json` 读 OSC 7501 状态门（仅 `idle`/`done` 可投），用 `hc send <t> <固定通知>` 原子提交文本+回车；通知只含消息 ID 与取信指引，正文由收件方 `agentmsg read <id>` 自取。`blocked` 时 `hc send` 自行拒绝，适配器绝不使用 `--force`。`hc` 走 core socket，不需要 `HERDR_ENV=1`。

`delivered` 仍只代表输入被接受；执行与回执按消息 ID 走 `reply` / `wait`。远程机器（`machine/t7`）地址可照常投递，但 `.agent-mail/mail.db` 按项目 cwd 隔离，跨机器需共享目录或显式 `--db`。

单测：`python -B -m unittest tests.test_agentmsg_hc -v`（全 mock，不接触真实终端）。

## 旧版 Herdr CLI 适配（0.9.4–0.9.5，可与 Tern 共存）

`skills/herdr/SKILL.md` 是面向 **Herdr 0.9.4–0.9.5** 的 agentmsg 扩展 Skill；对应的 transport 在 `agentmsg_herdr.py`。消息 DB/Claim/Thread/Wait 仍由 `agentmsg.py` 统一维护，不重建队列。0.9.5 是 [0.9.4 的修复版](https://github.com/herdrdev/herdr/releases/tag/v0.9.5)：Codex 状态改回屏幕识别，命名会话中 Claude Code 提问界面现会被识别为 `blocked`。客户端和服务端版本可能不同。

在 **Herdr 托管的 Agent Pane**（`HERDR_ENV=1`）内操作：

```bash
herdr agent list
python agentmsg.py init
python agentmsg.py register controller --kind agent
python agentmsg.py register tester --kind omp --herdr-target tester
python agentmsg.py send controller tester "请检查并回复"
python agentmsg.py watch tester --once
python agentmsg.py inbox controller --all
```

Herdr 路径只向 `idle/done` Agent 投递固定消息通知（`herdr agent get` + `herdr agent prompt`）；`working/blocked/unknown` 不投递。Herdr 成功返回意味着输入已被提交，**不是 Agent 已读取/完成**。可由 Agent `agentmsg read <id>` 后 `agentmsg reply <id> ...`，用 `wait` 按消息 ID/thread 栅栏收回执。未做真实 Herdr/Windows 端到端验证前，请先按 Skill 说明运行隔离冒烟测试。

Herdr 的 `idle/done` 是识别结果，不能保证识别所有审批界面、Agent 在前台或后台任务已完成。Tern 的输出静默和 `working=false` 同样不能证明空闲或安全；具体完成结果应以信箱回执为准。

Tern 忙碌信号来自 `tern inspect --json`（隔离实验，2026-10-30）：客户端 `0.9.8 (f21d9a3)`，受测 omp `18.14.0`；daemon 版本未取得。omp 任务期间观察到 `working=true`，回答后为 `false`；PowerShell 执行 30 秒等待任务、完成标记尚未出现（忙而静默）时观察到 `working=false`。尚未覆盖其他 Agent、审批/提问、其他渲染形态及 daemon 一致性；`working` 字段的内部来源也未查明，0.9.5–0.9.8 的逐版发布记录未取得。按当前证据，watcher 不把 `working` 接入投递判断。

旧 `register --block <int>` 和 Tern watcher 默认行为保持兼容；用 `--herdr-target <agent-name-or-pane-id>` 给同一收件人切换至旧 Herdr，用 `--hc-target <t7|name|machine/t7>` 切换至新版 hc，随时再用 `--block` 切回 Tern。三种绑定互斥，重注册即换绑。

## 消息已读与通知安全（2026-10-20）

- `read` 会将 `pending` 或 `delivered` 更新为 `read`，保留首次 `read_at`；`claimed` 仍受 watcher 认领保护。
- Tern、旧 Herdr 与 hc 三条通道共用的终端通知现在**只含可信消息 ID 与固定取信指引**，不再插入消息正文、主题、发件人或内容预览。
- `delivered` 只代表投递动作被终端接受，不代表已读；`read` 不代表任务完成，`done` 不代表 ANWG 的 WorkUnit.ACCEPTED。
- 旧 Herdr `agent get` 与 hc `hc get --json` 返回 JSON 无效或状态未知时都 fail-closed。若提交超时仍可能已投递，收件方必须以消息 ID 去重，不能重复执行正式任务。
- 如 Agent 当前工作目录不是仓库根目录，须确保可以执行 `python agentmsg.py read <id>`，且各 Agent 使用相同的 `.agent-mail/mail.db`；后续可增加显式脚本路径与 DB 路径传递。
