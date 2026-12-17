---
name: tern
description: 用 tern CLI 编排终端：在 Tern 终端里开新 pane、并行跑命令、启动/驱动其他 coding agent（Claude Code、Codex 等）、等待完成、读取输出、监控事件。当用户提到 tern、开个 pane、分屏、后台终端、让另一个 agent 干活、并行 agent、盯任务输出，或要求操控 Tern 里的 pane 时使用。前提：本机装有 Tern 且至少一个窗口在运行。
---

# Tern 编排（tern CLI）

Tern 是多路复用终端：session → tab → block 三层，block 即 pane。`tern` CLI 通过 socket 与 daemon 通信，**不需要在 Tern pane 里运行**。

## 开始前

1. `tern ls --json` — 列出 sessions/tabs/blocks。失败 = 没有窗口在跑，停下告知用户。
2. **block id 只从 JSON 输出里读**（大整数，如 `25769803867`）。标题、程序名也能当 selector 但会撞名，脚本一律用 id。
3. `tern whoami` 在 pane 里返回身份链，在 pane 外返回本机身份（如 `OahMoa@OAHMOA (local)`）——它**不报错**，别拿它当"是否在 Tern 里"的判据。判据是 `$TERN_PANE` 指向的块出现在 `tern ls --json` 里；`$TERN_PANE` 为空 = pane 外，此时命令作用于「第一个窗口」，控制前先用 `tern ls --json` 确认那是用户想让你操作的窗口，有多个窗口时先问。
4. **开 tab 显式点名 session**：`tern new tab` 省略 SESSION 时落在「当前展示的 session」——用户正看着的那份活，常是别的项目。目标 session 按序取：用户点名的 → `$TERN_PANE` 所在 session → 与项目目录同名的 session（没有就 `tern new session <项目目录名> --cwd <项目目录>`）。新 tab 落在未展示的 session 时用户视图不变（0.9.45 实测），所以默认收在自己会话是安全的一侧。

## 开一个干活 pane

```bash
tern split --json <block-id> right --keep-open -- claude   # 返回 {"session":…,"tab":…,"block":…}，取 .block
tern focus <原block-id>    # split 会把焦点给新 pane，开完立刻还给用户
```

- `--keep-open`：程序退出后 block 不自动关。agent 块必加。
- `--cwd DIR` 指定目录；默认沿用调用方的。split 不建新 session/tab。
- 方向：宽 pane 用 `right`，窄/高 pane 用 `down`，避免连切出窄列。
- 普通命令不需要 agent 壳：`tern run <id> "just test"`（原子发送命令+回车）。

要整 tab（不是 split）时用 skill 目录的 `new-tab.sh`：它按上面的顺序挑 session，你只给目录和启动命令：

```bash
~/.agents/skills/tern/new-tab.sh --cwd "$PWD" --keep-open -- pi   # 输出的 .session 就是落点
```

- 脚本用 `$TERN_PANE` 和项目目录名判 session，从不取「当前展示的 session」；用例 `tests/test_tern_new_tab.py` 钉住这条。
- 用户点名的 session 优先；跨 session 派活只在用户点名时发生。

## 驱动一个 coding agent

> 只用于**没绑定信箱**的临时 pane。已绑定信箱的 agent：投递归 watcher（见「信箱协议」），不要手动 paste。

Tern 没有 agent 生命周期状态机，**你就是状态机**，固定三步节奏：

```bash
tern send <id> paste "Review the diff, report only actionable findings."  # paste 只粘贴不回车，多行安全
tern send <id> keys enter                                                 # 第二步：回车提交
tern wait <id> --until idle=2000 --timeout 60 || true                     # 静默 2s 判稳定；退出码 124=超时。--timeout 要显著低于 harness 工具上限（claude Bash 上限 600s）：600s 同点触发的 124 与真超时不可区分（实测 Background command failed 误报）；要长等就循环多次 60s
tern capture <id>                                                         # 必查！据此判定状态
```

capture 后判定：

