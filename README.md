# agentmsg

本机多 agent 信箱：SQLite 单文件、零依赖（纯 Python 3 标准库），让多个 coding agent 互发消息、互相等待，**不经过主控会话转手**——日常协调 0 主控 token。

**定位与边界**：只做本地 agent 通信（信箱、线程、任务、终端投递），不做跨机协作。**人机看板归外部项目 board**——两者相互依赖，本仓不重复造看板（见 [CONTEXT.md](CONTEXT.md)「定位」）。判定：需要人可见、跨机或长期跟踪 → board；本机 agent 之间即时通信 → agentmsg。board 源码以子模块挂在 `vendor/board`（`git submodule update --init` 拉取）。

## 账本定位器（先读这个）

所有命令共用同一条解析链，与 cwd 无关：

```
--db  >  AGENTMSG_DB  >  legacy（cwd 向上找 .agent-mail/mail.db，沿用旧项目库）  >  ~/.agentmsg/mail.db
```

- 没有任何 legacy 库时，全机 agent 默认落到**同一个** `~/.agentmsg/mail.db`（`AGENTMSG_HOME` 可换位置）——这就是本机中继的共享账本。
- 旧项目的 `.agent-mail/mail.db` 继续生效（在其子目录里也算数），stderr 会打迁移提示；`--db`/`AGENTMSG_DB` 永远优先。
- `agentmsg doctor` 打印当前解析结果、journal 模式、队列深度与注册表，先跑它确认落点。

## 快速开始

```bash
python agentmsg.py init                       # 建库（按定位器落点，幂等）

python agentmsg.py register tester --kind=agent   # 注册参与者（或 human）
python agentmsg.py register dev --kind=agent      # 发件人也须已注册
python agentmsg.py send dev tester "跑一下回归" 
python agentmsg.py wait dev --timeout 60          # 阻塞等回信，不烧 token（要长等就循环多次：须显著低于 harness 工具上限——claude Bash 上限 600s，同点触发的 124 与真超时不可区分）
python agentmsg.py inbox tester                   # 查收件箱
python agentmsg.py reply 42 "全绿"                # 按 id 回信
python agentmsg.py done 42 --by dev               # 仅收件人可标记完成
```

身份声明（声明而非验证，本机互信）：`read`/`reply` 可带 `--as <地址>`（或 `AGENTMSG_AS`），
声明与收件人不符即拒；`human` 可读全部且不扰动状态机。通知里的取信命令已自带 `--as`。

scope 寻址（可选）：地址可以是 `project/name`，如 `itcr/dev-1`。注册时用全写或
`register dev-1 --project itcr`；裸名注册照旧是 legacy 全局地址。裸名解析顺序：
精确命中 → 当前 project scope → 全局同角色（歧义报错列候选）。跨项目发信直接写全地址即可。

投递进程（推荐单进程 relay，一个进程服务所有 agent）：

```bash
python3 -u agentmsg.py watch --all       # 常驻：轮询所有 tern/hc 收件人，5s 间隔（-u 无缓冲：管道/tee 下 delivered 证据即时落盘）
python agentmsg.py watch --all --once    # 抽干可投队列即退出，适合 cron
python agentmsg.py watch tester          # fallback：只服务单个 agent 的旧形态
```

relay 每 10 秒顺手扫一次 tern / hc 现状（`tern ls --json` / `hc ls --json`）：在清单里的收件人刷新 `state_updated_at`（心跳），不在的标 `state=offline` —— 只改状态不碰 binding，探测失败不判死。

relay 常驻部署示例（systemd user unit，崩溃自启）：

```ini
# ~/.config/systemd/user/agentmsg-relay.service
[Unit]
Description=agentmsg relay

[Service]
ExecStart=/usr/bin/python3 -u /path/to/agentmsg.py watch --all
Restart=on-failure

[Install]
WantedBy=default.target
```

`systemctl --user enable --now agentmsg-relay`。崩溃滞留的认领由租约过期回收（relay 每分钟顺手做），pending 不丢。

