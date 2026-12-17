#!/usr/bin/env python3
"""agentmsg — 本机 agent 信箱（SQLite 单文件，零依赖）

账本定位器解析顺序：`--db` > `AGENTMSG_DB` > legacy（cwd 向上找 .agent-mail/mail.db）
> `$AGENTMSG_HOME/mail.db`（默认 ~/.agentmsg/mail.db）。`agentmsg doctor` 打印解析结果。

约定：
  - 发件人与收件人必须是已注册 agent（"human" 免注册）
  - 消息短文本放 body，长内容用 --file 存附件
  - status_log 只保留近 30 天，任何命令都会顺手清理
"""
import argparse, json, os, re, secrets, shlex, shutil, sqlite3, subprocess, sys, tempfile, time, uuid
from pathlib import Path
from urllib.parse import quote

try:
    import fcntl
except ImportError:  # Windows：无 fcntl，走 msvcrt 字节锁分支
    fcntl = None

STALE_MINUTES = 15  # ponytail: 状态租约固定 15 分钟；要可调再加 --stale
CLAIM_LEASE_MINUTES = 2  # ponytail: 认领租约 2 分钟（paste 最多 ~30s），只兜崩溃，够用
IDLE_GATE_MS = 1500  # ponytail: 投递前输出静默门（tern skill 纪律：不低于 1500，宁可多等）
# 静默门的等待窗口。3s 太短：pane 刚结束一轮（标题生成/后台请求/输出衰减）时，
# 3s 内常凑不满连续 1.5s 静默 → 被判「疑似忙」而 skip，消息长期滞留 pending。
WAIT_QUIET_TIMEOUT_S = 10
TERN = os.environ.get("AGENTMSG_TERN", "tern")  # 测试钩子：可指向 stub
HC = os.environ.get("AGENTMSG_HC", "hc")  # 测试钩子：可指向 stub
SCAN_INTERVAL_S = 10  # relay 里扫 tern/hc 现状、刷新 agents 心跳的周期
APPROVAL_MARKERS = (  # 启发式安检清单（tern skill 的 capture 判定纪律）；漏报不保证，宁跳过
    "do you want", "allow", "approve", "(y/n)", "[y/n]",
    "yes/no", "❯ 1.", "esc to",
    # 启动确认屏（claude 2.1.337 全新目录实测）：文件夹信任 / bypass 风险两道确认。
    # 只收成句特征；裸 "permission"/"bypass" 会误杀常驻状态栏 "bypass permissions on"。
    "quick safety check", "i trust this folder", "yes, i accept",
    "accept all responsibility",
)  # 不含裸 "❯"：omp 空闲提示符就是 ❯，裸匹配会把 omp 投递永久卡死（实测）；
   # 也不含裸 "permission"：claude 常态状态栏 "bypass permissions on" 会误杀。
   # "❯ 1." 是 claude 审批框选项行（❯ 1. Yes）的精确特征。

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  kind TEXT,
  tern_block_id INTEGER,
  hc_target TEXT,
  transport TEXT NOT NULL DEFAULT 'tern',
  state TEXT,
  state_updated_at TEXT,
  project TEXT,
  board_profile TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY,
  sender TEXT NOT NULL,
  recipient TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'note',
  subject TEXT,
  body TEXT NOT NULL DEFAULT '',
  payload_path TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  delivered_at TEXT,
  claimed_at TEXT,
  claim_token TEXT,
  read_at TEXT,
  done_at TEXT,
  done_by TEXT,
  sender_project TEXT,
  recipient_project TEXT
);
CREATE INDEX IF NOT EXISTS idx_msg_inbox ON messages(recipient, status, created_at);
CREATE INDEX IF NOT EXISTS idx_msg_thread ON messages(thread_id, created_at);
CREATE TABLE IF NOT EXISTS status_log(
  id INTEGER PRIMARY KEY,
  agent TEXT NOT NULL,
  state TEXT NOT NULL,
  detail TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_status_agent ON status_log(agent, created_at);
"""

SCHEMA_VERSION = 2  # PRAGMA user_version；加列/加表时 +1 并在 _migrate 补一段迁移


def _migrate(conn):
    """按 PRAGMA user_version 步进迁移；版本已是最新则直接返回（不再每次连接探测列）。

    v0 → v1：v2.x 时代逐个 ALTER 累加到 SCHEMA 全量列的补齐（旧库走这里，新库上面
    executescript 已建成就全部命中、无操作）。
    v1 → v2：任务真相归 board（外部项目）——agentmsg 的 tasks 表退场；agents 加
    board_profile（board 的 profile 名 ↔ agentmsg 地址的映射）。"""
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    if ver >= SCHEMA_VERSION:
        return
    if ver < 1:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agents)")}
        for col, ddl in (
            ("state", "ALTER TABLE agents ADD COLUMN state TEXT"),
            ("state_updated_at", "ALTER TABLE agents ADD COLUMN state_updated_at TEXT"),
            ("hc_target", "ALTER TABLE agents ADD COLUMN hc_target TEXT"),
            ("transport", "ALTER TABLE agents ADD COLUMN transport TEXT NOT NULL DEFAULT 'tern'"),
            ("project", "ALTER TABLE agents ADD COLUMN project TEXT"),
        ):
            if col not in cols:
                conn.execute(ddl)
        mcols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        for col, ddl in (
            ("delivered_at", "ALTER TABLE messages ADD COLUMN delivered_at TEXT"),
            ("claimed_at", "ALTER TABLE messages ADD COLUMN claimed_at TEXT"),
            ("claim_token", "ALTER TABLE messages ADD COLUMN claim_token TEXT"),
            ("done_by", "ALTER TABLE messages ADD COLUMN done_by TEXT"),
            ("sender_project", "ALTER TABLE messages ADD COLUMN sender_project TEXT"),
            ("recipient_project", "ALTER TABLE messages ADD COLUMN recipient_project TEXT"),
        ):
            if col not in mcols:
                conn.execute(ddl)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_msg_rproject ON messages(recipient_project, recipient, status, id)")
    if ver < 2:
        acols = {r[1] for r in conn.execute("PRAGMA table_info(agents)")}
        if "board_profile" not in acols:
            conn.execute("ALTER TABLE agents ADD COLUMN board_profile TEXT")
        conn.execute("DROP TABLE IF EXISTS tasks")  # 任务只看 board，agentmsg 不再有任务表
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def resolve_db(explicit=None, cwd=None, env=None):
    """账本定位器（S0）。返回 (Path, source)，source ∈ explicit/env/legacy/home。

    顺序：--db > AGENTMSG_DB > legacy（cwd 向上找 .agent-mail/mail.db，沿用旧项目库）
    > $AGENTMSG_HOME/mail.db（默认 ~/.agentmsg/mail.db）。
    """
    env = os.environ if env is None else env
    cwd = Path.cwd() if cwd is None else Path(cwd)
    if explicit:
        return Path(explicit).expanduser(), "explicit"
    if env.get("AGENTMSG_DB"):
        return Path(env["AGENTMSG_DB"]).expanduser(), "env"
    for d in (cwd, *cwd.parents):
        legacy = d / ".agent-mail" / "mail.db"
        if legacy.is_file():
            return legacy, "legacy"
    home = Path(env["AGENTMSG_HOME"]).expanduser() if env.get("AGENTMSG_HOME") else Path.home() / ".agentmsg"
    return home / "mail.db", "home"


def db_path(args):
    """解析账本路径（每份参数缓存一次）；legacy 解析打一行迁移提示，推用户搬库。"""
    p = getattr(args, "db_resolved", None)
    if p is None:
        p, source = resolve_db(args.db)
        args.db_resolved = p
        args.db_source = source
        if source == "legacy":
            print(f"note: 沿用 legacy 账本 {p}（建议迁入 ~/.agentmsg/mail.db；"
                  f"AGENTMSG_DB 或 --db 可覆盖，doctor 看解析）", file=sys.stderr)
    return p

def connect(args, register=True):
    """打开数据库连接。register=False 用于测试自管生命周期的连接，不进统一关闭登记。"""
    p = db_path(args)
    p.parent.mkdir(parents=True, exist_ok=True)
    fresh = not p.is_file()  # 新建库才 chmod 0600；存量库是用户的文件，永远不动权限
    conn = sqlite3.connect(p, timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL 坑位对策（zylos 文章）：busy_timeout 必设；短连接天然避免 checkpoint 饥饿
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    _migrate(conn)  # 版本步进（PRAGMA user_version），老库补齐缺列
    if fresh:
        try:
            os.chmod(p, 0o600)  # 信箱内容按私密处理（Windows 上 os.chmod 仅读/写位有效，近似 no-op，无害）
        except OSError:
            pass
    prune(conn, p)  # 懒清理，不设 cron
    recover_claims(conn)  # 崩溃滞留的认领过期回收（任何命令顺手做）
    if register:
        _open_conns.append(conn)
    return conn

_open_conns = []  # 弱需求：命令进程短命，退出前统一关，不依赖 GC 时机

def close_open_conns():
    """关闭 connect() 登记的所有连接。

    cmd_* 的连接要么是丢弃的返回值要么是局部变量，被 cursor 等循环引用挂着，
    引用计数不清、只能等分代 GC；Windows 下 GC 前删 .agent-mail/ 会撞 WinError 32
    （selfcheck 临时目录残留、测试 tearDown 报错都是它）。入口和测试收尾调用。
    cmd_watch 的长连接注册后同样由本函数关（watch 结束即进程退出，无害）。
    """
    while _open_conns:
        try:
            _open_conns.pop().close()
        except Exception:
            pass

def recover_claims(conn):
    """A：认领超租约（watcher 崩在 paste 前）→ 回到 pending 重投。"""
    conn.execute(
        "UPDATE messages SET status='pending', claimed_at=NULL, claim_token=NULL "
        "WHERE status='claimed' AND claimed_at < datetime('now', ?)",
        (f"-{CLAIM_LEASE_MINUTES} minutes",))
    conn.commit()

def prune(conn, root):
    conn.execute("DELETE FROM status_log WHERE created_at < datetime('now','-30 days')")
    old = conn.execute(
        "SELECT id, payload_path FROM messages "
        "WHERE status IN ('done','expired') AND created_at < datetime('now','-30 days')").fetchall()
    if old:
        for r in old:
            conn.execute("DELETE FROM messages WHERE id=?", (r["id"],))
        conn.commit()
        for r in old:  # 行删干净后清孤儿附件；只动自己 attachments 目录里的文件
            if r["payload_path"]:
                p = Path(r["payload_path"])
                try:
                    if p.is_file() and p.parent.name == "attachments" and p.parent.parent == root.parent:
                        p.unlink()
                except OSError:
                    pass

def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)

def out(rows, cols, as_json):
    if as_json:
        print(json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2))
        return
    for r in rows:
        print("  ".join(f"{c}={r[c]}" for c in cols if r[c] is not None))

RESERVED_NAMES = {"human", "relay", "system", "board"}  # human 是特殊收件人；其余防与设施撞名


def current_project(a):
    """project 上下文（解析/注册 scope 用）：--project > AGENTMSG_PROJECT > git 根目录名 > cwd 名。"""
    return getattr(a, "project", None) or os.environ.get("AGENTMSG_PROJECT") or guess_project()


def split_scoped(name):
    """'proj/dev' → ('proj','dev')；否则 (None, name)。"""
    proj, sep, role = name.partition("/")
    return (proj, role) if sep else (None, name)


def resolve_name(conn, name, project):
    """裸名解析。含 / 或 human → 原样；否则：
    legacy 裸名精确命中（地址不可变：已存在的地址不被 scope 静默重定向，reply 重发也靠它）
    → 当前 project scope → 全局同角色搜索，多处命中报歧义。
    查无此人时原样返回，由 need_agent 的「未注册」报错兜底。"""
    if not name or "/" in name or name == "human":
        return name
    if conn.execute("SELECT 1 FROM agents WHERE name=?", (name,)).fetchone():
        return name  # legacy 裸名本身是完整地址（scope=''），精确命中永远优先
    if project:
        scoped = f"{project}/{name}"
        if conn.execute("SELECT 1 FROM agents WHERE name=?", (scoped,)).fetchone():
            return scoped
    cands = [r["name"] for r in conn.execute(
        "SELECT name FROM agents WHERE instr(name, '/') > 0 "
        "AND substr(name, instr(name, '/') + 1) = ?", (name,)).fetchall()]
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        die(f"裸名 '{name}' 歧义，候选: {sorted(cands)}——用完整地址 project/name 或 --project 限定")
    return name


def need_agent(conn, name, role="收件人"):
    if name == "human":
        return
    if not conn.execute("SELECT 1 FROM agents WHERE name=?", (name,)).fetchone():
        known = [r["name"] for r in conn.execute("SELECT name FROM agents")]
        die(f"未注册的{role} '{name}'，已注册: {known or '（无，先 register）'} 或用 human")

def cmd_wait(a):
    conn = connect(a)
    cond, params = "recipient=? AND id>?", [resolve_name(conn, a.to, current_project(a)), a.after_id]
    if a.kind:
        cond += " AND kind=?"
        params.append(a.kind)
    if a.thread:  # D：只等指定 thread 的回信，跨任务/并发批次不串信
        cond += f" AND thread_id IN ({','.join('?' * len(a.thread))})"
        params += a.thread
    deadline = time.time() + a.timeout
    while True:
        rows = conn.execute(f"SELECT * FROM messages WHERE {cond} ORDER BY id", params).fetchall()
        if len(rows) >= a.expect:
            out(rows, ("id", "sender", "thread_id", "kind", "subject", "body"), a.json)
            return
        if time.time() >= deadline:
            print(f"timeout: {len(rows)}/{a.expect} 封到达（exit 124）", file=sys.stderr)
            sys.exit(124)
        time.sleep(2)

def cmd_agents(a):
    conn = connect(a)
    rows = conn.execute(
        "SELECT name,kind,project,board_profile,transport,tern_block_id,hc_target,state,state_updated_at,"
        "(state_updated_at < datetime('now',?)) AS stale "
        "FROM agents ORDER BY name", (f"-{STALE_MINUTES} minutes",)).fetchall()
    out(rows, ("name", "kind", "project", "board_profile", "transport", "tern_block_id", "hc_target", "state", "state_updated_at", "stale"), a.json)

def cmd_sweep(a):
    conn = connect(a)
    # C：working 不判死——长任务可能几小时不碰信箱；静默的 working 靠 agents 列表的
    # stale 标记 + tern capture 由主控裁决，不自动枪毙（详见方案 v2.1 §6）
    cur = conn.execute(
        "UPDATE agents SET state='offline' WHERE state IS NOT NULL "
        "AND state NOT IN ('offline','working') "
        "AND state_updated_at < datetime('now',?)", (f"-{STALE_MINUTES} minutes",))
    conn.commit()
    print(f"ok: {cur.rowcount} 个超时 agent 判死置 offline（working 豁免，防误杀长任务）")

# 黑/白名单共用的判定窗口：只看 capture 尾部（输入框在屏底；scrollback 里可能有
# 历史 prompt 残影——黑名单曾扫全屏，历史里一句话里带 `allow` 就永久 skip）。
TAIL_LINES = 15


def _tail(text):
    """capture 尾部 TAIL_LINES 行（空文本安全）。黑/白名单必须用同一个窗口判定。"""
    return "\n".join((text or "").splitlines()[-TAIL_LINES:])


def pane_unsafe(text):
    """B：capture 尾部出现审批/提问特征 → 视为 pane 不安全，暂缓投递。"""
    t = _tail(text).lower()
    return any(m in t for m in APPROVAL_MARKERS)

# 正向白名单（2026-12-17 soak 4a：黑名单词表会被中性审批框绕过——whiptail
# `Proceed with the scheduled cleanup job?` 无人值守被 relay 回车批准）。
# 光「没认出危险」不够，必须「认出了已知输入框」才允许 paste+enter。
# 判定只看 capture 尾部（输入框在屏底；scrollback 里可能有历史 prompt 残影）。
INPUT_BOX_PATTERNS = {
    # claude 空闲/工作：分隔线之间单独一行 ❯（输入框在；审批对话框会把输入框顶掉）
    # 实测样本：cap-final-A/B、capG-auto 尾部
    "claude": (r"(?m)^\s*❯\s*$",),
    # omp 空闲提示符就是 ❯（与 claude 同形；黑名单的 `❯ 1.` 是审批选项行，不冲突）
    "omp": (r"(?m)^\s*❯\s*$",),
    # devin：输入框占位文本 + 底栏（tern capture 实测 window2 block 1683627180061）
    "devin": (r"❭ Ask Devin", r"SWE-2\.\d+ Max"),
}
_ALL_BOX_PATTERNS = tuple(p for pats in INPUT_BOX_PATTERNS.values() for p in pats)

# capture 不可见形态的第二正向证据：kind → 前台程序名集合（小写、基名精确匹配；
# 带 .exe 后缀的先剥后缀再比）。子串匹配曾把 composer/compiler 误认成 omp。
# 刻意不含 shell——bash/pwsh 裸 shell 不算「已知 agent 形态」，omp 掉回 shell 也不放行。
KIND_PROGRAMS = {
    "omp": ("omp",),
    "claude": ("claude",),
    "devin": ("devin",),
}
_ALL_PROGRAMS = tuple(p for ps in KIND_PROGRAMS.values() for p in ps)


def process_matches_kind(block, kind=None):
    """第二正向证据：`tern process <block> --json` 的 foreground.name 属于该 kind 的
    已知程序集合（kind 未知 → 全部并集）。查不到/不认识/异常一律 False（fail-closed）。
    关键性质：agent 退出、前台掉回 shell 时不再匹配——shell 不在表里。"""
    try:
        pr = subprocess.run([TERN, "process", str(block), "--json"],
                            capture_output=True, text=True, timeout=10)
        if pr.returncode != 0:
            return False
        fg = (json.loads(pr.stdout) or {}).get("foreground") or {}
        name = os.path.basename(str(fg.get("name") or "")).lower()
    except Exception:
        return False
    if not name:
        return False
    if name.endswith(".exe"):  # Windows: omp.exe
        name = name[:-4]
    progs = KIND_PROGRAMS.get((kind or "").lower()) or _ALL_PROGRAMS
    return name in progs  # 精确匹配，不做子串


def pane_input_known(text, kind=None, block=None):
    """正向门，两路证据：
    - capture 有内容 → 尾部识别已知 agent 输入框特征（kind 未知 → 全部已知模式并集）；
    - capture 空/纯空白 → omp 原生交互形态的已知正常态（skills/tern/SKILL.md:72——capture
      不可见 ≠ pane 死了），改走第二证据：block 前台程序属于该 kind 已知程序（须传 block）。
    都不成立 False（调用方 fail-closed）。
    注意「工作态也算 known」——忙碌分流是静默门的职责，这道门只管「是不是未知的屏幕」。"""
    if (text or "").strip():
        tail = _tail(text)
        pats = INPUT_BOX_PATTERNS.get((kind or "").lower()) or _ALL_BOX_PATTERNS
        return any(re.search(p, tail) for p in pats)
    if block is not None:
        return process_matches_kind(block, kind)
    return False

def _tern(block, *rest, timeout=15):
    return subprocess.run([TERN, "send" if rest else "capture", str(block), *rest],
                          check=True, timeout=timeout, capture_output=True, text=True)

def capture(block):
    return _tern(block).stdout

def conn_db_file(conn):
    """连接打开的库文件绝对路径（SQLite database_list 即使相对路径打开也返回绝对）。"""
    return Path(conn.execute("PRAGMA database_list").fetchone()["file"])


def read_command(mid, db, recipient=None):
    """cwd 无关的取信命令：自带绝对 --db 与收件人地址（--as 身份声明），
    收件人在任何目录执行都打到同一个库、以正确身份取信。
    PATH 上有 agentmsg shim 用短形态；否则 sys.executable + 脚本绝对路径，自给自足。"""
    dbq = shlex.quote(str(db))
    aspart = f" --as {shlex.quote(recipient)}" if recipient else ""
    if shutil.which("agentmsg"):
        return f"agentmsg --db {dbq} read {mid}{aspart}"
    py = shlex.quote(sys.executable or "python3")
    script = shlex.quote(str(Path(__file__).resolve()))
    return f"{py} {script} --db {dbq} read {mid}{aspart}"


def notify_text(row, db):
    """只注入可信消息 ID、收件人地址（取信命令的 --as）和固定取信指引，
    不拼接正文/主题/线程等其余用户可控元数据。"""
    row = dict(row)
    mid = int(row["id"])
    return f"[agentmsg] 新消息 msg {mid}。\n取信: {read_command(mid, db, recipient=row.get('recipient'))}"

def claim_one(conn, name):
    """A：pending →(原子认领)→ claimed+租约+token。返回 None=没消息 / True=被抢 / dict=认领成功。"""
    row = conn.execute(
        "SELECT * FROM messages WHERE recipient=? AND status='pending' ORDER BY id LIMIT 1",
        (name,)).fetchone()
    if not row:
        return None
    token = uuid.uuid4().hex
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.execute(
        "UPDATE messages SET status='claimed', claimed_at=datetime('now'), claim_token=? "
        "WHERE id=? AND status='pending'", (token, row["id"]))
    conn.commit()
    if cur.rowcount != 1:
        return True  # 被别的 watcher 抢走
    return {**dict(row), "claim_token": token}

def finalize(conn, mid, token):
    """A：fencing——只有租约仍属于本 token 才能落 delivered。"""
    cur = conn.execute(
        "UPDATE messages SET status='delivered', delivered_at=datetime('now') "
        "WHERE id=? AND status='claimed' AND claim_token=?", (mid, token))
    conn.commit()
    return cur.rowcount == 1

def revert(conn, mid, token):
    """回退到 pending。自身也不许抛：回退失败时消息留在 claimed，2 分钟租约到期
    由 recover_claims 兜底回收——宁可慢不可崩。"""
    try:
        cur = conn.execute(
            "UPDATE messages SET status='pending', claimed_at=NULL, claim_token=NULL "
            "WHERE id=? AND status='claimed' AND claim_token=?", (mid, token))
        conn.commit()
        return cur.rowcount == 1
    except Exception as e:
        print(f"warn: msg {mid} 回退失败（留 claimed，租约到期由 recover 兜底）: {e}", file=sys.stderr)
        try:
            conn.rollback()
        except Exception:
            pass
        return False

def _guard(conn, name, fn):
    """binding 查询/claim 的收容。返回 (True, 结果) 或 (False, None)——
    库异常（连接断、锁冲突、半截事务）时回滚解毒 + warn，绝不把异常甩给 relay 杀掉整轮。"""
    try:
        return True, fn()
    except Exception as e:
        try:
            conn.rollback()  # 半截事务会毒化共享连接，后续所有操作连锁失败
        except Exception:
            pass
        print(f"warn: {name} 投递前准备失败（binding/claim）: {e}", file=sys.stderr)
        return False, None


def _claim_row(conn, name):
    """认领一封待投消息。返回 (status, row)：status 非 None 时调用方直接返回它，
    row 为 None。tern 与 hc 两条投递路径共用的认领骨架。"""
    ok, got = _guard(conn, name, lambda: claim_one(conn, name))
    if not ok:
        return "failed", None
    if got is None:
        return "empty", None
    if got is True:
        return "busy", None
    return None, got


def _revert_row(conn, row):
    """把认领的这条消息退回 pending（fencing 按 claim_token；回退失败由租约兜底）。"""
    return revert(conn, row["id"], row["claim_token"])


def deliver_one(conn, name):
    """投一封。返回 'empty'|'unbound'|'busy'|'skipped'|'failed'|'dead'|'delivered'。
    每次调用都重读绑定（C：重绑/换 pane 立即生效，旧 watcher 不再打旧 pane）。"""
    ok, ag = _guard(conn, name, lambda: conn.execute(
        "SELECT name,kind,transport,tern_block_id,hc_target FROM agents WHERE name=?", (name,)).fetchone())
    if not ok:
        return "failed"
    if ag and ag["transport"] == "hc":
        return deliver_one_hc(conn, name, ag["hc_target"])
    if not ag or ag["transport"] != "tern" or not ag["tern_block_id"]:
        return "unbound"
    status, row = _claim_row(conn, name)
    if status is not None:
        return status
    try:
        # 静默门：输出未静默（agent 在干活）→ 不注入。对主屏/备用屏 TUI 都生效
        # （判定走 PTY 输出流，不依赖画面），补 capture 对 alt-screen 失明的洞
        wr = subprocess.run([TERN, "wait", str(ag["tern_block_id"]),
                             "--until", f"idle={IDLE_GATE_MS}",
                             "--timeout", str(WAIT_QUIET_TIMEOUT_S)],
                            capture_output=True, text=True,
                            timeout=WAIT_QUIET_TIMEOUT_S + 5)
        if wr.returncode == 124:
            # 真超时：输出未静默，agent 在干活——保持 pending 下轮再试
            _revert_row(conn, row)
            print(f"skip: msg {row['id']} 暂缓——pane 输出未静默（疑似忙，wait_exit=124），保持 pending", file=sys.stderr)
            return "skipped"
        if wr.returncode != 0:
            # 其它非 0（实测 exit 1 + `no block is called`）：block 不存在——pane 已死或换 id。
            # 与「忙」完全不同的处境：等再久也不会好，必须重绑。按 unbound 模式交由调用方
            # 在状态跃迁时 warn（不在这里逐轮刷屏），消息保持 pending 不丢。
            _revert_row(conn, row)
            return "dead"
        cap = capture(ag["tern_block_id"])
        if pane_unsafe(cap):  # B1 负向黑名单：审批/提问特征
            _revert_row(conn, row)
            print(f"skip: msg {row['id']} 暂缓——pane 疑似在等审批/提问，保持 pending 稍后重试", file=sys.stderr)
            return "skipped"
        if not pane_input_known(cap, ag["kind"], block=ag["tern_block_id"]):  # B2 正向白名单
            _revert_row(conn, row)  # whiptail 式中性审批框就是这样被黑名单放过的
            print(f"skip: msg {row['id']} 暂缓——capture 尾部识别不出 {ag['kind'] or '已知 agent'} 的输入框特征"
                  f"（未知屏幕不代按，保持 pending）", file=sys.stderr)
            return "skipped"
        if not cap.strip():
            # omp 原生形态：白名单这道保护对它实质不生效（屏幕不可见），必须明示
            print(f"warn: msg {row['id']} —— {name} capture 不可见（omp 原生形态），"
                  f"仅静默门+黑名单+进程证据兜底，无输入框白名单保护", file=sys.stderr)
        tfd = acquire_target_lock("tern", ag["tern_block_id"])  # 跨库同 pane 互斥：关键段串行
        if tfd is None:
            _revert_row(conn, row)
            print(f"skip: msg {row['id']} 暂缓——block {ag['tern_block_id']} 正被别的投递进程占用，保持 pending", file=sys.stderr)
            return "skipped"
        try:
            _tern(ag["tern_block_id"], "paste", notify_text(row, conn_db_file(conn)))
            _tern(ag["tern_block_id"], "keys", "enter")
        finally:
            release_lock(tfd)
        if finalize(conn, row["id"], row["claim_token"]):
            print(f"delivered: msg {row['id']} → {name} (block {ag['tern_block_id']})", flush=True)  # 管道下块缓冲，kill 会丢证据
            return "delivered"
        return "busy"  # 租约被回收：别动，等新一轮
    except Exception as e:
        _revert_row(conn, row)
        print(f"warn: msg {row['id']} 投递失败已退回队列: {e}", file=sys.stderr)
        return "failed"


def deliver_one_hc(conn, name, target):
    """herdr-core (hc) 投递：沿用相同的消息认领、租约、fencing 和回退机制。
    hc send 是 paste+Enter 的原子提交；delivered 仅意味着 hc 接受提交，不代表 Agent 已处理。
    """
    if not target:
        return "unbound"
    status, row = _claim_row(conn, name)
    if status is not None:
        return status
    try:
        from agentmsg_hc import submit_notification
        tfd = acquire_target_lock("hc", target)  # 跨库同终端互斥：探测+提交串行
        if tfd is None:
            _revert_row(conn, row)
            print(f"skip: msg {row['id']} 暂缓——hc target={target} 正被别的投递进程占用，保持 pending", file=sys.stderr)
            return "skipped"
        try:
            accepted, reason = submit_notification(target, notify_text(row, conn_db_file(conn)))
        finally:
            release_lock(tfd)
        if not accepted:
            _revert_row(conn, row)
            print(f"skip: msg {row['id']} 暂缓——{reason}，保持 pending", file=sys.stderr)
            return "skipped"
        if finalize(conn, row["id"], row["claim_token"]):
            print(f"delivered: msg {row['id']} → {name} (hc target={target})", flush=True)
            return "delivered"
        return "busy"
    except Exception as e:
        _revert_row(conn, row)
        print(f"warn: msg {row['id']} hc 投递失败或结果不明，已退回队列: {e}", file=sys.stderr)
        return "failed"

def lock_slug(name):
    """收件人/目标名 → 锁文件名安全 slug。scoped 名 itcr/dev 含 /，直拼路径会 ENOENT；
    percent 编码是单射，不同名永不撞锁（裸名不含特殊字符时文件名不变）。"""
    return quote(str(name), safe="")


def _lock_nb(fd):
    """非阻塞拿 OS 级互斥锁；被持有抛 OSError。锁随 fd 关闭/进程死亡（含 kill -9）自动释放。"""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:  # Windows：msvcrt 字节锁，语义同为随 fd/进程释放
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def acquire_lock(lockfile):
    """B：投递互斥（同 pane 并发 paste 会交叠）。flock/msvcrt 内核级锁——
    无残留锁概念、无需心跳、永不删锁文件（文件存在 ≠ 上锁，删除锁文件反而会劈裂互斥域）。
    拿到返回 fd（调用方必须保持引用，关闭即释放）；已被持有返回 None。"""
    fd = os.open(lockfile, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _lock_nb(fd)
    except OSError:
        os.close(fd)
        return None
    try:  # pid 只是给运维看的线索，写不进去不影响互斥
        os.ftruncate(fd, 0)
        os.write(fd, f"pid={os.getpid()}\n".encode())
    except OSError:
        pass
    return fd


def release_lock(fd):
    """释放 acquire_lock 拿到的锁（关闭 fd 即释放；进程退出时内核兜底）。"""
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def lock_held(lockfile):
    """只读探测锁是否正被持有（doctor 用）：文件不存在或能立即拿到 = 空闲。"""
    try:
        fd = os.open(lockfile, os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            _lock_nb(fd)
        except OSError:
            return True
        return False  # 拿到了 = 空闲；except/finally 的 close 顺手放掉
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def target_lock_dir():
    """跨库全局互斥锁目录：AGENTMSG_LOCK_DIR（测试钩子）> $AGENTMSG_HOME/locks > ~/.agentmsg/locks。
    限制：互斥域按「同一用户同一台机器同一个锁目录」成立——不同 AGENTMSG_HOME 的进程互斥域分裂，跨机无效。"""
    env = os.environ
    if env.get("AGENTMSG_LOCK_DIR"):
        return Path(env["AGENTMSG_LOCK_DIR"]).expanduser()
    home = Path(env["AGENTMSG_HOME"]).expanduser() if env.get("AGENTMSG_HOME") else Path.home() / ".agentmsg"
    return home / "locks"


def acquire_target_lock(transport, target):
    """跨库/同库同 pane 的全局互斥：投递关键段（paste+Enter / hc 提交）按 transport+target 串行。
    非阻塞——抢不到或锁设施不可用都返回 None，调用方按 fail-closed 暂缓（下轮再来），绝不并发 paste。"""
    try:
        d = target_lock_dir()
        d.mkdir(parents=True, exist_ok=True)
        return acquire_lock(d / f"target-{transport}-{lock_slug(target)}.lock")
    except OSError as e:
        print(f"warn: target 锁不可用（{e}），本轮暂缓投递", file=sys.stderr)
        return None

def relay_round(conn):
    """一轮：对所有 tern/hc 收件人各投一封（deliver_one 每封自带认领/租约/fencing）。
    每轮重查注册表（新注册即生效）。非 tern/hc transport 归各自的投递进程，relay 不碰。
    统一互斥域：每收件人每轮先抢 watch-<name>.lock——被 per-agent watcher（或别的投递者）
    持有则本轮跳过该收件人（'locked'），relay 与 fallback 永不同时对同一目标投递。
    返回 {name: status}。"""
    names = [r["name"] for r in conn.execute(
        "SELECT name FROM agents WHERE transport IN ('tern','hc') ORDER BY name")]
    lockdir = conn_db_file(conn).parent
    out = {}
    for n in names:
        try:
            fd = acquire_lock(lockdir / f"watch-{lock_slug(n)}.lock")
        except OSError as e:
            print(f"warn: {n} 收件人锁不可用（{e}），本轮跳过", file=sys.stderr)
            out[n] = "failed"
            continue
        if fd is None:
            out[n] = "locked"  # per-agent fallback 持有中——它自己会投，relay 不抢
            continue
        try:
            out[n] = deliver_one(conn, n)
        except Exception as e:  # 收容：单收件人异常不拖垮整个 relay（claim/binding 之外的漏网）
            try:
                conn.rollback()  # 防半截事务毒化共享连接
            except Exception:
                pass
            print(f"warn: {n} 投递异常已跳过: {e}", file=sys.stderr)
            out[n] = "failed"
        finally:
            release_lock(fd)
    return out


def _tern_live_blocks():
    """`tern ls --json` → 现存活 block id 集合；命令失败/坏 JSON 返回 None（不据此判死）。"""
    try:
        pr = subprocess.run([TERN, "ls", "--json"], capture_output=True, text=True, timeout=10)
        if pr.returncode != 0:
            return None
        d = json.loads(pr.stdout or "{}")
    except Exception:
        return None
    live = set()
    for s in (d.get("sessions") or []):
        for t in (s.get("tabs") or []):
            for b in (t.get("blocks") or []):
                if b.get("live", True) and b.get("id") is not None:
                    live.add(int(b["id"]))
    return live


def _hc_live_targets():
    """`hc ls --json` → 活 terminal 的 address/name 集合；命令失败/坏 JSON 返回 None。"""
    try:
        pr = subprocess.run([HC, "ls", "--json"], capture_output=True, text=True, timeout=10)
        if pr.returncode != 0:
            return None
        d = json.loads(pr.stdout or "{}")
    except Exception:
        return None
    live = set()
    for t in (d.get("terminals") or []):
        if t.get("state", "live") != "live":
            continue
        for k in ("address", "name"):
            if t.get(k):
                live.add(str(t[k]))
    return live


def scan_agents(conn):
    """扫 tern/hc 现状，刷新 agents 的存活心跳/offline（只改 state 与 state_updated_at，
    不碰 binding；探测失败不判死）。返回 {name: alive}（仅「有 target 且探测成功」的 agent）。"""
    rows = conn.execute(
        "SELECT name,transport,tern_block_id,hc_target,state FROM agents").fetchall()
    need_tern = any(r["transport"] == "tern" and r["tern_block_id"] for r in rows)
    need_hc = any(r["transport"] == "hc" and r["hc_target"] for r in rows)
    tern_live = _tern_live_blocks() if need_tern else None
    hc_live = _hc_live_targets() if need_hc else None
    out = {}
    for r in rows:
        alive = None
        if r["transport"] == "tern" and r["tern_block_id"]:
            if tern_live is not None:
                alive = int(r["tern_block_id"]) in tern_live
        elif r["transport"] == "hc" and r["hc_target"]:
            if hc_live is not None:
                tgt = str(r["hc_target"])
                alive = tgt in hc_live or tgt.rsplit("/", 1)[-1] in hc_live
        if alive is None:
            continue  # 无 target（控制身份）或探测失败：不动
        out[r["name"]] = alive
        if alive:
            conn.execute(
                "UPDATE agents SET state_updated_at=datetime('now'), "
                "state=CASE WHEN state='offline' THEN 'idle' ELSE state END WHERE name=?",
                (r["name"],))
        elif r["state"] != "offline":
            conn.execute("UPDATE agents SET state='offline' WHERE name=?", (r["name"],))
    conn.commit()
    return out


def cmd_relay(a):
    """单投递进程（S1）：一个进程服务所有 tern/hc agent，按目标串行，SQLite 仍是唯一真相。"""
    conn = connect(a)
    lockpath = db_path(a).parent / "relay.lock"
    lockfd = acquire_lock(lockpath)
    if lockfd is None:
        if getattr(a, "once", False):
            # cron 场景的 --once：常驻 relay 正在投等于「本轮有人管」，不是失败——exit 0 不污染 cron 告警
            print(f"skip: 另一个 relay 正在投递（持锁 pid 见 {lockpath}），--once 直接退出", file=sys.stderr)
            sys.exit(0)
        die(f"另一个 relay 正在投递（持锁 pid 见 {lockpath}；pgrep -af 'watch --all' 核实）")
    last = {}  # 每 agent 上次状态：unbound 只在状态跃迁时 warn 一次，不刷屏
    last_scan = 0.0  # 启动立刻扫一轮 tern/hc 现状（刷新 agents 心跳 / 标 offline）
    last_alive = {}
    print(f"relaying all agents，每 {a.interval}s 一轮，Ctrl-C 退出", flush=True)
    last_recover = time.time()
    try:
        while True:
            statuses = relay_round(conn)
            for n, st in statuses.items():
                if st != last.get(n):  # 状态跃迁才 warn，不逐轮刷屏
                    if st == "unbound":
                        print(f"warn: {n} 未绑定有效 Tern block / hc 终端地址，暂不投递", file=sys.stderr)
                    elif st == "dead":
                        blk = conn.execute("SELECT tern_block_id FROM agents WHERE name=?", (n,)).fetchone()
                        blk = blk["tern_block_id"] if blk else "?"
                        print(f"warn: {n} 的 pane 不存在（block {blk} 已死或换 id），投递暂停——"
                              f"确认后用 register {n} --block <新id> --rebind 重绑", file=sys.stderr)
                last[n] = st
            if time.time() - last_recover > 60:  # 其他投递进程崩溃滞留的认领，每分钟过期回收一次
                recover_claims(conn)
                last_recover = time.time()
            if time.time() - last_scan >= SCAN_INTERVAL_S:  # 每 10 秒扫 tern/hc 现状，刷心跳
                try:
                    alive = scan_agents(conn)
                except Exception as e:
                    print(f"warn: pane 扫描失败: {e}", file=sys.stderr)
                    alive = {}
                for n, ok in alive.items():
                    prev = last_alive.get(n)
                    if prev is not False and not ok:
                        print(f"warn: {n} 的 pane 不在当前 tern/hc 清单里（target 已死）——已标 offline，"
                              f"确认后 register {n} --rebind 重绑", file=sys.stderr)
                    elif prev is False and ok:
                        print(f"ok: {n} 的 pane 回到清单", file=sys.stderr)
                    last_alive[n] = ok
                last_scan = time.time()
            if "delivered" not in statuses.values():
                if a.once:
                    return  # 一轮无投递即清空完毕（适合 cron）；skipped/failed 留给下次
                time.sleep(a.interval)  # 有投递则不睡，立刻抽干队列
    except KeyboardInterrupt:
        pass
    finally:
        release_lock(lockfd)  # 只放自己的 fd；锁文件永不删（删了反而劈裂互斥域）


def cmd_watch(a):
    if getattr(a, "all", False):
        if a.name:
            die("watch 的 name 与 --all 互斥：要么 watch <name>，要么 watch --all")
        cmd_relay(a)
        return
    if not a.name:
        die("watch 需要 <name> 或 --all")
    conn = connect(a)
    a.name = resolve_name(conn, a.name, current_project(a))
    if not conn.execute("SELECT 1 FROM agents WHERE name=?", (a.name,)).fetchone():
        die(f"未注册的 agent: {a.name}")
    lockpath = db_path(a).parent / f"watch-{lock_slug(a.name)}.lock"
    lockfd = acquire_lock(lockpath)
    if lockfd is None:
        die(f"另一个 watcher/relay 正在投递 {a.name}（持锁 pid 见 {lockpath}；"
            f"relay 轮转间隙再试，或确认持锁进程）")
    def loop(once):
        while True:
            st = deliver_one(conn, a.name)
            if st == "unbound":
                print(f"warn: {a.name} 未绑定有效 Tern block / hc 终端地址，暂不投递", file=sys.stderr)
            if st == "dead":
                print(f"warn: {a.name} 的 pane 不存在（block 已死或换 id）——"
                      f"确认后用 register {a.name} --block <新id> --rebind 重绑", file=sys.stderr)
            if st == "delivered" or (once and st == "busy"):
                continue
            if once:
                return  # empty/unbound/skipped/failed 都停：留给下一次 cron/常驻实例
            time.sleep(a.interval)
    print(f"watching {a.name}，每 {a.interval}s 查一次，Ctrl-C 退出", flush=True)
    try:
        loop(a.once)
    except KeyboardInterrupt:
        pass
    finally:
        release_lock(lockfd)  # 只放自己的 fd，不碰锁文件本身

def guess_project(cwd=None):
    """项目名猜测：cwd 向上找 .git 取根目录名；找不到取 cwd 名（与 CONTEXT.md 一致）。"""
    cwd = Path.cwd() if cwd is None else Path(cwd)
    for d in (cwd, *cwd.parents):
        if (d / ".git").exists():
            return d.name
    return cwd.name


def cmd_doctor(a):
    """只读体检：打印定位器解析、运行环境与账本现状。不建库、不迁移、不清理。"""
    p, source = resolve_db(a.db)
    info = {
        "db": str(p), "source": source, "exists": p.is_file(),
        "script": str(Path(__file__).resolve()),
        "python": f"{sys.executable} ({sys.version.split()[0]})",
        "shim": shutil.which("agentmsg"),
        "project": guess_project(),
        "warnings": [],
    }
    if source == "legacy":
        info["warnings"].append("沿用 legacy 项目库，建议迁入 ~/.agentmsg/mail.db")
    if not info["shim"]:
        info["warnings"].append("PATH 上没有 agentmsg shim，取信通知将用 python+脚本绝对路径形态")
    if p.is_file():
        info["size_bytes"] = p.stat().st_size
        conn = sqlite3.connect(str(p), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            info["journal"] = conn.execute("PRAGMA journal_mode").fetchone()[0]
            ag = conn.execute("SELECT transport, COUNT(*) n FROM agents GROUP BY transport").fetchall()
            names = [r["name"] for r in conn.execute("SELECT name FROM agents ORDER BY name")]
            info["agents"] = {
                "total": sum(r["n"] for r in ag),
                "by_transport": {r["transport"]: r["n"] for r in ag},
                "names": names,
            }
            q = conn.execute("SELECT status, COUNT(*) n FROM messages GROUP BY status").fetchall()
            info["queue"] = {r["status"]: r["n"] for r in q}
            locks = sorted(x.name for x in p.parent.glob("watch-*.lock"))
            if (p.parent / "relay.lock").exists():
                locks.append("relay.lock")
            info["locks"] = [  # 文件存在 ≠ 上锁（flock 语义下锁文件永不删）；标注真实持锁状态
                f"{n}({'held' if lock_held(p.parent / n) else 'free'})" for n in locks]
            info["target_lock_dir"] = str(target_lock_dir())
            att = p.parent / "attachments"
            info["attachments"] = sum(1 for x in att.iterdir() if x.is_file()) if att.is_dir() else 0
        finally:
            conn.close()
    else:
        info["warnings"].append("账本不存在，将在第一条命令时创建")
    if a.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    print(f"db: {info['db']} (source: {source}" + (f", {info['size_bytes']} bytes)" if info["exists"] else ", 不存在)"))
    print(f"script: {info['script']}")
    print(f"python: {info['python']}")
    print(f"shim: {info['shim'] or '（无）'}")
    print(f"project: {info['project']}")
    if info["exists"]:
        print(f"journal: {info['journal']}")
        ag = info["agents"]
        byt = " ".join(f"{k}={v}" for k, v in sorted(ag["by_transport"].items()))
        print(f"agents: total={ag['total']} {byt}" + (f" — {', '.join(ag['names'])}" if ag["names"] else ""))
        order = ("pending", "claimed", "delivered", "read", "done", "expired")
        q = info["queue"]
        print("queue: " + " ".join(f"{k}={q.get(k, 0)}" for k in order))
        print(f"locks: {', '.join(info['locks']) or '（无）'}")
        print(f"attachments: {info['attachments']} files")
    for w in info["warnings"]:
        print(f"warning: {w}", file=sys.stderr)


def cmd_init(a):
    connect(a)
    p = db_path(a)
    hint = "，.agent-mail/ 记得加 .gitignore" if ".agent-mail" in p.parts else ""
    print(f"ok: {p}（WAL 已启用{hint}）")


def cmd_register(a):
    conn = connect(a)
    if sum(x is not None for x in (a.block, a.hc_target)) > 1:
        die("不可同时指定 --block (Tern) 和 --hc-target (herdr-core)")
    # scope 化（先加能力不改默认）：显式 project/name 或 --project/AGENTMSG_PROJECT 才进 scope；
    # 裸名照旧是 legacy 全局地址（大小写保留）。scope 名一律归一小写，防 Dev/dev 双地址。
    name = a.name
    proj = getattr(a, "project", None) or os.environ.get("AGENTMSG_PROJECT")
    if "/" in name:
        p, role = split_scoped(name)
        if not p or not role or "/" in role:
            die(f"地址须为 project/name 恰好两段: '{name}'")
        name = f"{p.lower()}/{role.lower()}"
    elif proj:
        name = f"{proj.lower()}/{name.lower()}"
    if name.strip() != name or any(c in name for c in " \t\n\r"):
        die(f"地址不可含空白字符: '{name}'")
    if name.lower() in RESERVED_NAMES:
        die(f"'{name}' 是保留名（{sorted(RESERVED_NAMES)}），不可注册")
    project, _ = split_scoped(name)
    old = conn.execute(
        "SELECT kind,tern_block_id,hc_target,transport,state FROM agents WHERE name=?",
        (name,)).fetchone()
    if a.hc_target is not None:
        transport, block, hc_target = "hc", None, a.hc_target
    elif a.block is not None:
        transport, block, hc_target = "tern", a.block, None
    elif old and old["transport"] != "herdr":
        # 无 target 重注册（改 kind 等）：原样保留旧 transport/绑定——dsh 等 relay 不认但
        # 有自己投递进程的 transport 不得洗回 tern。唯一例外是已移除的 herdr：归一为未绑定
        # tern，让 relay 以 unbound 提示重绑（迁移语义，README 契约）
        transport, block, hc_target = old["transport"], old["tern_block_id"], old["hc_target"]
    else:
        transport, block, hc_target = "tern", None, None  # 新注册无 target / 遗留 herdr：未绑定 tern

    explicit = a.block is not None or a.hc_target is not None
    if old and explicit:
        had_target = old["tern_block_id"] is not None or old["hc_target"] is not None
        same = (transport, block, hc_target) == (old["transport"], old["tern_block_id"], old["hc_target"])
        if had_target and not same and not getattr(a, "rebind", False):
            oldshown = old["hc_target"] if old["transport"] == "hc" else old["tern_block_id"]
            newshown = hc_target if transport == "hc" else block
            die(f"'{name}' 已绑定 {old['transport']} target={oldshown}，改为 {transport} target={newshown} 是重绑——"
                f"确认换绑加 --rebind（撞名/静默改投防护）")

    changed = not old or (
        transport, block, hc_target
    ) != (old["transport"], old["tern_block_id"], old["hc_target"])
    state = "idle" if changed else old["state"] or "idle"
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO agents(name,kind,tern_block_id,hc_target,transport,state,state_updated_at,project,board_profile) "
        "VALUES(?,?,?,?,?,?,datetime('now'),?,?) "
        "ON CONFLICT(name) DO UPDATE SET "
        "kind=COALESCE(excluded.kind,agents.kind),"
        "tern_block_id=excluded.tern_block_id,"
        "hc_target=excluded.hc_target,"
        "transport=excluded.transport,"
        "state=excluded.state,"
        "state_updated_at=datetime('now'),"
        "project=COALESCE(excluded.project,agents.project),"
        "board_profile=COALESCE(excluded.board_profile,agents.board_profile)",
        (name, a.kind, block, hc_target, transport, state, project,
         getattr(a, "board_profile", None)))
    conn.commit()
    shown = hc_target if transport == "hc" else block
    print(f"ok: {name} (kind={a.kind} transport={transport} target={shown})")

def cmd_send(a):
    conn = connect(a)
    proj = current_project(a)
    sender = resolve_name(conn, a.sender, proj)
    to = resolve_name(conn, a.to, proj)
    need_agent(conn, sender, "发件人")
    need_agent(conn, to, "收件人")
    r = conn.execute(
        "SELECT state, tern_block_id, hc_target, (state_updated_at < datetime('now',?)) AS stale "
        "FROM agents WHERE name=?",
        (f"-{STALE_MINUTES} minutes", to)).fetchone()
    # 只对有投递 target 的收件人告警：纯控制身份（soakctl 类）不自报状态，
    # 租约过期是必然事件，告警是纯噪音（SUMMARY-4b）
    if r and r["stale"] and r["state"] != "offline" and (r["tern_block_id"] or r["hc_target"]):
        print(f"warn: {to} 状态 {r['state']} 已超 {STALE_MINUTES} 分钟未更新，可能已死——先 sweep 或等它自证", file=sys.stderr)
    body = a.body if a.body is not None else sys.stdin.read()
    thread = a.thread or f"t{secrets.token_hex(3)}"
    sender_project, _ = split_scoped(sender)
    recipient_project, _ = split_scoped(to)
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.execute(
        "INSERT INTO messages(sender,recipient,thread_id,kind,subject,body,sender_project,recipient_project) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (sender, to, thread, a.kind, a.subject, body, sender_project, recipient_project))
    mid = cur.lastrowid
    if a.file:
        src = Path(a.file)
        if not src.is_file():
            die(f"附件不存在: {src}")
        dest = db_path(a).parent / "attachments" / f"{mid}-{src.name}"
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(src, dest)
        conn.execute("UPDATE messages SET payload_path=? WHERE id=?", (str(dest), mid))
    conn.commit()
    print(f"ok: msg {mid} → {to} thread={thread}")

def cmd_inbox(a):
    conn = connect(a)
    proj = current_project(a)
    agent = resolve_name(conn, a.agent, proj)
    # 默认视图 = 未消费（pending+claimed+delivered）：relay 几秒就把 pending 翻成 delivered，
    # 只查 pending 会让 inbox 在投递后立刻空白——验链假阴性。read/done/expired 归 --all。
    st = "" if a.all else " AND status IN ('pending','claimed','delivered')"
    cond, params = f"recipient=?{st}", [agent]
    if getattr(a, "project", None) or os.environ.get("AGENTMSG_PROJECT"):
        cond += " AND sender_project=?"  # legacy 裸名 sender 无 project：过滤模式下本就不属于任何项目
        params.append(proj)
    rows = conn.execute(
        f"SELECT id,sender,thread_id,kind,subject,status,created_at FROM messages "
        f"WHERE {cond} ORDER BY id", params).fetchall()
    out(rows, ("id", "sender", "thread_id", "kind", "subject", "status", "created_at"), a.json)

def caller_identity(a):
    """身份声明（CONTEXT：声明而非验证，本机互信前提）：--as > AGENTMSG_AS。
    None=未声明，走 legacy 宽容路径。"""
    return getattr(a, "as_", None) or os.environ.get("AGENTMSG_AS") or None


def cmd_read(a):
    conn = connect(a)
    r = conn.execute("SELECT * FROM messages WHERE id=?", (a.id,)).fetchone()
    if not r:
        die(f"消息不存在: {a.id}")
    me = caller_identity(a)
    if me and me != r["recipient"] and me != "human":
        die(f"read 只能由收件人进行：消息 {a.id} 的收件人是 '{r['recipient']}'，"
            f"你声明的是 '{me}'（human 可读全部）")
    # 只有收件人本人（或未声明的 legacy 路径）翻 read；human 代读不扰动收件人状态机
    if me != "human":
        conn.execute(
            "UPDATE messages SET status='read', read_at=COALESCE(read_at,datetime('now')) "
            "WHERE id=? AND status IN ('pending','delivered')", (a.id,))
        conn.commit()
    # 输出当前真实状态：从 delivered 读取后应看到 read，而不是旧快照。
    r = conn.execute("SELECT * FROM messages WHERE id=?", (a.id,)).fetchone()
    if a.json:
        print(json.dumps(dict(r), ensure_ascii=False, indent=2))
        return
    print(f"[{r['id']}] {r['sender']} → {r['recipient']}  thread={r['thread_id']} kind={r['kind']} status={r['status']}")
    if r["subject"]:
        print(f"subject: {r['subject']}")
    print(r["body"])
    if r["payload_path"]:
        print(f"[附件] {r['payload_path']}")

def cmd_reply(a):
    conn = connect(a)
    r = conn.execute("SELECT sender,recipient,thread_id FROM messages WHERE id=?", (a.id,)).fetchone()
    if not r:
        die(f"消息不存在: {a.id}")
    me = caller_identity(a)
    if me and me != r["recipient"]:
        die(f"reply 只能由收件人进行：消息 {a.id} 的收件人是 '{r['recipient']}'，"
            f"你声明的是 '{me}'（回信即署名收件人，human 也不例外——人要发信用 send）")
    sys.argv = ["agentmsg", "send", r["recipient"], r["sender"], a.body, "--thread", r["thread_id"], "--kind", "reply"]
    args2 = build().parse_args(sys.argv[1:])
    args2.db = a.db
    cmd_send(args2)

def cmd_done(a):
    conn = connect(a)
    r = conn.execute("SELECT recipient FROM messages WHERE id=?", (a.id,)).fetchone()
    if not r:
        print(f"error: 消息不存在 {a.id}")
        sys.exit(1)
    if a.by != r["recipient"]:
        die(f"done 只能由收件人标记：消息 {a.id} 的收件人是 '{r['recipient']}'，你给的是 '{a.by}'")
    cur = conn.execute(
        "UPDATE messages SET status='done', done_at=datetime('now'), done_by=? WHERE id=?",
        (a.by, a.id))
    conn.commit()
    print(f"ok: {cur.rowcount} 条标记 done（收件人 {a.by}）")

def cmd_status(a):
    conn = connect(a)
    agent = resolve_name(conn, a.agent, current_project(a))
    if not conn.execute("SELECT 1 FROM agents WHERE name=?", (agent,)).fetchone():
        die(f"未注册的 agent '{agent}'，先 register 再报状态")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO status_log(agent,state,detail) VALUES(?,?,?)", (agent, a.state, a.detail))
    conn.execute("UPDATE agents SET state=?, state_updated_at=datetime('now') WHERE name=?", (a.state, agent))
    conn.commit()
    print(f"ok: {agent} → {a.state}")

def cmd_log(a):
    conn = connect(a)
    rows = conn.execute(
        "SELECT agent,state,detail,created_at FROM status_log WHERE created_at > datetime(?) ORDER BY id DESC",
        (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - a.days * 86400)),)).fetchall()
    if a.agent:
        rows = [r for r in rows if r["agent"] == a.agent]
    out(rows, ("agent", "state", "detail", "created_at"), a.json)

def cmd_selfcheck(a):
    """自检：在临时目录跑一遍完整命令链（不含 wait/watch），全部通过打印 selfcheck: OK。"""
    steps = [
        ("init",        ["init"]),
        ("register",    ["register", "alice"]),
        ("register",    ["register", "bob"]),
        ("send",        ["send", "bob", "alice", "hello", "--subject", "hi"]),
        ("inbox",       ["inbox", "alice"]),
        ("read",        ["read", "1"]),
        ("reply",       ["reply", "1", "got it"]),
        ("done",        ["done", "1", "--by", "alice"]),
        ("status",      ["status", "bob", "working", "selfcheck"]),
        ("log",         ["log"]),
        ("sweep",       ["sweep"]),
    ]
    tmp = Path(tempfile.mkdtemp(prefix="agentmsg-selfcheck-"))
    try:
        for name, argv in steps:
            try:
                ns = build().parse_args(["--db", str(tmp / ".agent-mail" / "mail.db"), *argv])
                try:
                    ns.fn(ns)
                finally:
                    close_open_conns()  # 不关的话 Windows 下 rmtree 撞 WinError 32，目录成残留
            except SystemExit as e:
                if e.code:
                    raise
            except Exception as e:
                print(f"selfcheck: FAIL at {name}: {e}", file=sys.stderr)
                sys.exit(1)
            print(f"ok: {name}")
        print("selfcheck: OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def build():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=None, help="账本路径；缺省走定位器：--db > AGENTMSG_DB > legacy .agent-mail > ~/.agentmsg")
    p.add_argument("--project", default=None, help="project 上下文：裸名解析 scope（缺省取 AGENTMSG_PROJECT 或 git 根目录名）")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("init").set_defaults(fn=cmd_init)
    q = s.add_parser("agents"); q.add_argument("--json", action="store_true"); q.set_defaults(fn=cmd_agents)
    q = s.add_parser("wait"); q.add_argument("to"); q.add_argument("--expect", type=int, default=1)
    q.add_argument("--after-id", type=int, default=0, dest="after_id"); q.add_argument("--kind")
    q.add_argument("--thread", action="append", help="只等这些 thread 的回信（可重复，防跨任务串信）")
    q.add_argument("--timeout", type=int, default=60, help="默认 60s（须显著低于 harness 工具上限 600s，同点触发的 124 与真超时不可区分）"); q.add_argument("--json", action="store_true"); q.add_argument("--project", default=argparse.SUPPRESS); q.set_defaults(fn=cmd_wait)
    q = s.add_parser("register"); q.add_argument("name"); q.add_argument("--kind"); q.add_argument("--block", type=int)
    q.add_argument("--project", default=argparse.SUPPRESS, help="scope 化注册：裸名注册为 project/name（也可用 AGENTMSG_PROJECT）")
    q.add_argument("--hc-target", help="herdr-core (hc) 的终端地址：t7 / name / machine/t7；切换绑定时清除 Tern block")
    q.add_argument("--board-profile", dest="board_profile", help="board 的 profile 名（--as / BOARD_PROFILE），agentmsg 地址 ↔ board 身份的映射")
    q.add_argument("--rebind", action="store_true", help="显式确认重绑：变更已有 target 时必须带，防撞名静默改投")
    q.set_defaults(fn=cmd_register)
    q = s.add_parser("send"); q.add_argument("sender"); q.add_argument("to"); q.add_argument("body", nargs="?")
    q.add_argument("--project", default=argparse.SUPPRESS, help="裸名解析 scope（缺省取 AGENTMSG_PROJECT 或 git 根目录名）")
    q.add_argument("--kind", default="note"); q.add_argument("--thread"); q.add_argument("--subject"); q.add_argument("--file"); q.set_defaults(fn=cmd_send)
    q = s.add_parser("inbox"); q.add_argument("agent"); q.add_argument("--all", action="store_true"); q.add_argument("--json", action="store_true")
    q.add_argument("--project", default=argparse.SUPPRESS, help="解析 scope + 只看该 project 的来信"); q.set_defaults(fn=cmd_inbox)
    q = s.add_parser("read"); q.add_argument("id", type=int); q.add_argument("--json", action="store_true")
    q.add_argument("--as", dest="as_", help="身份声明：我是哪个地址（缺省取 AGENTMSG_AS；human 可读全部）"); q.set_defaults(fn=cmd_read)
    q = s.add_parser("reply"); q.add_argument("id", type=int); q.add_argument("body")
    q.add_argument("--as", dest="as_", help="身份声明：必须是该消息的收件人"); q.set_defaults(fn=cmd_reply)
    q = s.add_parser("done"); q.add_argument("id", type=int)
    q.add_argument("--by", required=True, help="标记人：必须是该消息的收件人（human 例外）")
    q.set_defaults(fn=cmd_done)
    q = s.add_parser("status"); q.add_argument("agent"); q.add_argument("state"); q.add_argument("detail", nargs="?")
    q.add_argument("--project", default=argparse.SUPPRESS); q.set_defaults(fn=cmd_status)
    q = s.add_parser("log"); q.add_argument("agent", nargs="?"); q.add_argument("--days", type=int, default=30); q.add_argument("--json", action="store_true"); q.set_defaults(fn=cmd_log)
    s.add_parser("selfcheck").set_defaults(fn=cmd_selfcheck)
    s.add_parser("sweep").set_defaults(fn=cmd_sweep)
    q = s.add_parser("doctor"); q.add_argument("--json", action="store_true"); q.set_defaults(fn=cmd_doctor)
    q = s.add_parser("watch"); q.add_argument("name", nargs="?"); q.add_argument("--interval", type=float, default=5)
    q.add_argument("--all", action="store_true", help="单投递进程：一个进程服务所有 tern/hc agent（S1 推荐）")
    q.add_argument("--project", default=argparse.SUPPRESS)
    q.add_argument("--once", action="store_true", help="投完当前 pending 即退出（适合 cron）"); q.set_defaults(fn=cmd_watch)
    return p

if __name__ == "__main__":
    args = build().parse_args()
    try:
        args.fn(args)
    finally:
        close_open_conns()  # Windows：GC 前不关连接，.agent-mail/ 清理会撞 WinError 32
