"""阶段 0：数据库备份 / 恢复 / 完整性检查的测试。

全部在 pytest 的临时目录里做，不碰 data/huayoushu.db。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from app import db
from app.services import dbadmin


def make_db(path: Path, rows: tuple[tuple[str, int], ...] = (("早饭", 800),)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS demo (name TEXT, cents INTEGER)")
        conn.executemany("INSERT INTO demo (name, cents) VALUES (?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def names_in(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [row[0] for row in conn.execute("SELECT name FROM demo ORDER BY rowid")]
    finally:
        conn.close()


# ---------------------------------------------------------------- 备份
def test_backup_creates_timestamped_file_with_env_prefix(tmp_path):
    source = make_db(tmp_path / "huayoushu_test.db")
    result = dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path / "backups")

    assert result["ok"] is True
    name = Path(result["path"]).name
    assert name.startswith("huayoushu_test_")
    assert name.endswith(".db")
    assert result["size_bytes"] > 0
    assert result["integrity"] == "ok"


def test_backup_never_overwrites_existing_file(tmp_path):
    source = make_db(tmp_path / "huayoushu_test.db")
    stamp = datetime(2026, 10, 27, 15, 30, 0)
    first = dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path, now=stamp)
    second = dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path, now=stamp)

    assert first["path"] != second["path"]
    assert Path(first["path"]).exists() and Path(second["path"]).exists()


def test_backup_fails_loudly_when_database_missing(tmp_path):
    with pytest.raises(dbadmin.BackupError) as info:
        dbadmin.backup_database(env="test", db_path=tmp_path / "nope.db", backup_dir=tmp_path)
    assert "不存在" in str(info.value)


def test_backup_fails_when_database_file_is_empty(tmp_path):
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    with pytest.raises(dbadmin.BackupError) as info:
        dbadmin.backup_database(env="test", db_path=empty, backup_dir=tmp_path)
    assert "空" in str(info.value)


def test_list_backups_is_newest_first(tmp_path):
    source = make_db(tmp_path / "huayoushu_test.db")
    dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path, now=datetime(2026, 10, 27, 10, 0, 0))
    dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path, now=datetime(2026, 10, 27, 12, 0, 0))

    items = dbadmin.list_backups(env="test", backup_dir=tmp_path)
    assert len(items) == 2
    assert items[0]["mtime"] >= items[1]["mtime"]
    assert all(item["integrity_ok"] for item in items)


def test_list_backups_ignores_other_environments(tmp_path):
    source = make_db(tmp_path / "huayoushu_test.db")
    dbadmin.backup_database(env="test", db_path=source, backup_dir=tmp_path)
    dbadmin.backup_database(env="trial", db_path=source, backup_dir=tmp_path)

    assert len(dbadmin.list_backups(env="test", backup_dir=tmp_path)) == 1
    assert len(dbadmin.list_backups(env="trial", backup_dir=tmp_path)) == 1


# ---------------------------------------------------------------- 恢复
def test_restore_brings_the_data_back_and_keeps_a_pre_restore_copy(tmp_path):
    target = make_db(tmp_path / "live.db", rows=(("原样", 1000),))
    backup = dbadmin.backup_database(env="test", db_path=target, backup_dir=tmp_path / "backups")

    # 恢复前把库改脏：多一行、少了原来那行
    conn = sqlite3.connect(str(target))
    conn.execute("DELETE FROM demo")
    conn.execute("INSERT INTO demo (name, cents) VALUES ('后来加的', 2000)")
    conn.commit()
    conn.close()

    result = dbadmin.restore_database(
        env="test", backup_file=backup["path"], db_path=target, backup_dir=tmp_path / "backups"
    )

    assert result["ok"] is True
    assert result["integrity"] == "ok"
    assert names_in(target) == ["原样"]
    assert result["pre_backup"] is not None
    assert Path(result["pre_backup"]).exists()
    assert "before-restore" in Path(result["pre_backup"]).name


def test_restore_refuses_development_without_explicit_confirmation(tmp_path, monkeypatch):
    """只有"个人正式库"才需要 --confirm-production；tmp 里的演练目标不需要。

    这里用 monkeypatch 把正式库指到 tmp 下的假文件，避免碰真实的 data/huayoushu.db。
    """
    from app import config

    fake_production = make_db(tmp_path / "data" / "huayoushu.db")
    monkeypatch.setattr(config, "PRODUCTION_DB_PATH", fake_production)
    backup = dbadmin.backup_database(env="development", db_path=fake_production, backup_dir=tmp_path)

    with pytest.raises(dbadmin.BackupError) as info:
        dbadmin.restore_database(
            env="development", backup_file=backup["path"], db_path=fake_production, backup_dir=tmp_path
        )
    assert "--confirm-production" in str(info.value)

    # 演练目标（tmp 下）不需要确认，直接可恢复
    rehearsal = make_db(tmp_path / "restore_demo" / "restored.db")
    ok = dbadmin.restore_database(env="development", backup_file=backup["path"], db_path=rehearsal, backup_dir=tmp_path)
    assert ok["ok"] is True


def test_restore_development_with_confirmation_works(tmp_path):
    target = make_db(tmp_path / "live.db", rows=(("原始", 500),))
    backup = dbadmin.backup_database(env="development", db_path=target, backup_dir=tmp_path)
    conn = sqlite3.connect(str(target))
    conn.execute("DELETE FROM demo")
    conn.commit()
    conn.close()

    result = dbadmin.restore_database(
        env="development",
        backup_file=backup["path"],
        db_path=target,
        backup_dir=tmp_path,
        confirm_production=True,
    )
    assert result["ok"] is True
    assert names_in(target) == ["原始"]


def test_restore_rejects_missing_and_broken_backups(tmp_path):
    target = make_db(tmp_path / "live.db", rows=(("还在", 100),))

    with pytest.raises(dbadmin.BackupError):
        dbadmin.restore_database(env="test", backup_file=tmp_path / "missing.db", db_path=target, backup_dir=tmp_path)

    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a database")
    with pytest.raises(dbadmin.BackupError) as info:
        dbadmin.restore_database(env="test", backup_file=broken, db_path=target, backup_dir=tmp_path)
    assert "完整性" in str(info.value)
    # 原库必须完好无损
    assert names_in(target) == ["还在"]
    assert dbadmin.integrity_check(target)[0] is True


def test_restore_rolls_back_when_migration_fails(tmp_path, monkeypatch):
    target = make_db(tmp_path / "live.db", rows=(("恢复前", 300),))
    backup = dbadmin.backup_database(env="test", db_path=target, backup_dir=tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("模拟迁移失败")

    monkeypatch.setattr(db, "init_db", boom)

    with pytest.raises(dbadmin.BackupError) as info:
        dbadmin.restore_database(env="test", backup_file=backup["path"], db_path=target, backup_dir=tmp_path)
    assert "回滚" in str(info.value)
    assert names_in(target) == ["恢复前"]


def test_restore_creates_database_when_target_absent(tmp_path):
    source_db = make_db(tmp_path / "source.db", rows=(("只有备份里有", 700),))
    backup = dbadmin.backup_database(env="test", db_path=source_db, backup_dir=tmp_path / "backups")

    fresh = tmp_path / "new" / "target.db"
    result = dbadmin.restore_database(
        env="test", backup_file=backup["path"], db_path=fresh, backup_dir=tmp_path / "backups"
    )
    assert result["ok"] is True
    assert names_in(fresh) == ["只有备份里有"]
    assert result["pre_backup"] is None


def test_backup_then_restore_migrates_old_schema(tmp_path):
    """旧结构的库恢复之后也要能升到当前结构（迁移在恢复流程里跑一遍）。"""
    old = tmp_path / "old.db"
    conn = sqlite3.connect(str(old))
    conn.execute(
        "CREATE TABLE plans (id INTEGER PRIMARY KEY, mode TEXT, start_date TEXT, end_date TEXT,"
        " baseline_date TEXT, include_baseline_day INTEGER, opening_cents INTEGER,"
        " savings_goal_cents INTEGER, buffer_cents INTEGER, focus_categories TEXT,"
        " is_demo INTEGER, created_at TEXT, updated_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE transactions (id INTEGER PRIMARY KEY, trade_date TEXT, amount_cents INTEGER,"
        " direction TEXT, status TEXT, merchant TEXT, category TEXT, source TEXT, external_id TEXT,"
        " note TEXT, is_demo INTEGER, client_request_id TEXT, created_at TEXT, updated_at TEXT)"
    )
    conn.commit()
    conn.close()

    backup = dbadmin.backup_database(env="test", db_path=old, backup_dir=tmp_path / "backups")
    restored = tmp_path / "restored.db"
    result = dbadmin.restore_database(
        env="test", backup_file=backup["path"], db_path=restored, backup_dir=tmp_path / "backups"
    )

    assert result["ok"] is True
    columns = {row[1] for row in sqlite3.connect(str(restored)).execute("PRAGMA table_info(transactions)")}
    assert {"external_platform", "import_batch_id", "import_row_no", "trade_time", "nature"} <= columns