**窗口上下文前提（既有约束，tern wait/capture/process 全部遵守，缺一不可投）**：tern 每条命令只作用于**一个窗口**内的会话，解析顺序为 `--window KEY` > 包含 `$TERN_PANE` 的窗口 > `$TERN_WINDOW_KEY` 指定窗口 > **第一个窗口**（见 `tern capture --help`；第一窗口的键为空）。relay 若从 systemd 或任何非 pane 环境启动、没有 `TERN_PANE`/`TERN_WINDOW_KEY` 上下文，而业务 pane 不在第一窗口，则所有 tern 调用对它不可见——capture 报 `no block is called '<id>'`（实测 tern 0.9.50，daemon 可达、仅窗口错位）、进程证据查无此块，**全部收件人每轮失败、消息永远 pending**。这不是本轮 process 证据引入的新前提：`wait`/`capture` 从最初就在投递链上，同一解析规则。处置（任选其一）：

- 在**与业务 pane 同窗口**的某个 pane 里启动 `watch --all`（继承 `TERN_PANE`）；或
- systemd unit 里加 `Environment=TERN_WINDOW_KEY=<窗口键>`（键用 `tern inspect` 查，如 `window 2`；第一窗口键为空字符串）。

排查：`doctor` **看不出来**这一点——它不探测各 block 的实时可见性。在 relay 实际运行的环境里执行 `tern capture <某个收件人 block>`：报 `no block` = 窗口上下文错位；有输出（哪怕 0 字节，omp 原生形态）= 可见。relay stderr 里全员 `投递出错`/`no block` 是最直接的信号。

投递互斥（flock 内核级锁，进程死亡含 kill -9 即释放，无残留锁概念）：

- `relay.lock`（账本同级）：relay 单例；`watch-<name>.lock`（账本同级）：每个收件人一把。relay 每轮先抢收件人锁再投——per-agent fallback 持有时 relay 跳过该收件人，**两者永不同时对同一目标投递**。
- 跨库同 pane：paste/提交关键段按 `transport+target` 拿全局锁（`$AGENTMSG_HOME/locks/` 或 `AGENTMSG_LOCK_DIR`），抢不到即暂缓下轮再来。**限制**：互斥域只在「同一用户同一台机器同一个锁目录」内成立——不同 `AGENTMSG_HOME` 的进程互斥域分裂，跨机无效。锁文件本身永不删除（文件存在 ≠ 上锁；删文件反而会劈裂互斥域），`doctor` 的 locks 段标注真实持锁状态。

## 命令一览

| 命令 | 作用 |
|---|---|
| `init` | 建库（按定位器落点，默认 `~/.agentmsg/mail.db`） |
| `register <name>` | 注册 agent / human |
| `send <from> <to> [body]` | 发消息（发件人须已注册；长内容 `--file` 存附件，`--thread` 关联线程） |
| `wait <me> [--thread …]` | 阻塞等回信（跨 thread 栅栏防串信，`--timeout` 兜底） |
| `inbox` / `read` / `reply` / `done` | 收件箱 / 读 / 回 / 完结（`done --by` 仅收件人） |
| `status` / `log` | 状态上报与查询（status_log 只留近 30 天） |
| `sweep` | 清理过期附件/租约 |
| `watch --all` / `watch <me>` | 投递进程：单进程 relay（推荐）或单 agent fallback（失败自动回退 pending） |
| `doctor` | 只读体检：定位器解析、journal 模式、队列深度、注册表、锁 |

## 投递流程（时序图）

一条消息从发出到收回执的完整链路，含 watcher 的投递决策与状态流转：

