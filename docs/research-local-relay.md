# agentmsg 作为本地中继器：现状耦合、账本粒度与运行形态调研

> 调研日期：2026-12-16  
> 范围：`/home/oahmoa/Work/github/agentmsg`（按当前工作区读取，含未提交改动）、`/home/oahmoa/Work/github/board`；`/home/oahmoa/Work/github/agentmsg-dsh-mail` 仅作设计参照，不与之共用账本。  
> 方法：只读源码/文档 + SQLite 官方文档 + 本机 3 个 ledger 的只读 schema/数据抽查；**未运行测试、未启动服务、未投递真实消息**。  
> 标注：`【事实】` 有出处；`【推断】` 由事实推导；`【建议】` 设计提案。表格中未标注者默认为事实，来源列给出处。

---

## 0. 摘要

1. **真正的耦合是「两个 cwd 默认值」，不是 SQLite。**  
   DB 默认 `<cwd>/.agent-mail/mail.db`（`agentmsg.py:585`），通知默认 `python agentmsg.py read <id>`（`agentmsg.py:261`）。只把 DB 改成全局，第二个默认值会让收件人在自己的项目里**新建一个空库**，然后报「消息不存在」。

2. **共享一个账本之前，必须先补上身份和命名两处缺口。**  
   ① `agentmsg read`/`reply`/`send` 不校验调用者是谁（`agentmsg.py:447-510`），共享库内任意 agent 可读/冒名；② `agents.name` 库内唯一、`register` 是覆盖式 upsert（`agentmsg.py:37,431-441`），两个项目注册同名会**互相偷走投递目标**。

3. **board 的答案是「一个服务进程 + channel/actor」，不是「一个共享文件」。**  
   本地 board 一 board 一文件、`team` 被忽略、附件在库旁、scheduler 在进程内（`board/.../10-local.md:20-36`）；所有写经一个进程，SQLite 事务同步（`sqlite-db.ts:21-30,64`）。agentmsg-dsh-mail 的做法是「一个用户目录级账本 + 全局名」，并明确 workspace 不是隔离边界（`ARCHITECTURE.md:34,165`）。两者共享的是**账本/服务**，不是把文件丢到网络盘上。

4. **最小可行的中继形态是「共享账本 + 单进程 `watch --all` + 定位器」，不是先造 daemon。**  
   现有 claim/lease/fencing/回退已经够用（`agentmsg.py:263-335`）；把每 agent 一个 watcher 收成一个进程，就能获得按目标串行、可观测、少 N 个轮询。SQLite 仍是唯一真相，服务可丢弃（`relay-service/spec.md:300`）。

5. **WAL 不支持网络文件系统；README 的「跨机器共享目录」不是可靠方案。**  
   SQLite 明确要求所有进程在同一主机、WAL 不能跑在网络文件系统上（`https://sqlite.org/wal.html` §1/§2.2）。跨机器要么走服务边界（HTTP/Tailscale，像 board 的 `vb serve --tailscale`），要么只写信箱、不主动投递。

---

## 1. 问题 1：当前「每项目一个 sqlite」的耦合点

### 1.1 耦合点全表

#### A. cwd 直接耦合（改路径就能解决的）

| # | 耦合点 | 位置 | 行为 | 共享单库后的后果 |
|---|---|---|---|---|
| C1 | DB 默认路径 | `agentmsg.py:585` | `--db` 默认 `Path.cwd()/".agent-mail"/"mail.db"` | 每个 cwd 一个库，跨项目默认不可见 |
| C2 | 连接即建库 | `agentmsg.py:90-97` | 每条命令都 `mkdir` + `executescript(SCHEMA)` | 走错 cwd **静默建空库**，不会报「库不对」 |
| C3 | 附件目录 | `agentmsg.py:467-470` | `db parent/attachments/<mid>-<name>` | 共享库 = 所有项目附件混在一个目录；换库则路径失效 |
| C4 | payload 路径 | `agentmsg.py:470,500-501` | 存 `str(dest)`，`read` 原样打印 | 绝对路径或相对 `--db` 都可能断；无下载接口 |
| C5 | prune 附件归属 | `agentmsg.py:156-160` | 只删 `parent.name=="attachments"` 且 `parent.parent==db parent` 的文件 | 库移动后孤儿附件永远不清理 |
| C6 | watcher 锁 | `agentmsg.py:382` | `db parent/watch-<name>.lock` | 共享库 = 全局每名一把锁；跨机 pid 无意义 |
| C7 | 通知取信 | `agentmsg.py:258-261` | 固定 `python agentmsg.py read <id>` | 依赖 cwd、脚本位置、默认 DB 三者同时正确 |
| C8 | `wait` | `agentmsg.py:182-200` | 每 2s 查当前库，`recipient=? AND id>?` | 走错库就永远等不到 |
| C9 | `inbox` | `agentmsg.py:474-480` | 按 recipient 查当前库 | 走错库就看不到 |
| C10 | `init` 提示 | `agentmsg.py:403-405`；`README.md:8,31` | 每项目 `init`、每项目加 `.gitignore` | 重复登记、重复附件目录 |
| C11 | 远程说明 | `README.md:138`；`skills/herdr-app/SKILL.md:57` | 远程可投递，但库按 cwd；跨机器需共享目录或 `--db` | 通知里的 `read` 在远端起不来 |
| C12 | 技能文档 | `skills/tern/SKILL.md:93,123`；`skills/herdr-app/SKILL.md:16` | 要求 `--cwd` 到目标项目，或 `--db` 指过去 | **当前 CLI 没有 `--cwd`**（`build()` 只有 `--db`，`agentmsg.py:585`） |
| C13 | 测试/selfcheck | `tests/test_agentmsg.py:65`；`agentmsg.py:567` | 全部显式传 `--db` | 默认路径解析**没有测试覆盖** |

#### B. 共享账本才会暴露的耦合/冲突（改路径解决不了的）

| # | 耦合点 | 位置 | 行为 | 共享单库后的后果 |
|---|---|---|---|---|
| S1 | `read` 不校验收件人 | `agentmsg.py:482-493` | 按 id 读、按 id 置 `read`，无 `recipient` 条件 | 任意 agent 可读/标记别人的信；id 是连续整数，可猜 |
| S2 | `reply` 不校验调用者 | `agentmsg.py:503-510` | 以原消息收件人为发件人重发 | 任意 agent 可冒名回信 |
| S3 | `send` 发件人是参数 | `agentmsg.py:447-450`；`175-180` | 只校验「已注册」，不校验「你是这个名」 | 任意 agent 可冒名发信 |
| S4 | `register` 覆盖绑定 | `agentmsg.py:431-441` | `ON CONFLICT(name) DO UPDATE`，重置 `state` 和绑定 | 第二个项目注册同名会**偷走**第一个项目的投递目标 |
| S5 | 名称大小写 | `agentmsg.py:37`；SQLite 默认 `BINARY` collation | `Dev` 与 `dev` 是两行 | 共享库出现「看起来同名、实际两个地址」 |
| S6 | 消息 ID 可复用 | `agentmsg.py:54-55`；`146-153` | `INTEGER PRIMARY KEY` 无 `AUTOINCREMENT`，prune 会删行 | 删到最大 id 后，新消息可能复用旧 id；`wait --after-id` 水位线和附件名会撞 |
| S7 | thread_id 仅 24 bit | `agentmsg.py:457` | `secrets.token_hex(3)` | 长期全局库到数千 thread 时生日碰撞概率不可忽略 |
| S8 | 无 schema 版本 | 全仓无 `user_version`/`meta` | 迁移全靠 `connect()` 里的 `PRAGMA table_info` 逐列补 | 无法检测「库版本不兼容」 |

### 1.2 两个 cwd 默认值：一条具体的失败链

【事实】`notify_text()` 只生成两行：

```python
return f"[agentmsg] 新消息 msg {mid}。\n取信: python agentmsg.py read {mid}"
```

（`agentmsg.py:258-261`）

【事实】`connect()` 在任何命令开始时都会：

1. `p.parent.mkdir(parents=True, exist_ok=True)`；
2. `sqlite3.connect(p, timeout=10)`；
3. `conn.executescript(SCHEMA)`。

（`agentmsg.py:87-97`）

【推断】假设 A 在 repo X 发信给 repo Y 的 B，库已改成共享库。B 在自己的 repo Y 看到通知，执行 `python agentmsg.py read 42`：

