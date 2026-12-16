# S0–S3 实施交接（2026-12-16 一夜完成）

> 依据：`docs/research-local-relay.md` 的分阶段路线。状态：S0/S1 完整落地；S2 落地声明式版本；S3 落地 opt-in 核心。116 个测试全绿（基线 52 → 116）。

## 已完成

### S0 定位器 + 通知（commit `0aa8617`）
- `resolve_db()`：`--db` > `AGENTMSG_DB` > legacy（cwd **向上**找 `.agent-mail/mail.db`）> `$AGENTMSG_HOME/mail.db`（默认 `~/.agentmsg`）。
- legacy 库沿用原样（含子目录），stderr 打迁移提示；无 legacy 时不再静默建 cwd 空库。
- `agentmsg doctor [--json]`：解析结果/来源、journal、队列深度、注册表、锁、附件数；不建库。
- `notify_text` → 自带绝对 `--db` 的完整取信命令：有 shim 用 `agentmsg --db … read N`，无 shim 用 `<sys.executable> <脚本绝对路径> --db … read N`。
- 验证：通知命令在陌生 cwd、几乎空环境下真实执行读到正文（`test_notify_command_executes_from_foreign_cwd`）。

### S1 单投递进程（commit `8c85638`）
- `watch --all`：一进程服务所有 tern/hc agent；每轮重查注册表（新注册即生效）；每收件人每轮一封、按序。
- `--once` 抽干可投队列（对齐 per-agent watch 语义），忙 pane 不死磕留给下次 cron。
- 非 tern/hc transport（dsh 等）relay 不碰——各归各的投递进程（deliver-adapter-spec §7 已补清单条目）。
- `relay.lock` 单例；每分钟顺手 recover 过期认领；unbound 只在状态跃迁时 warn 一次。
- 验证：10 线程 × 100 封 × 一库，每封恰好一次 paste（`TestRelayConcurrency`）。

### S2-lite 身份声明（commit `68e0ab8`）
- `read`/`reply --as`（或 `AGENTMSG_AS`）：声明与收件人不符即拒；未声明走 legacy 宽容路径。
- `human` 可读全部，且**不再扰动**收件人状态机（不翻 read）；reply 无 human 豁免（回信即署名，人要发信用 send）。
- 取信命令自带 `--as <收件人>`（CONTEXT 契约落地）。
- **未做**：强制模式（共享模式才强制 --as）——「共享模式」如何界定需要你定（见下）。

### S3-core scope 寻址（commit `a8eb4b2`，opt-in）
- schema add-only：`agents.project`、`messages.sender_project/recipient_project` + 索引。
- scope 入口：显式 `project/name` 或 `register dev-1 --project itcr`（或 `AGENTMSG_PROJECT`）。**裸名注册照旧裸名**——默认翻案（B2 高风险）留给你。
- scope 名注册时归一小写；裸名保留原样。保留名 human/relay/system/board 拒注册。
- 裸名解析：**精确命中 → 当前 project scope → 全局同角色（歧义报错列候选）**。
- `--project` 全局/子命令两个位置都可用；`inbox --project X` 按 sender project 过滤。
- 真实账本验证：itcrmainative 生产库拷贝上迁移无损，legacy 工作流逐字节不变，scope/legacy 混用正确。

## 偏离调研的决策（需要你裁决）

1. **解析顺序改为 exact-first，不是 research §4.5 的 scope-first。** 理由：scope-first 会让已存在的 legacy 裸名地址被 scope 同名**静默重定向**——`dev` 原来指 legacy `dev`，队友重注册 `itcr/dev` 后 `dev` 改指别人，违反 CONTEXT 的「地址注册后不可更改」；且 `reply` 重发时收件人会被改姓（实测场景已做成回归测试 `test_reply_to_legacy_not_redirected_to_scoped`）。代价：冲突并存时 scope 名要写全地址。若你更看重迁移期的透明切换，改回 scoped-first 只需调换 `resolve_name` 两段顺序。
2. **inbox --project 按 sender_project 过滤。** recipient_project 对同一收件人是常量，按它过滤是恒真的废话；调研未点破这一层。
3. **注册拒绝空白字符名**（此前不限制）。shlex 能转义所以理论上能跑，但通知粘贴进终端视觉上是注入面。

## 留给你决策的清单

| # | 事项 | 现状 | 建议 |
|---|---|---|---|
| D1 | 裸名注册默认 scope 化（B2 翻案） | opt-in | 观察一阵子 scope 使用再定 |
| D2 | 「共享模式」强制 --as 的界定机制 | 声明即校验，未声明宽容 | 候选：库 meta 表开关 /  env / 默认强制+human 例外 |
| D3 | 迁移工具（裸名→scope 改写信史，dry-run） | 未做 | legacy 裸名在共享库永远合法，迁移是美容不是必需 |
| D4 | N7 过期/停车（attempts/expired） | 未做，pending 永不死 | 忙 skip 与死 agent 难区分，误杀比不杀更糟，需要仔细设计 |
| D5 | itcrmainative 生产库迁入 `~/.agentmsg` | 未动，shim 仍写死指它 | 确认共享库时代开始后：`sqlite3 backup` 拷贝 + 简化 shim |
| D6 | relay 常驻部署 | README 给了 systemd unit | 你决定要不要 enable；我没在你机器上起任何 daemon |
| D7 | S4 daemon/RPC | 未做 | 调研自己说可选第二阶段，先跑 B 形态 |

## 立即可用

```bash
agentmsg doctor                          # 看定位器解析（shim 写死 --db 到 itcrmainative，行为同前）
python agentmsg.py watch --all           # 在想要单进程投递的机器上
```

注意：shim（`~/.local/bin/agentmsg`）写死的 `--db` 在最前，通知命令自带的 `--db` 在后——argparse last-wins，通知永远打到正确的库，已验证。迁移完成后 shim 可简化为纯 `exec python3 …/agentmsg.py "$@"`。