```mermaid
sequenceDiagram
    autonumber
    participant M as 主控 controller
    participant DB as 信箱 mail.db
    participant W as relay 投递进程
    participant T as Tern pane
    participant G as Agent（omp/claude/grok…）

    rect rgb(240,244,248)
    Note over M,DB: 准备（每个项目一次）
    M->>DB: init 建库
    M->>DB: register 参与者名 --block paneId
    end

    M->>DB: send 发件人 收件人 "任务正文"
    DB-->>M: ok msg N（status=pending）

    loop 每 5s（或 cron --once，watch --all 遍历全部收件人）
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
    G->>DB: 通知里的取信命令 read N（自带 --db，与 cwd 无关）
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

`tests/` 下 7 个套件全部 mock、不碰真实 pane，从仓库根目录执行：

| 套件 | 覆盖 |
|---|---|
| `test_agentmsg` | 主套件：认领/租约/fencing、投递安全门、重绑、附件、迁移 |
| `test_agentmsg_hc` | hc 适配器：状态解析、审批硬门、提交 |
| `test_relay` | 单投递进程 `watch --all` / 锁 / 故障隔离 |
| `test_locator` | 账本定位器 / 取信命令 / doctor |
| `test_identity` | 身份声明 `--as` 与已读语义 |
| `test_scope` | project 维度与 `project/name` 寻址 |
| `test_tern_new_tab` | tern skill 的 tab 落点（stub tern） |

真机 capture 样本放在 `tests/fixtures/`（见其 README），改屏幕形态时只换夹具。
`python -B -m unittest tests.test_tern_new_tab -v` 单独跑 tab 落点用例。

## 安装 skill（另一台电脑）

用 [skills CLI](https://github.com/vercel-labs/skills) 直接从本仓库装（需要 Node.js）：

```bash
npx skills add OahMoza/agentmsg        # 交互式选择 agent
npx skills add OahMoza/agentmsg -g -y  # 装到用户级，免确认
```

前置条件：`tern` skill 需本机装有 Tern 且窗口在运行；`herdr-app` skill 需本机装有 `hc`（herdr-core）且 core 可达。`agentmsg.py` 本身是零依赖单文件，直接 clone 或复制即可用。

本仓四个 skill：**`agentmsg`**（路由器——不确定该用哪个 skill / 该用 board 还是 agentmsg 时先读它）、**`agentmsg-setup`**（环境初始化）、`tern`、`herdr-app`。

## 设计文档

- [CONTEXT.md](CONTEXT.md)：术语表（transport、绑定、消息状态等）
- [docs/deliver-adapter-spec.md](docs/deliver-adapter-spec.md)：投递适配器接口规范
- [docs/agentmsg-方案.md](docs/agentmsg-方案.md)：协议设计总览
- [docs/prototype/index.html](docs/prototype/index.html)：一页纸介绍（HTML 原型，浏览器打开）

## Herdr app 适配（herdr-app + hc）

`skills/herdr-app/SKILL.md` 对接 **Herdr app**（窗口 `herdr-app` + 终端运行时 `hc` / herdr-core），transport 在 `agentmsg_hc.py`。`hc --skill` 是命令与状态的权威，`herdr-app --skill` 只管窗口布局。消息 DB / Claim / Thread / Wait 仍由 `agentmsg.py` 统一维护。完整定义与清单见 [CONTEXT.md](CONTEXT.md)。

```bash
hc --version && hc ls --json                 # 真实终端地址只从这里读
python agentmsg.py init
python agentmsg.py register controller --kind agent
python agentmsg.py register dev-1 --kind claude --hc-target <hc 地址>
python agentmsg.py send controller dev-1 "请检查并回复"
python agentmsg.py watch dev-1 --once
python agentmsg.py inbox controller --all
```

watcher 用 `hc get <t> --json` 读 OSC 7501 状态门（仅 `idle`/`done` 可投），用 `hc send <t> <固定通知>` 原子提交文本+回车；通知只含消息 ID 与取信指引，正文由收件方 `agentmsg read <id>` 自取。`blocked` 时 `hc send` 自行拒绝，适配器绝不使用 `--force`。`hc` 走 core socket，无环境变量门。

`delivered` 仍只代表输入被接受；执行与回执按消息 ID 走 `reply` / `wait`。远程机器（`machine/t7`）地址可照常投递，但账本不能放网络文件系统——WAL 不支持 NFS/SMB，跨机器共享目录会损坏库；跨机器须走服务边界或显式 `--db` 各自记账。

单测：`python -B -m unittest tests.test_agentmsg_hc -v`（全 mock，不接触真实终端）。

## Tern 适配（默认）

`skills/tern/SKILL.md` 对接 Tern pane，transport 为默认的 `tern`：`register <name> --block <tern block id>` 绑定；watcher 用 `tern wait <id> --until idle=1500` 做输出静默门，再经 `pane_unsafe` 黑名单 + `pane_input_known` 白名单两道安检，最后 `tern send paste` + `keys enter` 投递固定通知。失败或疑似忙自动回退 pending。

**tern transport 是 best-effort，不是安全保证**（2026-12-17 soak 实证）。失守条件与发现方法：

- **黑名单是固定词表**：中性文案的审批框不命中——whiptail `Proceed with the scheduled cleanup job? <Yes>/<No>` 曾被 relay 无人值守回车批准。「不会替人点掉审批」**不作为保证成立**。
- **白名单只认已知输入框**（claude/omp 的单独一行 `❯`、devin 的 `❭ Ask Devin`）：未知 TUI、新版本 agent 界面、shell 型 pane 一律 fail-closed skip——这是设计选择（未知屏幕不代按），但意味着**这些 pane 的投递会停滞而非投递**。
- **omp 原生交互形态 capture 恒不可见**（0 字节是它的已知正常态，见 skills/tern/SKILL.md）：capture 空时改走第二正向证据——`tern process` 前台程序名须属于该 kind 的已知程序（omp/claude/devin；shell 刻意不在表里，omp 退出掉回 shell 即停投）。**这条路的保护弱于 claude/devin**：屏幕不可见意味着审批框、信任屏全都看不见，实质只剩静默门+黑名单词表+进程证据兜底，且每次放行会打一条 `capture 不可见` 的 warn——介意就请让 omp 用可见渲染形态，或换 hc transport。
- **静默门只反映输出静默**：不证明 agent 空闲（长编译间歇静默可误判闲；周期输出的 pane 误判忙）。
- **失守怎么发现**：relay stderr 的 skip 日志写明是哪道门拦的（审批词表 / 输入框识别失败）；`doctor` 的 queue 段 pending 只涨不消 + 连续同因 skip = 判定失效。要硬保证（审批态结构化识别）走 hc transport——`kind:permission` 是原生信号不是词表。

Tern 的输出静默和 `working=false` 不能证明空闲或安全；具体完成结果应以信箱回执为准。

Tern 忙碌信号来自 `tern inspect --json`（隔离实验，2026-10-30）：客户端 `0.9.8 (f21d9a3)`，受测 omp `18.14.0`；daemon 版本未取得。omp 任务期间观察到 `working=true`，回答后为 `false`；PowerShell 执行 30 秒等待任务、完成标记尚未出现（忙而静默）时观察到 `working=false`。尚未覆盖其他 Agent、审批/提问、其他渲染形态及 daemon 一致性；`working` 字段的内部来源也未查明，0.9.5–0.9.8 的逐版发布记录未取得。按当前证据，watcher 不把 `working` 接入投递判断。

`--block <int>` 与 `--hc-target <t7|name|machine/t7>` 互斥。变更已有绑定（换 pane/换 transport）默认拒绝，须显式 `--rebind`（防撞名静默改投）；同 target 重注册幂等，未绑定者首次绑定不受限。无 target 的重注册（改 kind 等）原样保留旧 transport 与绑定。旧版 `herdr` 0.9.x CLI transport（`--herdr-target` / `agentmsg_herdr.py` / `skills/herdr/`）已移除；旧库中 `transport='herdr'` 的行按未绑定处理，重注册时归一为未绑定的 `tern`。

## 消息已读与通知安全（2026-10-20）

- `read` 会将 `pending` 或 `delivered` 更新为 `read`，保留首次 `read_at`；`claimed` 仍受 watcher 认领保护。
- Tern 与 hc 两条通道共用的终端通知现在**只含可信消息 ID 与固定取信指引**，不再插入消息正文、主题、发件人或内容预览。
- `delivered` 只代表投递动作被终端接受，不代表已读；`read` 不代表任务完成，`done` 不代表 ANWG 的 WorkUnit.ACCEPTED。
- hc `hc get --json` 返回 JSON 无效或状态未知时 fail-closed。若提交超时仍可能已投递，收件方必须以消息 ID 去重，不能重复执行正式任务。
- 取信通知自带绝对 `--db` 的完整命令（`agentmsg --db … read <id>`，无 shim 时为 `python …/agentmsg.py --db … read <id>`），收件人在任何 cwd 执行都落到同一个库，不再依赖终端当时所在目录。