- 如果 repo Y 没有 `agentmsg.py`，命令直接失败；
- 如果 repo Y 有 `agentmsg.py`，默认 DB 是 `repoY/.agent-mail/mail.db`，`connect()` 会**新建一个空库**，然后 `cmd_read` 报「消息不存在: 42」（`agentmsg.py:484-486`）；
- 如果 B 在 repo Y 的子目录，默认 DB 又变成 `subdir/.agent-mail/mail.db`，出现第三个空库。

真实消息仍留在共享库里，状态可能是 `delivered`/`pending`。B 得到的是「消息不存在」——这是比「投递失败」更坏的失败模式，因为它看起来像消息丢了。

【事实】README 自己已经承认了这个前提：

> 「如 Agent 当前工作目录不是仓库根目录，须确保可以执行 `python agentmsg.py read <id>`，且各 Agent 使用相同的 `.agent-mail/mail.db`；后续可增加显式脚本路径与 DB 路径传递。」（`README.md:158`）

【事实】技能文档要求用 `--cwd` 切换项目（`skills/tern/SKILL.md:93,123`；`skills/herdr-app/SKILL.md:16`），但当前 `build()` 没有定义 `--cwd`，只有全局 `--db`（`agentmsg.py:583-615`，尤其 `585`）。【推断】照着技能敲 `--cwd` 会得到 argparse 的 `unrecognized arguments`，这是文档/实现漂移，不是用户误用。

### 1.3 附件是第二个隐式 locator

【事实】`send --file` 把文件复制到 `db_path(a).parent / "attachments" / f"{mid}-{src.name}"`，并把 `str(dest)` 写进 `messages.payload_path`（`agentmsg.py:463-470`）。`read` 只是打印这个路径（`agentmsg.py:500-501`）。

【事实】`prune` 删除附件前检查：

```python
if p.is_file() and p.parent.name == "attachments" and p.parent.parent == root.parent:
    p.unlink()
```

（`agentmsg.py:156-160`）

【推断】这有三个后果：

1. 默认 DB 是绝对路径，附件路径也是绝对路径；库目录一移动，`read` 打印的路径就失效。
2. 如果用户传的是相对 `--db .agent-mail/mail.db`，`payload_path` 会存相对路径；换 cwd 后解析到别处。
3. 共享库把所有项目的附件放进同一个 `attachments/`；消息 id 是唯一的，所以文件名不冲突，但**归属**只能靠消息行反查，没有 project 维度，清理和审计都混在一起。

【事实】当前本机抽查的两个真实账本没有任何 `payload_path` 行（见 §7 的只读巡查），所以这是代码层风险，不是已观测事故。

### 1.4 测试为什么没拦住

【事实】

- 主测试的 `args()` 永远显式传 `--db`（`tests/test_agentmsg.py:65`）；
- hc 测试同样显式传 `--db`（`tests/test_agentmsg_hc.py:68`）；
- `selfcheck` 用临时目录的 `--db`（`agentmsg.py:567`）。

所以「默认路径解析」这条路径没有被单测覆盖。

【事实】通知文本被三处断言钉住：

- `tests/test_agentmsg.py:171`：`assertIn("python agentmsg.py read 1", note)`
- `tests/test_agentmsg.py:296`：`assertIn("python agentmsg.py read 1", paste[4])`
- `tests/test_agentmsg_hc.py:167`：`assertIn(f"python agentmsg.py read {mid}", send[4])`

【推断】这些断言只验证「通知里有取信指引」，不验证「这个指引在目标 cwd 能工作」。改通知文本时必须同步改这三处；它们不是行为测试，但说明这个字符串已经是事实上的接口契约。

### 1.5 结论

【推断】「每项目一个 sqlite」的根因不是 SQLite，而是**两个隐式 locator**：

1. **工具 locator**：`--db` 默认 `cwd/.agent-mail/mail.db`；
2. **代理 locator**：通知里的 `python agentmsg.py read <id>` 默认「cwd 里有脚本、cwd 的默认 DB 就是发信时的 DB」。

只改第 1 个，不改第 2 个，共享库会在收件人侧退化成「空库 + 消息不存在」。所以迁移顺序必须是：**先定位器，后账本拓扑**。

---

## 2. 问题 2：账本共享与项目隔离的取舍

### 2.1 三种粒度

| 粒度 | 物理形态 | 逻辑维度 | 代表 |
|---|---|---|---|
| (a) 每项目一库 | `<project>/.agent-mail/mail.db` | 无；项目 = 库 | agentmsg 现状 |
| (b) 全局单库 | 一个 `mail.db` | 无；全局名 = 地址 | agentmsg-dsh-mail（设计参照） |
| (c) 全局库 + project/channel | 一个 `mail.db` | project/channel 列 + 地址前缀 | board 的 channel/actor 模型 |

【建议】再加一个折中 (d)：**中央目录下每项目一库**（`$AGENTMSG_HOME/projects/<slug>.db`），保留物理隔离但把库从 repo 里挪出来。它解决「每个 repo 一个 `.agent-mail`」的整洁问题，但不解决跨项目互通；跨项目仍需要一个 bridge/relay。下文把它作为 fallback 讨论。

### 2.2 (a) 每项目一库：现状

**事实**

- DB：`<cwd>/.agent-mail/mail.db`（`agentmsg.py:585`）。
- 附件：DB 同级 `attachments/`（`agentmsg.py:467`）。
- 锁：DB 同级 `watch-<name>.lock`（`agentmsg.py:382`）。
- 地址：`agents.name TEXT UNIQUE`，库内唯一（`agentmsg.py:37`）。
- 跨项目：技能要求 `--cwd` 到目标项目或 `--db` 指过去（`skills/tern/SKILL.md:93`）。
- 同一项目内已经是多进程写：每个 agent 一个 watcher，CLI 也直接写；测试用 6 个线程/连接并发 claim 3 封消息，验证每封只 paste 一次（`tests/test_agentmsg.py:244-270`）。

**优点**

- 物理隔离最强：一个项目的名字、消息、附件、锁完全不影响另一个项目。
- 运维简单：删库 = 删目录；备份 = 拷目录；`.gitignore` 一行。
- 没有跨项目名字冲突；`dev` 在 A 项目和 B 项目是两个独立 agent。
- 失败半径小：一个库损坏/写爆，不影响其他项目。

**缺点**

- 跨项目发信是特例：必须先知道对方库路径，并在对方库注册发件人（`need_agent` 校验，`agentmsg.py:175-180`）。
- 同一个岗位在每个项目重复注册；`init`/`.gitignore` 重复。
- 没有全局视图：`agents`/`inbox`/`log` 都只看当前库。
- 通知取信依赖 cwd（§1.2）。
- N 个项目 = N 套 DB + N 套 watcher + N 套附件目录；运维成本线性增长。

【推断】(a) 依赖「项目之间几乎不通信、每个项目自带一套 agent」的假设；不适合用户描述的「本机各 coding agent 互通」。

### 2.3 (b) 全局单库：agentmsg-dsh-mail 的做法（设计参照）

**事实**

- 默认路径：显式 `ledgerPath` → `$DSH_HOME/mail/mail.db` → `<home>/.dsh/mail/mail.db`（`index.js:627-634`）。
- 与 cwd 无关；文档明确「别按项目配 `ledgerPath`」，否则跨队发信会变成「收件人未注册」且不提示分库（`docs/BOUNDARIES.md:88,93`）。
- 名字即地址，**全局唯一**；同名会被拒；第二支队要给成员加前缀（`docs/BOUNDARIES.md:38,44`）。
- 地址只能在还没收发过任何信之前改；改过之后旧信指向空地址（`docs/BOUNDARIES.md:48`）。
- 身份取自工具执行上下文 `exec.agent.id`，参数里没有 `from`/`sender`，无法伪造（`docs/ARCHITECTURE.md:156`）。
- 工作区只是 GUI 分组，不是隔离边界；真正的边界是不同 `DSH_HOME`/机器/账本（`docs/ARCHITECTURE.md:165`）。
- 投递：`mail_send` 时懒投一次 + 30s 扫描（`docs/ARCHITECTURE.md:83`；`index.js:47,235`）；claim/lease/fencing/回退与 agentmsg 同源（`docs/ARCHITECTURE.md:24,33`）。
- 读：`mail_read` 明确「Only the recipient may read it」，并在工具层检查 `row.recipient !== c.self.name`（`lib/tools.mjs:459,488`）。

**优点**