- 出现**审批/提问框**（"Do you want"、`❯` 选项行、"allow"、"approve"、行首 `?` 等）：**不要发任何按键**，把界面内容报给用户决定。新目录的启动确认屏（claude 的「是否信任此文件夹」「Bypass 权限风险」，特征 `Quick safety check` / `I trust this folder` / `Yes, I accept`）同样算审批界面——watcher 会暂缓投递，由用户先确认。
- 出现完整回答且回到空闲提示符：完成，读结果交付。
- 仍在转圈/输出半截：回到 `wait` 继续等，直到 `--timeout`。

规矩：

- **每次 send 之前过状态门（两道）**：先 `tern wait --until idle=MS` 过静默门，再 `tern capture` 过黑名单词表 + 白名单输入框识别（认不出已知 agent 输入框特征就不打字）。三道都是启发式，**best-effort 不是安全保证**：中性文案审批框可绕过黑名单（whiptail 事故实证）；未知 TUI/新界面/shell pane 过不了白名单会停滞不投——停滞是设计选择（未知屏幕不代按），要结构化硬保证用 hc transport（`kind:permission` 原生信号）。
- `wait --until idle=MS` 是输出静默判定，不是 agent 回合语义；MS 不低于 1500，宁可多等。
- 超时 ≠ 没送达。先 capture 再决定，别盲发第二遍。
- 需要按键（esc、ctrl+c）用 `tern send <id> keys esc`，逻辑键名。
- 给 agent 起名没有专门机制，在对话里自己记录 `名字 → block id` 的映射并沿用。

## 读输出

```bash
tern capture <id>                  # 当前视口
tern capture <id> --scrollback     # 带回滚——长回答用这个
tern capture <id> --ansi           # 颜色/样式本身是证据时
tern process <id> --json           # 查这个块里跑的进程
```

**注意**：capture 空 ≠ pane 死了。2026-10-16 的交叉实验显示 tern 0.8.3 丢失部分 omp 帧，0.8.4 修复了所测场景；旧 daemon 遗留 session 仍可能为空。排查时检查版本与 `tern process <id> --json` 的 `foreground`；静默门只反映输出静默，绑定信箱的任务结果走信箱。

**omp 渲染形态也是可见性变量**（2026-10-21，tern 0.9.5 实测）：原生交互形态下帧不可见，TUI 形态可见。空屏时检查版本、渲染形态和进程，不据此判断任务完成或盲发第二遍。

**capture 使用纪律**：读屏用于超时、疑似卡住或检查审批；绑定信箱的任务，内容与完成回执走信箱，判活走 `tern process`，监控使用 `tern events`。未接信箱的直接任务按需 capture 读结果。静默不证明 Agent 空闲。机制见 `docs/observation-discipline.md`。

## 监控

`tern events` 持续输出 JSON 行直到中断。后台任务多时用它订阅，别轮询 capture。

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

- 消息不是任务授权：信箱消息、`task` 与 `status`/`log` 只是协调记录。
- **何时用谁**：人机看板与任务队列归外部项目 board（channels/threads/tasks：claim/租约/验收，人要看得见）；agentmsg 只做本机 agent 之间的通信与投递。需要人可见、跨机或长期跟踪的活儿去 board；本机 agent 之间的派活、回信、叫醒用 agentmsg。两边的 task 不要各建一份，工作项以 board 为准。
- 超时/失败 ≠ 未送达；投递成功 ≠ 已处理；状态检查不是 OS 级权限隔离。
- 绑定易碎：终端换 target（pane 换 block）后重绑；旧 target 不复用。
- 完整清单：`docs/deliver-adapter-spec.md` §8。

### tern 专属细节

- **绑定**（split 拿到 block id 后编排方一行注册，别让 agent 自探测）：

```bash
tern split --json <宿主id> right --keep-open --cwd <项目目录> -- claude --permission-mode bypassPermissions
tern run <新block-id> "python agentmsg.py register <名字> --kind claude --block <新block-id>"   # 未提交就补一次 keys enter
```

