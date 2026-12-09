---
name: herdr-app
description: "在 Herdr app（herdr-app + herdr-core 的 hc）里用 agentmsg 项目信箱跨 agent 发信、等待与回执，并编排 app 内的 agent。当用户提到 herdr-app、hc、herdr-core、在 Herdr 里开/催/收 agent，或要求把信箱接到新版 Herdr 时使用。只对接新版；旧版 herdr 0.9.x CLI 用 /herdr。"
---

# Herdr app（herdr-app + hc）· agentmsg 信箱

**两套程序，一条边界**：`herdr-app` 是窗口——空间、标签、布局、mod；`hc`（herdr-core）跑所有终端和 agent，负责消息、状态与生命周期。`herdr-app --skill` 管「人看到什么」，`hc --skill` 管「agent 干什么」。agentmsg 的投递只走 `hc`。旧 `herdr` 0.9.x CLI 是另一个产品（本机可能并存），它的 `agent get/prompt` 与 `HERDR_ENV=1` 不适用于这里；那条路径用 `skills/herdr/SKILL.md`。

**权威以实时为准**：`hc --skill` 与 `hc <命令> --help` 随安装版本更新，是命令、参数和状态语义的唯一权威；`~/.config/herdr-app/AGENTS.md` 与 `herdr-app --skill` 是窗口、布局和 mod 的权威，app 每次启动重写，别编辑。本 skill 只写它们不承载的约定：信箱绑定、投递闸门、去重与话术。

## 0. 开工

1. `hc --version`，再 `hc ls --json` 拿到本机 core 的真实终端清单。core 不可达就停下告知用户，地址只从输出里读。
2. 读 `hc --skill`（本版本手册）。只有要改窗口视图时，才读 `herdr-app --skill` 与 `~/.config/herdr-app/AGENTS.md`。
3. 在项目根目录执行 `python agentmsg.py init`，再 `python agentmsg.py register <我> --kind agent`。信箱按 cwd 隔离在 `.agent-mail/mail.db`，操作别的项目要 `--cwd` 过去或用 `--db` 指过去。

完成判据：`hc ls --json` 列出真实地址，且 `agentmsg agents` 里能看到自己的注册名。

## 1. 绑定：岗位名 → hc 地址

- 地址从 `hc ls --json` / `herdr-app ls` 读：`t7`、名字、远程的 `machine/t7`。`$HC_TERMINAL_ID` 是**自己**的终端地址；app 的 `pane` id 不是 hc 目标。
- 注册：`python agentmsg.py register dev-1 --kind claude --hc-target <地址>`。名字用岗位代号（`dev-1`/`qa-1`，角色即标签），`kind` 只记程序；寻址一律查 `agents` 注册表，地址不进话术。
- **绑定只由编排方建立**：地址从 `hc ls --json` 取得后顺手注册，agent 不自探测；`register` 即换绑、state 重置 idle（方案 §5.6、§10.3）。
- 新开 agent：`hc run --bg --name <名字> --cwd <项目> -- <agent 程序> "首个任务"`——首任务放进 `run`，给正在启动的 agent `send` 可能丢。要让人在窗口里看见，才用 `herdr-app do tab.new --argv '["claude"]' --task "..."`。
- 终端重启或换地址后，重新 `hc ls --json` 并 `register --hc-target` 重绑；旧地址不复用。

完成判据：`agentmsg agents` 里每行 `transport=hc`，且 `hc_target` 能在 `hc ls --json` 里找到。

## 2. 投递：watcher 的闸门

```bash
python agentmsg.py watch dev-1 --once     # 或常驻：--interval 5
```

watcher 每轮做同一件事：原子认领一封 pending → `hc get <t> --json` 读 OSC 7501 的 `status` → 只有 `idle`/`done` 才 `hc send <t> <固定通知>` → `finalize` 落 delivered。它是调用 `hc` 的普通进程，通过 core socket 工作，不必待在 app 的 pane 里。这里读的是程序自报的 OSC 7501 状态（`idle/working/done/blocked/error`），与信箱自己的 `agents.state`（路由/心跳用，含 `offline`）不是一回事，别混用；词表对照见 `docs/observation-discipline.md` §4。