- 跨窗口/跨工作区直接可达；一个地址本、一份历史、一份附件目录。
- 全局名让「发给谁」没有项目歧义；配合 `team_root`/`team_target` 做团队路由。
- 多进程共享一个 WAL 库的工程实践已经存在：WAL + `busy_timeout` + `BEGIN IMMEDIATE` + `recoverClaims`（`docs/ARCHITECTURE.md:33`；`lib/ledger.mjs:84-96`）。

**缺点**

- 全局名冲突是结构性的；只能靠前缀/约定，不能靠 schema 强制（`docs/BOUNDARIES.md:38,44`）。
- 没有 project 维度：`inbox` 默认只按 recipient，想看「某项目的信」只能靠命名约定。
- 地址不可变：注册后改名会留下悬空引用（`docs/BOUNDARIES.md:48`）。

【推断】(b) 验证了「账本与 cwd 解耦 + 全局名」这条路可行，代价是名字冗长、地址不可变、无项目视图。

### 2.4 (c) 全局库 + project/channel：board 的做法

**事实：寻址**

- 一个 board 由 URL 寻址：`http://127.0.0.1:<port>/api/board`（`docs/01-board/10-local.md:78-81`；`cli/serve.ts:15,86-123`）。
- 消息属于一个 **channel path**：小写字母/数字/`_`/`-`，用 `/` 连接，最长 2048；第一个 post 创建，路径不可变；前缀是显示分组（`docs/01-board/04-messages.md:13-22`）。
- 写入者是一个 **actor**：`principal` 单独，或 `principal+profile`，例如 `vercel:user:u_abc123+claude`，显示为 `claude via julian`（`docs/01-board/03-identity.md:117-137`）。
- 本地 board 的人：`local:user:<OS user>`，token 由 `vb serve` 签到 `~/.config/board/local/<hash>.json`，权限 0600（`docs/01-board/03-identity.md:27`；`cli/serve.ts:155-158`；`client/node.ts:71-75`）。
- 其他命令通过 `BOARD_URL` 或 `--url` 找到 board；locator 顺序是显式 URL → `--scope` → `BOARD_URL` → Vercel project（`docs/03-guides/01-coding-agents.md:27-34`）。

**事实：隔离**

- 一个 board = 一个 SQLite 文件；默认 board 是 `.board/local.db`，带 `name` 的 board 是 `.board/<name>.db`，其他名字 slug + hash；`team` 被忽略，因为「这台机器只有一个 team」（`docs/01-board/10-local.md:20-28`）。
- 附件在库旁，目录名与文件同名：`.board/local/`、`.board/security/`（`docs/01-board/10-local.md:29-30`）。
- channel **不是安全边界**：本地用户从 g1 得到 everything；「需要隐私的内容需要第二个 board」（`docs/01-board/09-access.md:25,505`）。
- 多个 board = 多个 DB 文件；用 `--dir` 或不同的 `name` 可以隔离（`docs/01-board/10-local.md:50`）。
- `vb serve` 默认把 `.board/` 放在 **Git checkout 根**（`cli/local.ts:69-72`；`client/node.ts:31-37`）。所以「所有 repo 共用一个 board」不是默认行为，而是你显式跑一个 `vb serve` 并把 `BOARD_URL` 指过去的结果。

**事实：并发**

- `vb serve` 是一个长驻 Node 进程，监听 `127.0.0.1:4100`（`cli/serve.ts:15,216`；`docs/04-reference/01-cli.md:476-540`）。
- 所有客户端通过 HTTP 访问；SQLite 只由这个进程（以及它的两个 handle）写（`sqlite.ts:12-15`）。
- `sqliteDb` 的每个事务都同步执行 `begin` → `commit`，因为 A2 的另一个 handle 会阻塞线程；`busy_timeout=5000`；claim 用 `begin immediate`（`sqlite-db.ts:21-30,64`）。
- scheduler 的 timer 在进程内；重启会丢 pending timer（`docs/01-board/10-local.md:31-33`；`scheduler/local.ts:37`）。
- `board_messages` 的 schema 把 `channel`、`by_actor`、`by_principal`、`by_profile` 都落成列，并建 `(channel,id)`、`(by_actor,id)` 等索引（`store/sql.ts:40-62`）。

**优点**

- 寻址清晰：URL + channel + actor；跨项目/跨机器都可以用同一个 URL。
- 客户端很薄：CLI、handle、MCP 都走 HTTP；不需要每台机器都能打开 SQLite 文件。
- 附件走 HTTP，带 token；远程可用（`docs/01-board/04-messages.md:231-266`）。
- inspector、`tail`、`wait`、watcher 都在同一套事件流上（`docs/01-board/06-watchers.md`；`docs/04-reference/01-cli.md:1567-1614`）。
- 进程内 scheduler 让「定时消息、watcher 重试」有地方跑（`docs/01-board/10-local.md:31-33`）。

**缺点**

- 单进程是单点：进程挂了，投递/调度停（但日志仍在 SQLite）。
- 重启丢 pending timer（`docs/01-board/10-local.md:31-33`）。
- channel 不是安全边界；本地用户全权（`docs/01-board/09-access.md:25,505`）。
- 为了实现 token/OIDC/grants，引入了比 agentmsg 需要的更多的机制。
- 默认仍是 per-repo `.board`；共享需要显式部署一个 `vb serve` + `BOARD_URL`。

【推断】board 最值得抄的是**服务边界和寻址模型**，不是「把 SQLite 放到共享目录」。它的并发模型是「一个写进程」，这正好绕开了 agentmsg 的 N 个 watcher 直接写同一文件的竞争。

### 2.5 SQLite 的硬约束（三种方案都适用）

【事实】

- WAL 下读者不阻塞写者、写者不阻塞读者；但**同一时刻只有一个写者**（`https://sqlite.org/wal.html` §2.2：「since there is only one WAL file, there can only be one writer at a time」）。
- WAL 要求所有进程在同一主机；**不能跑在网络文件系统上**（同上 §1：「All processes using a database must be on the same host computer; WAL does not work over a network filesystem」）。
- `BEGIN IMMEDIATE` 会立刻拿写锁；拿不到会返回 `SQLITE_BUSY`（`https://sqlite.org/lang_transaction.html` §2.2）。
- `PRAGMA busy_timeout` 是每个连接一个 busy handler（`https://sqlite.org/pragma.html#pragma_busy_timeout`）。
- `synchronous=NORMAL` 在提交时省略 sync；WAL 文档明确说这会牺牲 durability（`https://sqlite.org/wal.html` §2.3）。
- WAL 文件是数据库持久状态的一部分；**数据库和它的 `-wal` 必须一起移动**，否则可能丢已提交事务或损坏（同上 §4）。
- 长读事务会阻止 checkpoint 完成；持续有读者时 WAL 可能无限增长（同上 §6）。
- `PRAGMA data_version` 只有在**同一个连接**上比较两次才有意义；它只反映「其他连接提交了变化」，不是全局事件序号（`https://sqlite.org/pragma.html#pragma_data_version`）。
- 默认列的 collation 是 `BINARY`，大小写敏感（`https://sqlite.org/datatype3.html#collation` §7）。
- 没有 `AUTOINCREMENT` 的 `INTEGER PRIMARY KEY`，删除最大行后可能复用 ROWID（`https://sqlite.org/autoinc.html` §2）。

【事实】agentmsg 的设置：

```python
conn = sqlite3.connect(p, timeout=10)
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA busy_timeout=5000")
conn.execute("PRAGMA synchronous=NORMAL")
```

（`agentmsg.py:91-96`）

【推断】

- (a) 和 (b) 都依赖 WAL 多进程写；现有测试证明 claim/fencing 在 6 个并发连接下正确（`tests/test_agentmsg.py:244-270`），但没有证明 50+ 进程/持续写入下的 `SQLITE_BUSY` 行为。
- (b) 把写者数量从「每项目几个」放大到「全机所有 agent + 所有 watcher」；`busy_timeout=5s` 下，突发写入可能返回 `database is locked`，watcher 会把它当 `failed` 回退（`agentmsg.py:330-334`），不会丢消息但会延迟。
- (c) 用一个服务进程收口写者，天然避免多进程写竞争；代价是单点。
- 任何跨机器「共享目录」方案都直接违反 WAL 的第一条约束；这不是调参能解决的。

### 2.6 方案对比表

