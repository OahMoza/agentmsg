# Agent 观测纪律（编排器通用机制与制度）

> 适用：任何「编排方驱动终端内 coding agent」的场景——tern、旧 herdr CLI、hc（herdr-app / herdr-core）及同类。
> 本文沉淀机制与制度；命令映射见 §5，实验证据与定案记录见 `tern-capture-active-spec.md`、`omp-capture-issue.md`。

## 1. 验证四问，各走各的通道

| 问题 | 通道 | 形态 | 编排方上下文成本 |
|---|---|---|---|
| 返回了什么 | 结构化共享存储（项目信箱/DB） | 几行记录 | 极低 |
| 干完没（接入信箱的任务） | 信箱回执和任务状态 | 几行记录 | 极低 |
| 活没活 | 进程/状态结构化查询 | 一行 JSON | 极低 |
| 卡哪了 | **读屏（按需一眼）** | 整帧终端文本 | 高（与帧大小成正比） |

原则：**内容验证以共享存储为契约，不以屏幕为契约**。屏幕是给人看和排障用的，不是编排方回收结果的通道。

## 2. 读屏 = 排障工具，不是监控

- 读屏返回整帧终端文本；TUI 形态的 agent 连**推理全程**一起返回。每次读屏都整段进入编排方上下文——token 成本只与帧大小相关，与信息是否有用无关。
- 合法使用时机只有三个：等待超时、怀疑死循环/卡审批、需要肉眼看现场。
- **禁止**轮询读屏充当监控；多任务用事件流订阅（或状态查询），内容回收用信箱等待。

## 3. 可见性与功能解耦

- 空屏 ≠ 死亡，≠ 没干活。agent 帧不可见时，它可能正正常常地收信、执行、回信（实证：omp 原生交互模式下信箱全链路通）。
- 屏幕可见性受**两层开关**影响：编排器的版本代次（defect 修复）+ **agent 自身渲染形态**（TUI vs 原生/内联）。第二层与编排器无关，是 agent 侧变量。
- 读屏为空时依次检查编排器版本、Agent 渲染形态和进程；接入信箱的任务以信箱回执确认任务结果，未接信箱的按需读输出、由人判断。静默只能表明一段时间没有输出。不得因空屏判死或盲发第二遍。

## 4. 注入前安检按 agent 类型分流

- 有审批/提问框的 agent：读屏检查已知审批文案，命中即停、上报人决断，不代按；词表可能漏报。
- 静默门仅判断输出是否静默；Agent 可能在静默期间工作或等待输入，不能用静默证明安全或完成。
- Herdr 结构化状态也是识别结果：`idle/done` 不保证所有审批界面已识别、Agent 仍在前台或后台任务已结束，状态查询与提交之间也可能变化。
- hc 的状态由程序经 OSC 7501 自报，`idle/done` 同样只是程序自述；`blocked` 时 `hc send` 直接拒绝提交，适配器不再注入。
- **两套状态词表别混**：信箱 `agents.state` 是 `idle/working/blocked/done/offline`（路由与心跳，方案 §3）；hc 的 OSC 7501 `status` 是 `idle/working/done/blocked/error`（程序自报，仅作投递门）。`offline` 只属信箱、`error` 只属 hc；两者 `idle/done` 同名但来源不同。

## 5. 机制 → 命令映射

| 机制 | tern | herdr（旧 CLI） | hc（herdr-app / herdr-core） |
|---|---|---|---|
| 内容回收（信箱） | `agentmsg read` / `inbox` | 同一信箱（同一套命令） | 同一信箱（同一套命令） |
| 投递前辅助判断 | `tern wait <id> --until idle=MS` 及审批文案检查 | `herdr agent get` 状态门（仅 idle/done 可投） | `hc get <t> --json` 状态门（idle/done；blocked 时 `hc send` 自拒） |
| 活没活 | `tern process <id> --json` | `herdr agent get` | `hc get --json`（state=live） |
| 卡哪了（读屏） | `tern capture <id> [--scrollback] [--ansi]` | `herdr agent read <target> --source recent-unwrapped` | `hc read <t> --lines N` |
| 监控 | `tern events` 订阅 | 状态查询（勿轮询读屏） | `hc wait <t>` / `hc wait --children any`（勿轮询读屏） |
| 注入 | `tern send paste` + `keys enter` | `herdr agent prompt`（原子提交） | `hc send <t> <固定通知>`（paste+Enter 原子提交） |
