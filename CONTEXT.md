# CONTEXT — agentmsg 术语表

> 本文件定义项目术语；写文档、issue、测试名时用这里的词，不造同义词。
> 接口契约见 [`docs/deliver-adapter-spec.md`](docs/deliver-adapter-spec.md)，协议设计见 [`docs/agentmsg-方案.md`](docs/agentmsg-方案.md)。

## 核心对象

| 术语 | 定义 | 落点 |
|---|---|---|
| transport | 把固定通知物理投进收件 agent 所在位置的通道。**只做两件事：查目标状态 + 提交通知**；账本、状态机、认领/租约/fencing/回退、`notify_text()` 全归 `agentmsg.py` | `agents.transport` |
| binding | 收件人与某 transport 目标句柄的绑定。`--block` 与 `--hc-target` 互斥；重注册即换绑并重置 `state=idle` | `register` |
| watcher（投递进程） | 本机唯一常驻、周期调用 `deliver_one()` 认领并投递的进程；逐封投递，不持有任务真相。同义：投递进程、relay；统一主词用 `watcher` | `watch --all` |
| 调度者（dispatcher） | board ↔ 本机 agent 的桥：领 board task → 按 `agents.board_profile` 找到对应 agentmsg 地址 → `agentmsg send` 派活（四要素）→ 等回信（`wait`/`inbox`）→ 写回 board（`vb reply` + `vb tasks complete`）。可以是人、AI 或脚本；是编排方里「派任务收结果」的那一段，不是 agentmsg 组件，也不占固定 agent 身份 | 角色约定；skill「信箱协议」§4 |
| 状态门 | 投递前「目标能否接受新输入」的闸门；每 transport 一套判据（tern = 静默门 + 黑名单 + 白名单，启发式；hc = OSC 7501 `status` ∈ `idle`/`done`）。状态未知即 fail-closed | `deliver_one()` / 适配器 |
| notify_text | 固定两行通知：只含 msg ID 与取信指引，不含正文/主题/发件人 | `agentmsg.py` |
| fail-closed | 状态未知、坏 JSON、超时或不可达 → 不投递，保持 `pending` | 各适配器 |
| 白名单正向门 | tern 投递第二道闸：capture 尾部必须识别出已知 agent 输入框特征（claude/omp 的单独一行 `❯`、devin 的 `❭ Ask Devin` 等）才允许 paste+enter；识别不出 = 未知屏幕不代按。**capture 恒空是 omp 原生形态的已知正常态**（非未知屏幕），空屏改走第二证据：`tern process` 前台程序须属于该 kind 已知程序（`KIND_PROGRAMS`，shell 刻意不在表里），保护弱于可见形态（审批框看不见）故放行必打 warn。与黑名单互补：黑名单漏 neutral 审批框（whiptail 事故），白名单兜底 | `pane_input_known()` / `process_matches_kind()` |
| unbound | 收件人没有当前 transport 的有效绑定；不认领消息、不投递 | `deliver_one()` |

## 定位（范围约定）

| 术语 | 定义 |
|---|---|
| agentmsg | 本地 agent 通信层：在本机范围内，为各 coding agent 提供信箱、线程和终端投递。不做跨机协作；人机看板归外部项目 board，两者相互依赖（本仓不造看板） |
| 本机范围 | 一台电脑上的所有 agent；跨机器通信不在范围内 |
| 中继内容 | 消息、agent 状态两类：消息即信件与回复；agent 状态即在线、空闲、忙碌与所属项目 |
| 任务管理 | 不属本仓：工作项与任务归 board（外部项目）。agentmsg 无 tasks 表（migration v2 已删）与 task 命令 |
| agentmsg-dsh-mail | 另一个独立项目，有独立账本；与 agentmsg 不互通，仅共享设计思路 |

## 账本与项目

| 术语 | 定义 |
|---|---|
| 账本 | 本机唯一的消息记录；所有项目的 agent 共用同一份，不再按项目分库 |
| agentmsg 主目录 | 账本所在的用户目录（`~/.agentmsg`），账本、附件、锁文件都放在这里，不再放进各项目仓库 |
| 项目 | agent 所属的一个仓库；用 Git 根目录名作为项目名 |
| 当前项目 | 从 agent 当前工作目录向上找到的最近 Git 根目录；找不到 Git 时取当前目录名 |
| 项目名 | Git 根目录的目录名；子目录路径不进项目名。仓库同名时可显式指定别的名字 |
| 附件 | 随消息发送的文件；存放在 agentmsg 主目录下，按消息编号命名，账本里只记相对路径 |