| 维度 | (a) 每项目一库（现状） | (b) 全局单库（设计参照） | (c) 全局库 + project/channel（board 式） | (d) 中央目录下每项目一库（建议的 fallback） |
|---|---|---|---|---|
| 物理位置 | `<cwd>/.agent-mail/mail.db`（`agentmsg.py:585`） | 用户目录下单个 `mail.db`（`index.js:627-634`） | `dir` 下按 board 名一文件（`server/local.ts:66-84`；`10-local.md:20-25`） | `$AGENTMSG_HOME/projects/<slug>.db`（建议） |
| 地址 | `agents.name`，库内唯一（`agentmsg.py:37`） | 全局唯一名（`BOUNDARIES.md:44`；`ARCHITECTURE.md:156`） | channel path + actor `principal+profile`（`04-messages.md:13-22`；`03-identity.md:130-137`） | `project/name`（建议） |
| 隔离 | 物理隔离；跨项目默认不可达 | 无项目隔离；workspace 只是 GUI 分组（`ARCHITECTURE.md:165`） | channel 是寻址/过滤，不是安全边界；本地用户全权（`09-access.md:25,505`） | 物理隔离 + 中央定位；跨项目需 bridge |
| 并发 | 每库少量进程；WAL + `busy_timeout` + `BEGIN IMMEDIATE`（`agentmsg.py:94-96,271`） | 多个 agent 共享一库；同左（`ARCHITECTURE.md:33`） | 单服务进程写；SQLite 事务同步（`sqlite-db.ts:21-30,64`） | 同 (a)，库集中 |
| 附件 | DB 同级 `attachments/`，存路径字符串（`agentmsg.py:467-470`） | 同 schema，共享库则共享附件目录 | DB 旁同名目录；HTTP 上传/下载、token（`10-local.md:29-30`；`04-messages.md:253-266`） | 中央 `attachments/<project>/` |
| 跨项目 | 需知道对方 DB 路径并注册（`skills/tern:93`） | 直接可达；冲突靠前缀（`BOUNDARIES.md:38,93`） | 同 board 内直接可达；隐私需第二个 board（`09-access.md:505`） | 需显式 bridge/relay |
| 主要失败模式 | 每项目重复 init/register；cwd 错建空库；跨项目发信失败 | 名字冲突/绑定被偷；读权限弱；单库 blast radius | 单服务故障全停；重启丢 timer；channel 无强制隔离 | 注册表/迁移复杂；仍无跨项目直连 |
| 适合 | 项目间几乎不通信 | 单机多窗口、少量项目 | 单机/多机共享一个协作面 | 强隔离 + 中央备份 |

### 2.7 结论与共享前置条件

【推断】对用户的目标（本机多个 coding agent 互通），**(c) 是唯一同时满足「一个账本」和「项目可区分」的形态**；(b) 是 (c) 去掉 project 维度的子集；(a) 只适合强隔离。

| 前置 | 改什么 | 为什么 | 出处 |
|---|---|---|---|
| P1 | `read` 增加收件人校验；`reply`/`send` 校验调用者，要求 `--as` | 否则任意 agent 可读/冒名 | `agentmsg.py:482-510`；参照 `agentmsg-dsh-mail/lib/tools.mjs:488` |
| P2 | 增加 `project` 维度与 scope 地址（见 §4） | 否则同名碰撞、`register` 偷绑定、无项目视图 | `agentmsg.py:37,431-441` |
| P3 | 定位器 + 通知命令解析（见 §5） | 否则收件人走错库，静默建空库 | `agentmsg.py:90-97,261,585` |
| P4 | 附件路径改为相对库根，并提供迁移 | 否则换库后附件断链/孤儿 | `agentmsg.py:467-470,156-160` |

【推断】P1+P2 是「共享库不互相伤害」的最小集；P3+P4 是「共享得好用」的完整集。只做 P1+P2，地址仍是全局裸名，跨项目同名会冲突。


---

## 3. 问题 3：本地中继器的运行形态

### 3.1 现状：每 agent 一个 watcher + 轮询

【事实】

- `watch <name>` 先校验注册，再拿 `watch-<name>.lock`（`agentmsg.py:378-384`）。
- 循环每 `--interval` 秒（默认 5，`agentmsg.py:612`）调用一次 `deliver_one`；`empty/unbound/skipped/failed` 都 sleep 后重试；`--once` 则停手（`agentmsg.py:385-395`）。
- `deliver_one` 每次重读绑定；`transport=hc` 走 hc；否则要求 `transport=tern` 且有 block；否则 `unbound`（`agentmsg.py:295-301`）。
- 认领：`SELECT` 最旧 pending → `BEGIN IMMEDIATE` → 条件 `UPDATE status='claimed' + claim_token` → commit（`agentmsg.py:263-278`）。
- 投递前：`tern wait --until idle=1500` 静默门 + `pane_unsafe()` 审批文案检查（`agentmsg.py:308-321`）。
- 提交：`tern send paste` + `keys enter`；成功才 `finalize`（fencing）（`agentmsg.py:324-331`）。
- `wait` 是另一个轮询器：每 2s 查一次，超时 exit 124（`agentmsg.py:182-200`）。
- 没有 daemon；watcher 是普通进程，Ctrl-C 退出并删锁（`agentmsg.py:396-401`）。

**优点**

- 简单、可解释；每个 agent 一个进程，互不影响。
- 失败回退明确：任何异常都 `revert` 回 pending（`agentmsg.py:330-334`）。
- 不依赖网络/服务；SQLite 直连。
- 锁 + claim/fencing 已经处理了同 pane 并发 paste 和崩溃恢复。

**缺点**

- N 个 agent = N 个 watcher 进程 + N 个 5s 轮询；进程管理靠人（tmux/systemd/nohup）。
- 每个 watcher 一个长连接；虽然短事务，但 N 个进程同时写会放大 `SQLITE_BUSY`。
- 没有全局投递视图：哪个 agent 的队列堵了、上次错误是什么，只能逐个看。
- 没有跨项目唤醒：一个 watcher 只服务一个 name，且必须知道正确的 DB。
- 通知取信依赖 cwd（§1.2）。

### 3.2 board：单服务进程 + 长轮询/SSE + 进程内 scheduler

【事实】

- `vb serve` 跑一个 `local()` board，监听 `127.0.0.1:4100`，在 `/api/board` 挂载；其他命令用 `--url` 或 `BOARD_URL` 访问（`docs/04-reference/01-cli.md:476-540`；`cli/serve.ts:15,86-123`）。
- `local()` 的 scheduler 在进程内；scheduled messages、watchers、sync 重试都在进程活着时跑；重启丢 pending（`docs/01-board/10-local.md:31-33`；`scheduler/local.ts:37`）。
- `vb tail` 从当前 head 开始打印事件，直到 Ctrl-C（`docs/04-reference/01-cli.md:1567-1585`）。
- `vb wait` 阻塞到下一个匹配事件，打印事件并 exit 0；超时 exit 1（`docs/04-reference/01-cli.md:1592-1614`）。
- `events` 是长轮询：立即回答 `after` 之后的事件，或最多等 `wait` 秒；`board()` 从它提供 SSE（`docs/01-board/01-mounting.md:414-415`）。
- 在 `local()` 上，watcher 看到 thread 内事件有序、thread 间并行；`run` 抛错后 1s 重试，翻倍到 30s，5 次后记录 `watch.failed`；重启丢 pending retry（`docs/01-board/06-watchers.md:189-194`）。
- inspector 与 board 同端口，`vb serve` 默认打开（`cli/local.ts:80-90`）。

**优点**

- 一个进程收口所有写和调度；客户端薄；远程只需 URL。
- `tail`/`wait`/watcher 共享同一事件流；agent 可以用 `wait` 阻塞，不烧 token。
- inspector 提供人和 agent 都能看的视图。
- `serveLocal` 把 token 写进用户级文件，CLI 自动发现（`cli/serve.ts:155-158`；`client/node.ts:71-75`）。

**缺点**

- 单进程故障 = 全停；重启丢 timer。
- 需要 HTTP/token 基础设施；对单机单用户偏重。
- channel 不是安全边界；本地用户全权。
- 默认 per-repo `.board`，共享需要显式部署。

### 3.3 四种运行形态对比