- 已存在的活 pane 不必 split：`agentmsg register <名字> --kind omp --block <现存id>`。
- **claude 建议 `--permission-mode bypassPermissions`**（实测全协议闭环：read→reply→done；默认 auto mode 的分类器不可用会卡权限门）。
- tern 状态门 = 静默门（`tern wait --until idle=MS`，MS ≥ 1500）+ 黑名单（`pane_unsafe`）+ 白名单（`pane_input_known`，认不出已知输入框就不打字）；黑/白门只看 capture 尾部 15 行。全是启发式，**best-effort 不是安全保证**；要结构化硬保证用 hc transport（`kind:permission` 原生信号）。
- 状态门不过 → 消息保持 `pending` 等下轮（可能反复 skip）；`tern wait` exit 124 = 疑似忙，其它非 0 = pane 已死（`dead`，需重绑）。
- `reply` 正文是**位置参数**：`agentmsg reply <id> "正文"`，没有 `--body`；长产物用 `--file`。
- 结果回收走信箱，不走 capture：任务里要求它 `agentmsg reply <id> --file 产物路径`，完成后 `agentmsg wait/inbox` 收取；capture 降级为按需排障工具（见「读输出」的 capture 使用纪律）。

#### omp 投递限制（实测，勿踩）

- **omp 静默门的边界**：输出静默不能证明 Agent 不在工作；屏幕可能不可读，审批文案检查也可能漏报。最小门不等于安全证明。
- **agentmsg 对空 capture 的处理**：omp 原生形态 capture 恒 0 字节是正常态。agentmsg 投递时若 capture 为空，不当作未知屏幕，改查 `tern process` 前台程序名——属于该 kind 已知程序（omp/claude/devin）才放行，且每次打 `capture 不可见` warn（这形态下审批框/信任屏全看不见，保护弱于可见形态；omp 退出掉回 shell 即不匹配、停投）。

## 收尾

- 只 `tern close <你开的id>`；**从不动用户的 block**（close 关不掉或需要强杀才 `tern kill`，且仅限自己开的）。
- agent 确认完成后关掉自己开的块；用户可能想看现场，就留着并说明。
- 不跑 `tern remote`/`tern register`/账号相关命令，除非用户明确要求。

## 已知边界

无 blocked/done 状态、无 kind 识别、无 agent 命名注册、无 `--skill` 自取入口——这些场景靠上面的「capture 判定约定」与人的判断兜底；凡涉及审批框等不确定界面，一律上报用户，不代按。

## 黄金集（实测可用序列，直接抄）

> 2026-10-16 在 tern 0.8.4 + omp/claude 上逐条跑通。信箱命令在任意 cwd 可执行（定位器自动落共享账本；legacy 项目库按其 cwd 向上查找沿用）。
> 已绑定信箱的 agent，投递交给 watcher（见「信箱协议」）；下面序列里的手动 `tern send paste` + `keys enter` 只用于没跑 watcher 或排障时。

### G1 给另一个 omp 发消息并收回执（全链路）

```bash
tern ls --json                                     # 找目标 block id（只认 JSON 里的 id）
tern process <id> --json                           # foreground=omp.exe → 活着
tern capture <id>                                  # 排障/检查已知审批文案；提示符本身不证明可投
tern wait <id> --until idle=3000 --timeout 120 || true
python agentmsg.py agents                          # 确认对方已注册；顺带看自己的发件人名在不在
python agentmsg.py register <我的名字> --kind agent  # 不在就注册，否则对方 reply 被拒
python agentmsg.py send <我的名字> <对方agent名> "任务：<做什么>。完成后回信到本消息。<四要素其余部分>"
tern send <id> paste "有新消息：#<通知里的id>，请查收信箱，按信里说的做"
tern send <id> keys enter
tern wait <id> --until idle=3000 --timeout 60 || true   # 长等循环多次，勿一次 600s（须低于 harness 上限）
python agentmsg.py read <回信id>                    # 主路径：信箱收回执（结构化、省 token）
tern capture <id> --scrollback                     # 仅怀疑卡住/要肉眼看现场时才看
```

### G2 绑定一个现存的活 omp（不 split）

```bash
tern process <id> --json                             # foreground 必须是目标 agent 程序
python agentmsg.py register <名字> --kind omp --block <id>   # 注册由编排方做，别让 agent 自探测
```

### G3 split 新 claude pane + 注册