- 固定通知只含消息编号与取信指引两行（watcher 机器生成）；正文由收件 agent 自己 `python agentmsg.py read <id>` 取。正文、主题、发件人绝不注入终端。人工叫醒走 §3 的一行话术，两种形态不要混。
- `hc send` 是「粘贴文本 + 回车」的原子提交：程序启用 bracketed paste 时，两行固定通知作为一个 paste 块送达，中间换行不会提前提交。`blocked` 表示有人在等权限或提问——状态门先拦下、保留 pending，把界面交给用户裁决；即便检查后状态才变化，hc 也会拒绝提交（exit 9）。**`--force` 是绕过这道门的开关，永不使用**。
- `working`/`error`、状态为 null、JSON 损坏、命令超时或不可达：一律保留 pending 等下一轮（fail-closed）。
- `delivered` 只表示 hc 接受了输入；是否执行、是否完成，以信箱回执为准。

完成判据：消息 `status=delivered`，且收件 agent `read` 到了正文。

## 3. 回执与话术（三个 transport 共用）

- 请求-回执路径：收件方 `read <id>` → 干活并 `reply <id> "结果"` → `done <id> --by <我>`；结果回收走信箱，不靠 `hc read` 读屏（读屏是排障工具，见 `docs/observation-discipline.md`）。单向通知按本节的 UDP 语义条目走例外，不回信。
- 派活正文写四要素：做什么 / 完成后怎么交 / **谁消费后续回信** / 水位线与线程约定。脚本名、CLI、终端地址都不进话术，**也不写死 msg id**（发送时 id 还没定，收件方按通知里的 id 自己取信）。手工用 `hc send` 叫醒时只发一行：`有新消息：#<id>，请查收信箱，按信里说的做`。模板见 `docs/agentmsg-方案.md` §5.6。
- **单向通知（UDP 语义）**：`--kind notify` 发完即走，不 `wait`、不查回执；接收方 `read` 后不回信，可 `done <id> --by <我>` 清 pending。详见 `docs/agentmsg-方案.md` §5.4。
- **按消息 ID 去重**：提交超时或 watcher 重启可能带来重复通知；重复通知不是第二次任务授权。
- 收口用 `wait <我> --after-id <发出的 msg id> [--thread ...]`，水位线防跨任务串信。

## 4. 边界

- **消息不是任务授权**：信箱消息、`task` 与 `status`/`log` 只是协调记录，不等于正式的任务治理状态（见 `README.md`「消息已读与通知安全」与旧 `skills/herdr/SKILL.md` §0）。
- 不需要 `HERDR_ENV=1`（那是旧 herdr CLI 的约束）；新版也没有 `herdr agent get/prompt`。
- 远程机器：`hc run --on <machine>` 的 agent 地址是 `machine/t7`，投递照常；但信箱 DB 在项目 cwd，跨机器不自动共享。远程 agent 要能访问同一个 `.agent-mail/mail.db`（共享目录或各自 `--db`），否则用 `hc` 的报告通道而非信箱。
- 只清理自己开的终端（`hc kill`/`hc rm`）；`hc server stop/restart` 会影响用户所有终端，未经要求不执行。
- 三个 transport 共有：超时 ≠ 未送达、投递成功 ≠ 已处理、状态检查不是 OS 级权限隔离。完整清单见 `docs/deliver-adapter-spec.md` §8。

## 5. 验证与参考

- 冒烟：`python -B -m unittest tests.test_agentmsg_hc -v`（全 mock，不碰真实终端）；真实回环须在用户许可的临时终端做。
- 实时权威：`hc --skill`、`hc <命令> --help`、`herdr-app --skill`、`herdr-app commands`、`~/.config/herdr-app/AGENTS.md`。
- 仓库内：`docs/deliver-adapter-spec.md`（适配器契约）、`docs/observation-discipline.md`（读屏纪律）、`docs/agentmsg-方案.md` §5.4/§5.6、`skills/tern/SKILL.md`（黄金集 G1–G10，协议部分通用）、`skills/herdr/SKILL.md`（旧 CLI，勿混用）。