| 形态 | 谁持有进程 | 唤醒方式 | 优点 | 缺点 | 适合 |
|---|---|---|---|---|---|
| A. 每 agent 一个 watcher（现状） | 每个 agent 一个进程 | 5s 轮询 | 最简单；隔离好；无单点 | N 进程；无全局视图；跨项目难 | 单项目、少量 agent |
| B. 单进程 `watch --all`（建议第一步） | 一个投递进程 | 5s 轮询 + 可选 `data_version` | 一个进程管所有 tern/hc；按目标串行；易观测；仍是 SQLite 直连 | 需要 supervisor | 单机多项目、tern/hc 为主 |
| C. 守护进程 + CLI RPC（board 式） | 一个 daemon | Unix socket/HTTP + 长轮询/SSE | 单写者；鉴权；远程；附件下载；全局视图 | 协议/生命周期/Windows 兼容成本高 | 跨机器、多用户、需要 UI |
| D. 按需拉起 daemon | CLI 发现 socket 不存在就 spawn | socket | 无需安装服务 | 竞态/孤儿进程/日志难排；不如 systemd user unit | 不推荐 v1 |

### 3.4 建议：先做 B，C 作为可选第二阶段

【建议】目标架构：

```text
agents (任意 cwd)
  │  send/read/reply/wait  —— 直连 SQLite（locator 解析 DB）
  ▼
$AGENTMSG_HOME/mail.db   （WAL，唯一真相）
  ▲
  │  claim/lease/fencing
agentmsg relay / watch --all   （一个进程，按目标串行）
  │  状态门 + 适配器
  ├─ tern send paste/keys
  └─ hc send
```

关键点：

1. **SQLite 仍是唯一真相**；relay 不持有队列，重启从 DB 重建（`relay-service/spec.md:300`；`agentmsg.py` 的 claim/lease 已经如此）。
2. **投递按目标串行**：一个 recipient 同时只有一个 claim；`BEGIN IMMEDIATE` + `claim_token` fencing 已经保证（`agentmsg.py:263-293`）。
3. **先不做 RPC**：CLI 直连 SQLite 的好处是「relay 挂了也不影响发信/读信」；只有远程/UI/附件下载才需要 C。
4. **如果要 C，优先 Unix socket 而不是 TCP**：本机同用户，socket 文件权限就是鉴权；Windows 用 named pipe 或退回 B。

### 3.5 事件驱动能做到什么程度

【事实】SQLite 没有跨进程推送；`PRAGMA data_version` 只能在同一连接上比较前后值，判断「其他连接是否提交过」，而且不能替代扫描（`https://sqlite.org/pragma.html#pragma_data_version`；`relay-service/spec.md:161-165`）。

【建议】

- relay 持有一个长连接，每轮读 `PRAGMA data_version`；值变了就扫描 pending；值没变就睡 1–2s。
- 仍然保留周期性全量扫描（例如每 30s），作为漏唤醒/重启恢复的兜底。
- 不要只用 inotify 监听 `mail.db`：WAL 的写入主要落在 `-wal`，checkpoint 行为也不等同于「一行 commit」；【推断】文件事件不能可靠映射到「有新 pending」。
- `wait` 可以继续 2s 轮询；对 agent 的回合尺度来说足够，且不需要 daemon。

### 3.6 投递所有权：一个账本，多个 adapter

【事实】agentmsg 的 `deliver_one` 对非 hc/tern 的 transport 返回 `unbound`，不认领（`agentmsg.py:295-301`）。

【推断】这是**按 transport 分区的投递所有权**：每个收件人的消息只由其 `agents.transport` 对应的适配器投递。

| transport | 谁能投 | 状态门 |
|---|---|---|
| `tern` | agentmsg watcher（`tern send`） | 输出静默 + 审批文案启发式 |
| `hc` | agentmsg watcher（`hc send`） | `hc get --json`，仅 `idle`/`done` 可投 |

【建议】新增 transport 时，由 `deliver_one()` 统一分发到对应适配器，`claim`/`recover_claims`/`sweep` 都按 `agents.transport` 归属，任何适配器只处理自己 transport 的收件人。跨 transport 的 `send` 只写账本、不预判可达性，投递由对应 transport 的适配器负责。

## 4. 问题 4：agent 寻址与身份

### 4.1 现状：名字即地址，库内唯一

【事实】

- `agents.name TEXT UNIQUE NOT NULL`（`agentmsg.py:37`）。
- `send` 校验发件人和收件人都已注册；`human` 免注册（`agentmsg.py:175-180,449-450`）。
- 名字 → 投递目标的绑定在同一个 `agents` 行：`tern_block_id` / `hc_target` / `transport`（`agentmsg.py:39-41`）。
- `register` 是 upsert；重注册即换绑并重置 `state=idle`（`agentmsg.py:428-441`）。
- 没有 `principal`/`scope`；名字的唯一性范围 = 当前 DB。
- `read` 不校验收件人；`reply` 不校验调用者；`send` 的发件人是命令行参数（`agentmsg.py:482-510`）。

【推断】在单项目、单用户、合作型 agent 的假设下，这套是够用的；一旦共享库，它同时失去三样东西：名字唯一性范围、绑定稳定性、身份可信度。

### 4.2 agentmsg-dsh-mail：全局名 + sessionId 绑定（设计参照）

【事实】

- 名字即地址，全局唯一；同名被拒；第二支队给成员加前缀（`BOUNDARIES.md:38,44`）。
- 地址只能在还没收发过任何信之前改；改过之后旧信指向空地址（`BOUNDARIES.md:48`）。
- 发件人身份取自 `exec.agent.id`，参数里没有 `from`/`sender`（`ARCHITECTURE.md:156`）。
- `name` 是账本地址；`team_target` 是队内名；`team_root` 是队的身份；`team_role` 决定能否直达（`ARCHITECTURE.md:146-152`）。
- 团队成员名必须全局唯一；冲突时给角色加前缀（`BOUNDARIES.md:38`）。

【推断】agentmsg-dsh-mail 的「全局名」是它选择单账本的必然结果；它用「前缀约定」而不是 schema 来解决冲突，代价是名字变得冗长，且地址不可变。

### 4.3 board：principal + profile + actor

【事实】

- `principal` 是持有凭证的人/部署：`vercel:user:u_abc123`、`local:user:ada`、`tailscale:user:ada@example.com` 等（`03-identity.md:117-128`）。
- `profile` 是 principal 内的命名身份；`actor` = principal 单独或 `principal+profile`；显示为 `claude via julian`（`03-identity.md:130-137`）。
- 名字是路径：`claude`、`claude/812`；大小写不敏感；每个 profile 有自己的 handle（`julian/claude`），可被 `@` 提到（`03-identity.md:144-149`）。
- 本地 board 的人固定是 `local:user:<OS user>`；agent 用 `--as claude` 写成一个 profile（`03-guides/01-coding-agents.md:87-92`）。
- watcher 写作为 `board:watch:<id>`（`03-identity.md:128`）。

【推断】board 的关键不是 OIDC，而是**把「谁」拆成两层**：principal（人/机器/部署）和 profile（agent 角色）。这样两个人都可以有一个叫 `claude` 的 agent，而不会冲突；地址是 `julian/claude` vs `ada/claude`，天然带命名空间。

### 4.4 对比表

| 方案 | 地址 | 唯一性范围 | 绑定 | 优点 | 缺点 |
|---|---|---|---|---|---|
| agentmsg 现状 | `name` | 单库 | `agents` 行上的 `tern_block_id`/`hc_target` | 简单；地址短 | 共享库同名冲突；`register` 偷绑定；无身份 |
| agentmsg-dsh-mail | `name` | 全局（单账本） | `dsh_session_id` | 跨窗口直接可达；身份来自宿主 | 冲突靠前缀；地址不可变；无 project 视图 |
| board | `principal+profile` / handle | 每个 principal 内 | 由 token/principal 决定，不绑终端 | 多 human/多 agent 可区分；handle 可 mention | 机制重；单机单用户过重 |
| 【建议】scope/name | `project/name` | 全局（字符串唯一） | 仍放 `agents` 行 | 自带命名空间；可校验；无需重建表 | 需要 locator 和默认 scope 规则 |

### 4.5 建议：`scope/name` + 绑定分离 + 地址不可变

【建议】

1. **地址 = `project/name`**，例如 `itcrmainative/dev-1`、`agentmsg/qa-1`。
   - `project` 是 slug（小写、字母数字、`_`/`-`），从 Git 根目录名派生；非 Git 目录用 cwd 名；可用 `--project`/`AGENTMSG_PROJECT` 覆盖。
   - `name` 是角色名，限制字符集，避免 `/`、空格、控制字符。
   - 完整字符串仍存 `agents.name`（`UNIQUE` 不变），所以**不需要重建表**；新增 `agents.project TEXT` 只用于查询/索引。