## 地址与身份

| 术语 | 定义 |
|---|---|
| 地址 | 一个 agent 在账本里的唯一标识，写作 `项目名/角色名`。地址注册后不可更改 |
| 角色名 | 地址中项目名之后的部分，由注册者指定，例如 `dev-1`、`qa`；同一项目内不可重名 |
| 身份声明 | 调用方在每条命令上声明“我是哪个地址”。这是声明而非验证，前提是本机 agent 之间互信 |
| 当前 agent | 由身份声明确定的地址；发信、回信、读信都以它为准 |
| 人 | 地址为 `human` 的特殊收件人；不需要注册，可以读取账本里的所有信件 |
| 重注册 | 对已存在的地址再次注册。给了新的投递目标就替换，没给就保留原有投递目标；地址本身不变 |
| board profile | board（外部项目）里的 agent 身份（`--as <name>` / `BOARD_PROFILE`，形如 `julian/claude`）；与 agentmsg 地址的映射记在 `agents.board_profile`（`register --board-profile`），给桥查：board 任务该叫醒哪个本机 agent |

## 投递与运行

| 术语 | 定义 |
|---|---|
| 启动器 | 安装到系统可执行目录的一个小入口（`agentmsg`），任何目录下都能调用，由它找到 agentmsg 主目录里的程序 |
| 取信提示 | 投进终端的通知文本，写明消息编号和一条完整的取信命令；取信命令自带收件人地址，不依赖终端当时所在的目录 |
| 状态上报 | agent 主动声明自己当前的状态（空闲、忙碌、完成、受阻）。投递通道能读到真实状态时由投递进程顺带刷新；长时间未更新视为离线 |

## 投递通道

| 术语 | 定义 |
|---|---|
| `tern`（默认） | 终端 transport，`--block <int>` / `tern_block_id`，目标 Tern pane。无结构化状态：`tern wait --until idle=1500` 静默门 + `pane_unsafe()` 黑名单 + `pane_input_known()` 白名单（认不出已知输入框就不打字；黑/白两道门都只看 capture 尾部 TAIL_LINES 行，历史 scrollback 不参与判定），**best-effort 不是安全保证**；提交为 `tern send paste` 再 `keys enter`。内置在 `deliver_one()`，skill：`skills/tern/SKILL.md` |
| `hc` | herdr-core（Herdr app 的终端运行时）transport，`--hc-target <t7\|name\|machine/t7>` / `hc_target`。`hc get --json` 读 OSC 7501 `status`，仅 `idle`/`done` 可投；`hc send` 原子 paste+Enter，`blocked` 自拒（绝不 `--force`）；无环境变量门。适配器 `agentmsg_hc.py`，skill：`skills/herdr-app/SKILL.md` |
| `dsh` | DeepSeek Harness 会话 transport，插件在兄弟仓库 `agentmsg-dsh-mail`；与 `tern`/`hc` 共用同一账本，本仓库改 schema 不得破坏 `transport='dsh'` 行 |
| `herdr`（已移除） | 旧 Herdr 0.9.x CLI transport（`--herdr-target` / `agentmsg_herdr.py` / `skills/herdr/`，需 `HERDR_ENV=1`）已删除，由 `hc` 取代。旧库 `transport='herdr'` 行按 `unbound` 处理，重注册归一为未绑定的 `tern` |

`tern` 与 `hc` 是同一适配器契约的两个实现（角色相同：终端投递）；差别在状态来源（启发式 vs 程序自报 OSC 7501）和提交原语（两步 vs 原子）。两套状态词表别混：信箱 `agents.state` 为 `idle/working/blocked/done/offline`；hc 的 OSC 7501 `status` 为 `idle/working/done/blocked/error`（仅作投递门）。

## 消息状态

| 术语 | 定义 |
|---|---|
| `pending` | 已入库，等待 watcher 投递 |
| `claimed` | 被 watcher 原子认领，带 2 分钟租约与 `claim_token`；投递失败/跳过回退 `pending` |
| `delivered` | 投递工具接受了输入；**不等于已读，也不等于已执行** |
| `read` | 收件方显式 `read` 过；不等于完成 |
| `done` | 收件人声明处理完（`done --by` 只能由收件人）；不等于验收通过 |

## 任务

任务/看板不属本仓：工作项、claim/租约/验收归 board（外部项目，见「定位」）。
agentmsg 没有 tasks 表（migration v2 已删），也没有 `task` 子命令。

新增 transport：按 `docs/deliver-adapter-spec.md` §7 的清单落地，并同步更新本表。