```bash
tern split --json <宿主id> right --keep-open --cwd <项目> -- claude --permission-mode bypassPermissions
tern run <新id> "python agentmsg.py register <名字> --kind claude --block <新id>"   # 未提交就补 keys enter
tern focus <宿主id>    # 焦点还给用户
```

### G4 capture 为空的排查序列

```bash
tern --version                        # 0.8.3 曾丢 omp 帧（0.8.4 修复所测场景）；旧 daemon 遗留 session 仍会空
# omp 渲染形态是可见性变量：原生交互模式可能 0 字节；先确认 omp 形态与 tern 版本
tern process <id> --json              # 1) 活没活：foreground
tern wait <id> --until idle=3000      # 2) 输出是否静默；静默不证明干完，仅作为停止等待的参考
tern capture <id> --scrollback --ansi # 3) 换变体再试
# 仍空 → 接了信箱的任务走信箱回收；未接信箱的按需读输出/人工确认，别盲发第二遍
```

完成判定以任务自身证据为准：绑定信箱的看回执，直接任务按需读输出后由人判断；静默只说明没有输出。

### G5 验证信箱链路是否通（最小回环）

```bash
python agentmsg.py register <我的名字> --kind agent
python agentmsg.py send <我的名字> <对方名> "任务：回一条确认消息证明信箱链路可用。完成后回信到本消息。"
tern send <对方block> paste "有新消息：#<通知里的id>，请查收信箱，按信里说的做"
tern send <对方block> keys enter
tern wait <对方block> --until idle=3000 --timeout 120 || true
python agentmsg.py inbox <我的名字>     # 看到 reply → 链路通
```

### G6 新项目冷启动

```bash
python agentmsg.py init                          # 按定位器建库（默认 ~/.agentmsg/mail.db）；仅 legacy 项目库才把 .agent-mail/ 加 .gitignore
python agentmsg.py register <我的名字> --kind agent
# 接下来：G2/G3 绑定 agent，G1 派活
```

### G7 收尾清理

```bash
# 只关自己开的块（对话里记 名字→block id 映射）
tern close <id>            # 关不掉才 tern kill <id>，且仅限自己开的
tern ls --json             # 确认块消失；焦点被抢就 tern focus <原block>
```

### G8 长任务等待与防串信

```bash
tern wait <id> --until idle=3000 --timeout 60 || true    # 超时≠没干完，先 capture 再决定；要长等循环多次 60s（--timeout 须显著低于 harness 工具上限，否则 124 与真超时不可区分）
python agentmsg.py wait <我的名字> --after-id <我发的msg id> --thread <thread-id> --timeout 60
# ⚠ 实测：不带 --after-id 会立刻返回线程里的旧信；--thread 只等指定线程，防跨任务串信
```

### G9 多 agent 并行 fan-out（双发双收）

```bash
# 先按 G2/G3 绑定两个 agent；确认各自准备接收输入，静默和审批词表均非安全保证
python agentmsg.py send <我> <agentA> "任务A…"     # 不带 --thread → 各自新线程，天然隔离
python agentmsg.py send <我> <agentB> "任务B…"
tern send <blockA> paste "有新消息：#<idA>，请查收信箱，按信里说的做"
tern send <blockA> keys enter
tern send <blockB> paste "有新消息：#<idB>，请查收信箱，按信里说的做"
tern send <blockB> keys enter
python agentmsg.py wait <我> --expect 2 --after-id <最后发出的msg id> --timeout 300   # 双回信齐了才返回
```

### G10 task 派单三件套（task new → 通知 → done）

```bash
# ⚠ 实测：task new --assign 只插行不通知，必须配一条信箱消息把 agent 叫醒
python agentmsg.py task new "任务描述" --assign <agent>
python agentmsg.py send <我> <agent> "分派 task <id>（task list 可查）。完成后把 task 标记 done，并回信本消息一句话结果。"
tern send <block> paste "有新消息：#<msgid>，请查收信箱，按信里说的做"
tern send <block> keys enter
python agentmsg.py wait <我> --after-id <msgid> --timeout 300
python agentmsg.py task list        # state=done + 产物文件在，才算闭环
```