2. **消息冗余 project**：`messages.sender_project`、`messages.recipient_project`（可空，兼容旧行），发送时从 agents 行解析写入；加索引 `(recipient_project, recipient, status, id)`。这样 `inbox --project` 可过滤，但默认仍按 recipient 查，不会把跨项目来信藏掉。
3. **绑定继续分离**：地址是「谁」，`tern_block_id`/`hc_target` 是「在哪投」。不要用 pane/terminal id 当地址；当前 CONTEXT 已经明确「名字 → pane 的绑定只由编排方注册建立」（`CONTEXT.md` 的 binding 行；`deliver-adapter-spec.md` §8「绑定易碎」）。
4. **地址不可变**：注册后不允许改名；改名 = 新地址 + 旧地址保留为 alias（或显式迁移并重写引用）。agentmsg-dsh-mail 的「地址只能在还没收发过任何信之前改」是同一个原则（`BOUNDARIES.md:48`）。
5. **`human` 保持全局**：`human` 不收件、不参与 scope；`inbox human --all-projects` 可看全部。
6. **保留名**：`human`、`relay`、`system`、`board` 等，注册时拒绝。
7. **大小写归一**：输入统一转小写（或加 `COLLATE NOCASE` 唯一索引），避免 `Dev`/`dev` 两行（SQLite 默认 BINARY，`datatype3.html#collation` §7）。board 的 profile 是大小写不敏感的（`03-identity.md:144-149`），可以对齐。
8. **解析规则**：
   - `send` 的 `from`/`to` 含 `/` → 完整地址；
   - 不含 `/` → 默认解析到当前 project scope；找不到再全局搜；多处命中报歧义并列出候选；
   - `inbox`/`wait` 默认按 recipient（跨项目来信可见），`--project` 只做过滤。

【推断】这套方案不需要重建 `agents` 表：`name` 仍是 `UNIQUE`，只是值从 `dev` 变成 `project/dev`；新增列都是 `ALTER TABLE ADD COLUMN`，符合 agentmsg 现有的 add-only 迁移契约（`agentmsg.py:98-121`）。这是它比「`(project,name)` 复合唯一索引」更现实的地方——后者要重建表。

### 4.6 迁移规则

【建议】

- 旧行（裸名）视为 `scope=''` 的**全局 legacy 地址**；不强行改写。新注册用 `project/name`。
- `send`/`read`/`reply` 对新旧地址都接受；旧地址没有 `/` 时按 legacy 处理，不参与 project 过滤。
- 如果要彻底迁移：
  1. 对每个旧库，确定它的 project（从 `.agent-mail` 所在 Git 根派生）；
  2. 在目标库插入 `project/name` 行；
  3. 在一个事务里把 `messages.sender/recipient` 的旧名替换为新名；
  4. 记录 `migration_map(old_db, old_name, new_name)`，便于回滚/审计；
  5. 保留旧库只读一段时间。
- 不要静默改名；改名必须打印映射和影响行数（dry-run 默认）。

---

## 5. 问题 5：演进路径与风险

### 5.1 约束

【事实】

- 零依赖、纯 Python 3 标准库、单文件（`README.md:3,114`）。
- CLI 直连 SQLite；没有服务端组件（`agentmsg.py` 全文）。
- Windows 也被支持（`agentmsg.py:124-133` 的 WinError 32 注释；`main` 的 `close_open_conns`）。
- 迁移是 add-only 的（`connect()` 里逐列 `ALTER TABLE`，`agentmsg.py:98-121`）。
- 现有技能/README 已经教用户按 cwd 使用（`README.md:8,31`；`skills/tern:93`）；改动要考虑这些文本。

### 5.2 必要改动（N1–N7）

| # | 改动 | 最小实现 | 为什么必要 | 出处 |
|---|---|---|---|---|
| N1 | 定位器 | `--db` > `AGENTMSG_DB` > legacy `<cwd>/.agent-mail/mail.db`（存在则用） > `$AGENTMSG_HOME/mail.db`（默认 `~/.agentmsg/mail.db`）；`doctor` 打印解析结果 | 让所有 cwd 指向同一个库；保留旧项目兼容 | `agentmsg.py:585`；dsh 的 `resolveLedgerPath` 是现成模式（`index.js:627-634`） |
| N2 | 通知命令 | `notify_text` 不再写死 `python agentmsg.py`；改为 `agentmsg read <id>`（安装 shim）或 `python "<abs script>" --db "<abs db>" read <id>` | 去掉 cwd/脚本位置/DB 路径的三重假设 | `agentmsg.py:261`；`README.md:158` |
| N3 | project 维度 + scope 地址 | `ALTER TABLE agents ADD COLUMN project TEXT`；`messages.sender_project/recipient_project`；索引 | 解决同名冲突、绑定被偷、无项目视图 | `agentmsg.py:35-72`；§4.5 |
| N4 | 附件相对化 | `payload_path` 存相对 DB 根的 `attachments/...`；`read`/`prune` 解析相对路径；迁移旧绝对路径 | 让库+附件可整体移动；避免孤儿 | `agentmsg.py:467-470,500-501,156-160` |
| N5 | 单投递进程 | `agentmsg watch --all` 或 `agentmsg relay`：遍历 agents，按 transport 过滤，逐个 `deliver_one`；一个全局锁 | 减少 N 个轮询/进程；按目标串行；易观测 | `agentmsg.py:378-401`；`relay-service/spec.md:114-118` |
| N6 | 读/回信校验 | 共享模式要求 `--as`/`--by`；`read` 加 `recipient=?`；`reply` 校验调用者是收件人 | 防止任意 agent 读/冒名；对齐 dsh | `agentmsg.py:482-510`；`agentmsg-dsh-mail/lib/tools.mjs:488` |
| N7 | 过期/停车 | `attempts`、`last_error`、`next_attempt_at`；超过阈值置 `expired`/`parked`；`prune` 已有 `expired` 分支但没有生产者 | 防止死 agent 的 pending 无限堆积 | `agentmsg.py:147-150`；`relay-service/spec.md:273-276` |

【推断】N1+N2 是「共享库最小可用」；N3+N6 是「共享库不互相伤害」；N4+N5 是「中继器可运维」；N7 是「长期运行不爆」。

### 5.3 会破坏现有用法的改动

| # | 改动 | 破坏什么 | 影响面 | 缓解 |
|---|---|---|---|---|
| B1 | 默认 DB 改为 `$AGENTMSG_HOME/mail.db` | 依赖 `<cwd>/.agent-mail/mail.db` 的脚本/技能/手动命令 | 高 | 保留 legacy 检测：`<cwd>/.agent-mail/mail.db` 存在时优先用它，并打印一行 deprecation；`--db` 永远最高 |
| B2 | `agents.name` 从裸名改为 `project/name` | 现有地址、消息里的 sender/recipient、技能话术 | 高 | 旧裸名保留为 legacy 地址；新注册才用 scope；提供 alias/迁移工具；不要静默改写 |
| B3 | `notify_text` 文本变化 | 3 处测试断言（`test_agentmsg.py:171,296`；`test_agentmsg_hc.py:167`）；依赖该字符串的 skill/脚本 | 中 | 同步更新测试；保留「消息 ID + 固定取信」语义；不要把正文/发件人拼进去 |
| B4 | `read`/`reply` 校验收件人 | 主控/人类代读、跨 agent 代回 | 中 | 共享模式才强制；本地模式保留 permissive；`human` 豁免；`--as` 明确身份 |
| B5 | `init` 语义变化 | 现有「每个项目 init 建库」流程 | 中 | `init` 仍幂等；新增 `--local` 才建项目库；默认只打印/写 pointer，不建第二个库 |
| B6 | `payload_path` 从绝对改相对 | 已有的绝对路径行 | 中 | 读取时兼容两种：绝对路径直接用；相对路径按 DB 根解析；迁移时复制并重写 |

【推断】B1/B2 是高风险；B3–B6 是可控的中风险。最稳的发布策略是：**先加能力，不改默认**（`--global`/`--project`  opt-in），跑一段时间后再把默认切过去。

### 5.4 分阶段路线

#### S0：定位器 + 通知（不改 schema）

