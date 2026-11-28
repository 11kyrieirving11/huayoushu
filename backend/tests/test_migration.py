"""旧数据库升级的回归测试。

背景：阶段 2B 给 transactions 加了 4 列、又新建了 transaction_flags / import_batches 两张表。
schema.sql 里有 `CREATE INDEX ... ON transactions(external_platform, ...)`，
如果先跑 schema.sql 再补列，旧库会直接报 `no such column: external_platform`，整个应用起不来。
这里的用例就是拿一份"阶段 1 的旧库"去跑 init_db()，确认升级能过、数据没丢、重复执行也安全。
"""

from __future__ import annotations

import sqlite3

from app import db

# 阶段 1 的旧表结构（没有 trade_time / external_platform / import_batch_id / import_row_no，
# 也没有 snapshot_at / snapshot_tx_id / transaction_flags / import_batches）
OLD_SCHEMA = """
CREATE TABLE plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    baseline_date TEXT NOT NULL,
    include_baseline_day INTEGER NOT NULL DEFAULT 0,
    opening_cents INTEGER NOT NULL,
    savings_goal_cents INTEGER NOT NULL DEFAULT 0,
    buffer_cents INTEGER NOT NULL DEFAULT 0,
    focus_categories TEXT NOT NULL DEFAULT '[]',
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    direction TEXT NOT NULL,
    status TEXT NOT NULL,
    merchant TEXT NOT NULL,
    category TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,
    note TEXT NOT NULL DEFAULT '',
    is_demo INTEGER NOT NULL DEFAULT 0,
    client_request_id TEXT,
    snapshot_excluded INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _make_old_db(path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(OLD_SCHEMA)
        conn.execute(
            "INSERT INTO plans (mode, start_date, end_date, baseline_date, include_baseline_day,"
            " opening_cents, savings_goal_cents, buffer_cents, focus_categories, is_demo,"
            " created_at, updated_at) VALUES ('remaining','2025-09-01','2025-09-30','2025-09-20',0,"
            " 80000, 0, 0, '[]', 0, '2025-09-20T10:00:00', '2025-09-20T10:00:00')"
        )
        conn.execute(
            "INSERT INTO transactions (trade_date, amount_cents, direction, status, merchant,"
            " category, source, note, is_demo, created_at, updated_at)"
            " VALUES ('2025-09-20', 5000, 'expense', 'success', '食堂', '餐饮', 'manual', '', 0,"
            " '2025-09-20T09:00:00', '2025-09-20T09:00:00')"
        )
        conn.commit()
    finally:
        conn.close()


def test_old_database_upgrades_without_losing_data(tmp_path):
    path = tmp_path / "old.db"
    _make_old_db(path)

    db.init_db(path)

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        tx_columns = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
        plan_columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}

        assert {"trade_time", "external_platform", "import_batch_id", "import_row_no"} <= tx_columns
        assert {"snapshot_at", "snapshot_tx_id"} <= plan_columns
        assert {"transaction_flags", "import_batches"} <= tables
        assert "idx_tx_external" in indexes

        # 原有数据必须还在
        assert conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
        assert conn.execute("SELECT amount_cents FROM transactions").fetchone()[0] == 5000
    finally:
        conn.close()


def test_upgrade_creates_category_memory_table(tmp_path):
    """阶段 3B.1 的分类记忆表要能在旧库上升级出来，并且唯一约束真的存在。"""
    path = tmp_path / "old.db"
    _make_old_db(path)

    db.init_db(path)
    db.init_db(path)  # 再跑一次，确认幂等

    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        assert names.count("category_memory") == 1
        columns = {row[1] for row in conn.execute("PRAGMA table_info(category_memory)")}
        assert {"user_id", "scope", "merchant_key", "product_key", "category", "source",
                "created_at", "updated_at"} <= columns
        # 同一用户 + 同一条规则键只能有一条，重复插入要报 IntegrityError
        now = "2025-09-01T00:00:00"
        conn.execute(
            "INSERT INTO category_memory (user_id, scope, merchant_key, product_key, merchant_raw,"
            " product_raw, category, source, created_at, updated_at)"
            " VALUES (1, 'merchant', 'k', '', 'k', '', '餐饮', 'manual', ?, ?)",
            (now, now),
        )
        try:
            conn.execute(
                "INSERT INTO category_memory (user_id, scope, merchant_key, product_key, merchant_raw,"
                " product_raw, category, source, created_at, updated_at)"
                " VALUES (1, 'merchant', 'k', '', 'k', '', '交通', 'manual', ?, ?)",
                (now, now),
            )
        except sqlite3.IntegrityError:
            pass
        else:  # pragma: no cover - 只有约束失效才会走到
            raise AssertionError("同一个规则键应该只能有一条记忆")
        conn.rollback()
        # 旧数据没丢
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
    finally:
        conn.close()


def test_upgrade_is_idempotent(tmp_path):
    path = tmp_path / "old.db"
    _make_old_db(path)

    db.init_db(path)
    db.init_db(path)
    db.init_db(path)

    conn = sqlite3.connect(str(path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
        # 三张新表都还在，且没有因为重复执行而重复建表
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        assert names.count("transaction_flags") == 1
        assert names.count("import_batches") == 1
    finally:
        conn.close()


def test_fresh_database_has_every_column(tmp_path):
    path = tmp_path / "fresh.db"

    db.init_db(path)

    conn = sqlite3.connect(str(path))
    try:
        tx_columns = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
        plan_columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
        assert {"trade_time", "external_platform", "import_batch_id", "import_row_no"} <= tx_columns
        assert {"snapshot_at", "snapshot_tx_id"} <= plan_columns
    finally:
        conn.close()


def test_legacy_snapshot_excluded_is_copied_to_flags(tmp_path):
    """旧库里的 transactions.snapshot_excluded 要搬到 transaction_flags，行为保持不变。"""
    path = tmp_path / "old.db"
    _make_old_db(path)
    db.init_db(path)

    conn = sqlite3.connect(str(path))
    try:
        conn.execute("UPDATE transactions SET snapshot_excluded = 1 WHERE id = 1")
        conn.commit()
    finally:
        conn.close()

    # 再跑一次 init_db：迁移会把旧值搬过去
    db.init_db(path)

    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute(
            "SELECT tx_id, plan_id, excluded FROM transaction_flags"
        ).fetchall()
        assert rows == [(1, 1, 1)]
    finally:
        conn.close()
