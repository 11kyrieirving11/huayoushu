"""SQLite 访问层。

刻意不使用 ORM：查询语句写在明处，6 人团队任何一个人都能看懂、改得动。
每个请求开一个连接，用完即关；写操作走显式事务。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

from . import config

_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def now_iso() -> str:
    """微秒精度时间戳。

    秒级精度无法区分"同一秒内先记账、后填余额"，这里提到微秒；
    真正可靠的新旧判断仍然靠交易序号（plans.snapshot_tx_id），时间只作兜底和排查用。
    """
    return datetime.now().isoformat(timespec="microseconds")


def today_str() -> str:
    return date.today().isoformat()


@contextmanager
def connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path or config.DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_AI_LOG_COLUMNS = [
    ("ai_call_log", "persona_id", "INTEGER"),
    ("ai_call_log", "persona_version", "INTEGER NOT NULL DEFAULT 0"),
    ("ai_call_log", "status", "TEXT NOT NULL DEFAULT 'ok'"),
    ("ai_call_log", "latency_ms", "INTEGER NOT NULL DEFAULT 0"),
    ("ai_call_log", "request_key", "TEXT NOT NULL DEFAULT ''"),
    ("ai_call_log", "tokens_in", "INTEGER NOT NULL DEFAULT 0"),
    ("ai_call_log", "tokens_out", "INTEGER NOT NULL DEFAULT 0"),
    ("ai_call_log", "cache_hit", "INTEGER NOT NULL DEFAULT 0"),
]


@contextmanager
def immediate_connect(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """`BEGIN IMMEDIATE` 的短事务连接：用来做「先查再写」的原子占位。

    典型用途：图片识别的额度预占。普通的 `connect()` 是延迟事务，
    两个并发请求可能同时读到「还剩 1 次」然后都写入；这里从一开始就拿写锁，
    退出的那一刻就提交，**不要把网络请求放在这个 with 里面**（否则会长时间占锁）。
    """
    conn = sqlite3.connect(str(db_path or config.DB_PATH), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection) -> list[str]:
    """轻量迁移：给已经存在的旧数据库补列。只做"加列"，不改不删数据。

    学生手里的 data\\huayoushu.db 可能是旧版本，直接改 schema.sql 不会生效，
    所以这里按"缺什么补什么"的方式处理，并且每次启动都跑一遍（幂等）。
    """
    applied: list[str] = []
    plan_columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)").fetchall()}
    if "snapshot_at" not in plan_columns:
        conn.execute("ALTER TABLE plans ADD COLUMN snapshot_at TEXT")
        applied.append("plans.snapshot_at")
    if "snapshot_tx_id" not in plan_columns:
        # 保存余额那一刻账本里最大的交易 id：id 大于它的才算"余额之后的新支出"
        conn.execute("ALTER TABLE plans ADD COLUMN snapshot_tx_id INTEGER")
        applied.append("plans.snapshot_tx_id")

    tx_columns = {row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()}
    if "snapshot_excluded" not in tx_columns:
        # NULL=按规则自动判断；1=已含在余额里不扣；0=余额之后的新支出要扣
        conn.execute("ALTER TABLE transactions ADD COLUMN snapshot_excluded INTEGER")
        applied.append("transactions.snapshot_excluded")
    if "import_batch_id" not in tx_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN import_batch_id INTEGER")
        applied.append("transactions.import_batch_id")
    if "import_row_no" not in tx_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN import_row_no INTEGER")
        applied.append("transactions.import_row_no")
    if "external_platform" not in tx_columns:
        # 支付宝 / 微信 / 其他：判断"同一个交易编号是不是同一笔"时只看同一个平台
        conn.execute("ALTER TABLE transactions ADD COLUMN external_platform TEXT")
        applied.append("transactions.external_platform")
    if "trade_time" not in tx_columns:
        # 交易发生时间（HH:MM:SS，可空）；和 created_at（录入时间）分开存
        conn.execute("ALTER TABLE transactions ADD COLUMN trade_time TEXT")
        applied.append("transactions.trade_time")
    # 阶段 2C：交易性质、商品、分类来源与理由。
    # 都带默认值，旧数据自动落到 other / 空 / default，不需要回填也能跑。
    if "product" not in tx_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN product TEXT NOT NULL DEFAULT ''")
        applied.append("transactions.product")
    if "nature" not in tx_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN nature TEXT NOT NULL DEFAULT 'other'")
        applied.append("transactions.nature")
    if "category_source" not in tx_columns:
        conn.execute(
            "ALTER TABLE transactions ADD COLUMN category_source TEXT NOT NULL DEFAULT 'default'"
        )
        applied.append("transactions.category_source")
    if "category_reason" not in tx_columns:
        conn.execute(
            "ALTER TABLE transactions ADD COLUMN category_reason TEXT NOT NULL DEFAULT ''"
        )
        applied.append("transactions.category_reason")

    # 阶段 3A：每条用户私有数据都挂 user_id。
    # 只加列、不猜归属：旧数据保持 NULL（= 本机开发者单用户数据），
    # 试用环境启动时会检查到"还有没归属的旧记录"并停下来让人确认。
    for table in ("plans", "transactions", "purchases", "import_batches", "ai_call_log"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if columns and "user_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER")
            applied.append(f"{table}.user_id")

    # 阶段 3B：AI 调用记录补列（先补列，再建索引；只加列，不改旧数据）
    ai_columns = {row[1] for row in conn.execute("PRAGMA table_info(ai_call_log)").fetchall()}
    if ai_columns:
        for table, name, ddl in _AI_LOG_COLUMNS:
            if name not in ai_columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                applied.append(f"{table}.{name}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_call_running "
            "ON ai_call_log(status, user_id, called_at)"
        )

    # 阶段 4：截图导入与 Excel 导入共用 import_batches，用 source 区分来源。
    # 旧批次都是 Excel，所以默认值给 'excel'，不需要回填。
    batch_columns = {row[1] for row in conn.execute("PRAGMA table_info(import_batches)").fetchall()}
    if batch_columns and "source" not in batch_columns:
        conn.execute("ALTER TABLE import_batches ADD COLUMN source TEXT NOT NULL DEFAULT 'excel'")
        applied.append("import_batches.source")

    # 阶段 4 修复：图片识别要单独同意（原始截图会发给视觉模型），
    # 与文字建议的同意分开存。旧数据默认「未同意」，等于谁都没被误开通。
    pref_columns = {row[1] for row in conn.execute("PRAGMA table_info(user_ai_prefs)").fetchall()}
    if pref_columns:
        for name, ddl in (
            ("screenshot_consent", "INTEGER NOT NULL DEFAULT 0"),
            ("screenshot_consent_at", "TEXT"),
            ("screenshot_consent_version", "TEXT NOT NULL DEFAULT ''"),
        ):
            if name not in pref_columns:
                conn.execute(f"ALTER TABLE user_ai_prefs ADD COLUMN {name} {ddl}")
                applied.append(f"user_ai_prefs.{name}")

    return applied


USER_DATA_TABLES = ("plans", "transactions", "purchases", "import_batches", "ai_call_log")


def unscoped_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """统计"还没有 user_id 归属"的旧记录。

    试用环境启动时必须为空：否则说明试用库里混着不属于任何人的账单，
    我们不猜这些数据该归谁，而是停下来让人先做迁移决定。
    """
    result: dict[str, int] = {}
    for table in USER_DATA_TABLES:
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if not columns or "user_id" not in columns:
            continue
        row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id IS NULL").fetchone()
        if row and row[0]:
            result[table] = int(row[0])
    return result


def _migrate_legacy_flags(conn: sqlite3.Connection) -> int:
    """把旧的 transactions.snapshot_excluded 搬到按计划生效的 transaction_flags。

    旧字段不分计划，换计划或重填余额时会被误用；新表带上 plan_id 与快照水位，
    只有和当前计划、当前快照都对得上时才生效。搬完不删旧列（只加不删，
    学生手里的数据库万一要回退老版本还能用）。
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "transaction_flags" not in tables:
        # 旧库刚补完列、还没跑 schema.sql 时会出现这种情况：这一轮先不搬
        return 0
    plan = conn.execute(
        "SELECT id, snapshot_tx_id FROM plans ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if plan is None:
        return 0
    plan_id, snapshot_tx_id = plan[0], plan[1]
    rows = conn.execute(
        "SELECT id, snapshot_excluded FROM transactions "
        "WHERE snapshot_excluded IS NOT NULL "
        "AND id NOT IN (SELECT tx_id FROM transaction_flags WHERE plan_id = ?)",
        (plan_id,),
    ).fetchall()
    if not rows:
        return 0
    now = now_iso()
    for row in rows:
        conn.execute(
            "INSERT OR IGNORE INTO transaction_flags "
            "(tx_id, plan_id, snapshot_tx_id, excluded, updated_at) VALUES (?, ?, ?, ?, ?)",
            (row[0], plan_id, snapshot_tx_id, int(row[1]), now),
        )
    return len(rows)


def init_db(db_path: str | Path | None = None) -> None:
    """建表 + 轻量迁移（幂等，可重复执行）。

    顺序很重要：**旧库要先补列，再跑 schema.sql**。
    因为 schema.sql 里有 `CREATE INDEX ... ON transactions(external_platform, ...)`，
    在旧库上 transactions 还没有这一列，直接 executescript 会报
    「no such column: external_platform」，整个应用起不来。
    """
    schema = _SCHEMA_PATH.read_text(encoding="utf-8")
    with connect(db_path) as conn:
        existing = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'transactions'"
        ).fetchone()
        if existing is not None:
            # 旧库：先把缺的列补上，后面创建索引/新表才不会撞到"列不存在"
            _migrate(conn)
        conn.executescript(schema)
        _migrate(conn)
        # 搬旧值必须放在 executescript 之后：那时 transaction_flags 才存在
        _migrate_legacy_flags(conn)


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def fetch_all(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return rows_to_dicts(conn.execute(sql, params).fetchall())


def fetch_one(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None