- 新增 `resolve_db()`：`--db` > `AGENTMSG_DB` > 旧 `<cwd>/.agent-mail/mail.db`（存在） > `$AGENTMSG_HOME/mail.db`。
- `agentmsg doctor`：打印解析到的 DB、project、脚本路径、WAL 状态、schema 列、队列深度。
- `notify_text` 改为「可解析的命令」：优先 `agentmsg read <id>`；没有 shim 时用绝对脚本路径 + 绝对 DB 路径。
- 测试：不同 cwd 指向同一库；旧项目仍指向旧库；通知命令在子目录可执行。
- 退出标准：共享一个库时，任意 cwd 的 agent 都能 `read` 到同一条消息。

#### S1：单投递进程

- `agentmsg watch --all`（或 `agentmsg relay`）：一个进程遍历 agents，按 transport 过滤；一个全局锁；每目标串行。
- 保留每 agent `watch` 作为 fallback；文档说明两者不要同时跑（或用 per-agent lock 协调）。
- 可选 `PRAGMA data_version` 唤醒 + 周期全扫。
- 退出标准：N 个 agent 只需 1 个进程；一个 agent 忙不影响其他 agent；崩溃后 pending 不丢。

#### S2：共享安全集

- `read`/`reply`/`send` 校验调用者身份（`--as`）。
- `register` 不允许跨项目覆盖同名绑定。
- 退出标准：非收件人 `read`/`reply` 必须失败；两个项目各自注册 `dev-1`，互不覆盖。

#### S3：project 维度 + scope 地址

- `agents.project`、`messages.sender_project/recipient_project`、索引。
- `--project`/`AGENTMSG_PROJECT`；默认从 Git 根派生。
- 旧裸名保留 legacy；新注册 scope/name。
- 退出标准：两个项目都有 `dev-1`，消息不会串；`inbox --project` 正确。

#### S4：可选 daemon / 远程

- Unix socket（Linux/macOS）或 named pipe（Windows）；`send/read/reply/wait` 可走 RPC，也可直连 SQLite。
- 附件下载端点；token/文件权限。
- 远程：Tailscale/HTTP，像 board 的 `vb serve --tailscale`（`docs/03-guides/08-tailnet.md`）。
- 退出标准：远程 agent 只凭 URL + token 即可收发；本机 daemon 挂了不影响直接 SQLite 模式。

### 5.5 风险清单

| 级别 | 风险 | 触发 | 影响 | 缓解 | 出处 |
|---|---|---|---|---|---|
| P0 | `read` 无收件人校验 | 共享库任意 agent 猜 id | 隐私/状态被破坏 | `read` 加 `recipient=?`；共享模式要求 `--as` | `agentmsg.py:482-493` |
| P1 | 名字冲突 + 绑定被偷 | 两个项目都有 `dev` | 信投错 pane；状态被重置 | scope/name；禁止跨 scope upsert | `agentmsg.py:37,431-441` |
| P1 | 通知 cwd 依赖 | 收件人不在 repo 根 | 空库 + 「消息不存在」 | N1/N2 | `agentmsg.py:261,585`；`README.md:158` |
| P1 | WAL over 网络 FS | 按 README 跨机器共享目录 | 损坏/锁异常 | 不共享文件；走服务边界 | `sqlite.org/wal.html` §1/§2.2；`README.md:138` |
| P1 | 迁移只拷 `mail.db` | 有活跃 WAL 时 `cp` | 丢已提交事务/损坏 | 停写 + `VACUUM INTO`；连 `-wal` 一起搬 | `sqlite.org/wal.html` §4；`agentmsg-dsh-mail/docs/HANDOFF-MACHINE.md:130` |
| P1 | 附件绝对路径 | 换库/换机器 | 附件断链/孤儿 | 相对路径 + 迁移 | `agentmsg.py:467-470,156-160` |
| P2 | pending 永不 expire | 目标死/无 watcher | 队列无限增长 | N8：attempts/expiry/parked | `agentmsg.py:147-150`；`relay-service/spec.md:273-276` |
| P2 | 消息 ID 复用 | prune 删到最大 id | `wait --after-id` 水位线错乱；附件名撞 | 单独 `seq` 计数器或保留 tombstone | `agentmsg.py:54-55,146-153`；`sqlite.org/autoinc.html` §2 |
| P2 | thread_id 24-bit | 长期全局库数千 thread | 线程合并 | 加长到 64/128 bit；迁移旧值 | `agentmsg.py:457` |
| P2 | 大小学敏感 | 用户输入 `Dev`/`dev` | 两个地址/绑定 | 归一小写或 `COLLATE NOCASE` | `agentmsg.py:37`；`sqlite.org/datatype3.html#collation` §7 |
| P3 | `python` 不在 PATH | 某些 Linux/Windows | 通知命令失败 | 用 `sys.executable` 或 `python3`；shim | `agentmsg.py:261` |
| P3 | 通知路径含空格/元字符 | 安装路径奇怪 | agent 复制命令失败 | 引号/绝对路径规范化；路径不放入用户可控字段 | `agentmsg.py:259`（当前刻意不拼用户数据） |
| P3 | 锁 pid 跨机无意义 | 共享目录跨机 | 锁接管误判 | 不跨机共享文件；锁本地化 | `agentmsg.py:364-376` |

### 5.6 验证建议（实现时再跑）

【建议】按顺序做小而确定的验证，不要一上来跑全量：

1. **定位器单测**：在临时目录树里，`--db`/`AGENTMSG_DB`/legacy/默认 四种输入解析正确；子目录不创建空库。
2. **通知单测**：`notify_text` 的输出在「repo 根 / 子目录 / 无脚本」三种 cwd 下都能指向同一库（或给出明确错误）。
3. **身份校验**：非收件人 `read`/`reply` 必须失败；`human` 例外符合文档。
4. **并发**：10 个进程/线程、100 封消息、一个共享库；断言每封恰好一次 paste；记录 `SQLITE_BUSY` 次数。
5. **迁移**：活跃写入时 `VACUUM INTO` 备份；校验 `integrity_check`、消息数、附件数；用备份启动。
6. **附件**：相对路径在库移动后仍可读；prune 不删新库之外的误伤文件。

---

## 6. 方案对比表（一页结论）

| 目标 | 选择 | 理由 |
|---|---|---|
| 单机多项目互通、一个账本 | **(c) 全局库 + project 维度** | 一个库/一个地址本，同时保留项目视图；board 的 channel/actor 是参照 |
| 强隔离、项目间几乎不通信 | (a) 每项目一库 | 物理隔离最彻底；跨项目是特例 |
| 单机多窗口、少量项目 | (b) 全局单库 | agentmsg-dsh-mail 已验证；名字全局唯一 + 前缀 |
| 不想共享文件、但想集中备份 | (d) 中央目录下每项目一库 | 保留物理隔离，去掉 repo 内 `.agent-mail`；跨项目需 bridge |
| 跨机器 | **服务边界**（HTTP/Tailscale） | WAL 不支持网络 FS；board 的 `vb serve --tailscale` 是参照 |
| 先落地 | **B：共享账本 + 单进程 `watch --all` + 定位器** | 最小改动，保留 SQLite 直连和现有 claim/fencing |

---

## 7. 未核实项

1. **未运行测试/服务/真实 Tern/hc**：所有投递行为、并发压力、跨机器延迟均为源码推断；没有实测 `SQLITE_BUSY`、checkpoint、paste 时序。
2. **`--cwd` 的来历未核实**：当前 CLI 只有 `--db`（`agentmsg.py:585`），技能却写 `--cwd`（`skills/tern:93`）；可能是历史遗留或笔误，未查 git 历史。
3. **本机文件系统是否网络盘未核实**：官方文档明确 WAL 不支持网络 FS；但用户具体把 `$AGENTMSG_HOME` 放在哪、是否是 NFS/SMB/iCloud/Dropbox，未检查。
4. **实际账本的大小写混用未审计**：`Dev`/`dev` 的事实（BINARY collation）明确，但现有 3 个库里是否已经出现重复未查。
5. **`payload_path` 相对路径未实测**：本机抽查的两个库没有附件行；代码允许相对 `--db`，但没有实际数据验证。
6. **board `vb serve` 的多仓共享实践未实测**：只读文档/源码；没有启动 board 验证 `BOARD_URL` 跨 repo、tail/wait、tailnet。
7. **性能未基准**：N 个项目/ N 个 watcher / 全局库写入吞吐、WAL 增长、checkpoint 饥饿，均未测。
8. **本机 ledger 抽查不是全机普查**：glob 只看了 `/home/oahmoa/Work/github` 与 `/home/oahmoa/Work/gitlab`，看到 3 个 `mail.db`；其他路径可能有更多。
9. **消息 ID 复用/thread 碰撞未在真实数据中观测**：是代码 + SQLite 文档推导，不是事故复现。

### 本机只读巡查（作为背景事实）

- `/home/oahmoa/Work/github/agentmsg/.agent-mail/mail.db`：`agents` 无行；schema 含 `herdr_target` + `hc_target`（旧库加列痕迹）。
- `/home/oahmoa/Work/gitlab/itcrmainative/.agent-mail/mail.db`：已注册 `dispatcher`、`dev-1`、`dev-2`、`qa-1`、`seed-1` 等；schema 同样含 `herdr_target` + `hc_target`。
- `/home/oahmoa/Work/gitlab/itcrmainative/itcrmainative-work/product/testing/.agent-mail/mail.db`：已注册 `omp-main`、`rename-exec`、`rename-che…`、`omp-ctl`、`ops-1` 等。
- 两个有数据的库均未查到 `payload_path` 非空的行。

【推断】这三个库已经证明「同一台机器上多个项目各有一套名字空间」；`dispatcher`/`dev-1`/`qa-1` 这类角色名在另一个项目里很可能重复，正是共享库后需要 scope 的原因。

---

## 8. 附录：关键源码索引

### agentmsg
- `agentmsg.py:35-72`：agents/tasks/messages/status_log schema；`name UNIQUE`、`transport`、`payload_path`。
- `agentmsg.py:84-121`：`db_path`/`connect`/WAL/busy_timeout/synchronous/add-only 迁移。
- `agentmsg.py:138-162`：`recover_claims`、`prune`（`expired` 只出现在这里）。
- `agentmsg.py:175-200`：`need_agent`、`cmd_wait`（2s 轮询）。
- `agentmsg.py:258-335`：`notify_text`、`claim_one`、`finalize`、`revert`、`deliver_one`。
- `agentmsg.py:364-405`：锁、`watch`、`init`。
- `agentmsg.py:408-510`：`register` upsert、`send`/附件、`inbox`、`read`、`reply`。
- `agentmsg.py:513-525`：`done` 收件人校验。
- `agentmsg.py:583-615`：CLI 参数（`--db` 默认、`watch --interval`）。
- `README.md:3,8,23,31,114,138,155,157,158`：零依赖、每项目 init、通知、远程、cwd 限制。
- `skills/tern/SKILL.md:93,123`；`skills/herdr-app/SKILL.md:16,38,57`：按 cwd/`--db` 的用法与通知。
- `docs/agentmsg-方案.md:1,20,28,44,46,58,85,106,113,312,332`：设计总览、DB 真相、`--db` 默认、锁。
- `docs/deliver-adapter-spec.md` §1/§4/§7/§8：适配器契约、返回值、集成清单、绑定易碎。
- `.scratch/relay-service/spec.md:11,114-118,161-165,300,326,338,341`：单进程中继、data_version、SQLite 真相、分阶段、开放问题、非目标。

### agentmsg-dsh-mail（设计参照）
- `index.js:627-634`：账本路径解析（`ledgerPath` → `DSH_HOME` → home）。
- `lib/tools.mjs:459,488`：`mail_read` 仅收件人。
- `docs/BOUNDARIES.md:38,44,48,84-93`：全局名、地址不可变、跨工作区、别按项目分库。
- `docs/ARCHITECTURE.md:24,33,34,83,146-156,165`：租约、WAL、cwd 解耦、身份、workspace 非隔离。
- `docs/HANDOFF-MACHINE.md:130`：`VACUUM INTO` 备份含 WAL 行；恢复前停宿主。

### board
- `packages/board/docs/01-board/10-local.md:20-36,50,78-81`：一 board 一文件、team 忽略、附件、scheduler、首次打开、`--dir`、`vb serve`。
- `packages/board/src/server/local.ts:31-46,66,75-90,106-111`：slug/hash、dir、sqlite、scheduler、blob、keeps、单 backend。
- `packages/board/src/cli/local.ts:43-45,69-81`：`serve` 命令、Git 根、`.board`、输出。
- `packages/board/src/cli/serve.ts:15,86-123,155-158,216`：4100、serveLocal、listen、token 文件、127.0.0.1。
- `packages/board/src/store/sql.ts:40-62`：`board_messages` 的 channel/actor 列与索引。
- `packages/board/src/store/sqlite-db.ts:21-30,64`：同步事务、busy_timeout、`begin immediate`。
- `packages/board/src/store/sqlite.ts:12-15`：A2 log handle + tables handle。
- `packages/board/src/client/node.ts:31-37,71-75,337-339`：projectDir、localTokenFile、BOARD_URL。
- `packages/board/docs/01-board/04-messages.md:13-22,35-36,231-266,290-300`：channel、ID、附件、幂等。
- `packages/board/docs/01-board/03-identity.md:27,117-137,144-149,277`：principal/profile/actor、handle、隐私第二个 board。
- `packages/board/docs/01-board/09-access.md:15-30,25,505`：调用者权限、local user everything、隐私第二个 board。
- `packages/board/docs/01-board/06-watchers.md:171,189-194`：tail 长轮询、local watcher 并行/重试。
- `packages/board/docs/04-reference/01-cli.md:476-540,1567-1614`：serve、tail、wait。
- `packages/board/docs/03-guides/01-coding-agents.md:25,27-34,87-92`：URL picks a board、locator 顺序、agent profile。

### 外部文档
- SQLite WAL：<https://sqlite.org/wal.html> §1, §2.2, §2.3, §3.3, §4, §6, §9。
- SQLite transactions：<https://sqlite.org/lang_transaction.html> §2.1, §2.2。
- SQLite `data_version`：<https://sqlite.org/pragma.html#pragma_data_version>。
- SQLite collation：<https://sqlite.org/datatype3.html#collation> §7。
- SQLite AUTOINCREMENT：<https://sqlite.org/autoinc.html> §2。
- Python sqlite3：<https://docs.python.org/3/library/sqlite3.html>（`connect(timeout=...)`、`check_same_thread`）。

---

## 抽查的 5 处行号（已用 `read :N-M` 核对）

1. `agentmsg.py:585` — `--db` 默认 `Path.cwd()/".agent-mail"/"mail.db"`。
2. `agentmsg.py:258-261` — `notify_text` 固定 `python agentmsg.py read <id>`。
3. `agentmsg.py:382` — watcher 锁在 `db_path(a).parent / "watch-<name>.lock"`。
4. `agentmsg.py:467-470` — 附件写 `db parent/attachments/<mid>-<name>`，`payload_path` 存 `str(dest)`。
5. `agentmsg.py:482-493` — `read` 按 id 读/置 read，无 `recipient` 校验。
6. `board/packages/board/docs/01-board/10-local.md:20-33` — 一 board 一文件、team 忽略、附件、scheduler。

---

## 最终 5 条最关键发现

1. **「每项目一个 sqlite」的根因是两个 cwd 默认值**：DB 路径（`agentmsg.py:585`）和取信命令（`agentmsg.py:261`）。只共享 DB、不修通知，收件人会在自己的 cwd 静默建空库并报「消息不存在」。
2. **共享一个账本之前要先补身份和命名**：`read`/`reply`/`send` 不校验调用者（`agentmsg.py:447-510`）；`register` 是覆盖式 upsert，两个项目注册同名会互相偷走投递目标（`agentmsg.py:431-441`）。
3. **board 的参考价值是「一个服务进程 + channel/actor」，不是「一个共享文件」**：一 board 一 SQLite、team 忽略、附件在库旁、scheduler 在进程内（`10-local.md:20-36`）；所有写经一个进程，SQLite 事务同步（`sqlite-db.ts:21-30,64`）。agentmsg-dsh-mail 则是「一个用户目录账本 + 全局名」，并明确 workspace 不是隔离边界（`ARCHITECTURE.md:34,165`）。
4. **最小可行的中继器 = 共享账本 + 单进程 `watch --all` + 定位器 + scope 地址；daemon 是可选第二阶段**。现有 claim/lease/fencing 已够用（`agentmsg.py:263-335`），不要先造 RPC；SQLite 仍是唯一真相。
5. **WAL 不能跑在网络文件系统上**（`sqlite.org/wal.html` §1/§2.2）；README 的「跨机器共享目录」不可靠。跨机器要么走服务边界（HTTP/Tailscale，像 board 的 `vb serve --tailscale`），要么只写信箱、不主动投递。
