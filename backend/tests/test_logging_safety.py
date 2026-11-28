"""阶段 0：日志与敏感信息、启动检查的测试。

要点：日志里可以出现"连的是哪个库"，但**不能**出现密钥、账单明细。
"""

from __future__ import annotations

import logging

import pytest

from app import config, db


def test_mask_hides_the_middle_of_a_key():
    masked = config._mask("sk-abcdef1234567890")
    assert masked.startswith("sk-")
    assert "abcdef" not in masked
    assert len(masked) < len("sk-abcdef1234567890")


def test_mask_of_short_key_is_all_stars():
    assert config._mask("short") == "*****"
    assert config._mask("") == ""


def test_startup_report_has_no_secret_values(monkeypatch):
    # 这个用例关心的是"test 环境"的启动报告长什么样，所以显式把环境切成 test
    monkeypatch.setattr(config, "ENV", "test", raising=False)
    monkeypatch.setattr(config, "TEXT_AI_API_KEY", "sk-very-secret-0001", raising=False)
    monkeypatch.setattr(config, "VISION_AI_API_KEY", "sk-very-secret-0002", raising=False)
    report = config.startup_report()
    text = repr(report)
    assert "sk-very-secret-0001" not in text
    assert "sk-very-secret-0002" not in text
    assert report["env"] == "test"
    assert "db_path" in report


def test_startup_logs_environment_and_paths_but_not_keys(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(config, "ENV", "test", raising=False)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "logtest.db", raising=False)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups", raising=False)
    monkeypatch.setattr(config, "TEXT_AI_API_KEY", "sk-should-never-be-logged", raising=False)

    from fastapi.testclient import TestClient

    from app.main import app

    caplog.set_level(logging.INFO)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "Environment: test" in text
    assert "Database:" in text
    assert "sk-should-never-be-logged" not in text


def test_import_preview_does_not_log_bill_contents(tmp_path, monkeypatch, caplog):
    """解析预览不能把商户名、金额写进日志。"""
    from openpyxl import Workbook

    from app.services import import_excel

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "金额", "收/支", "交易状态", "商户", "分类", "备注", "原始交易号"])
    sheet.append(["2026-10-01 12:00:00", "18.50", "支出", "交易成功", "王五的私密消费", "餐饮", "", "T-1"])
    buffer = tmp_path / "sample.xlsx"
    workbook.save(buffer)

    caplog.set_level(logging.DEBUG)
    preview = import_excel.build_preview(
        buffer.read_bytes(),
        sheet_name=sheet.title,
        header_row=1,
        mapping={
            "trade_date": 0,
            "amount": 1,
            "direction": 2,
            "status": 3,
            "merchant": 4,
            "category": 5,
            "note": 6,
            "external_id": 7,
        },
    )
    assert preview["counts"]["importable"] == 1

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "王五的私密消费" not in text
    assert "18.50" not in text


def test_startup_refuses_to_use_production_database_in_test_env(tmp_path, monkeypatch):
    """测试环境指向"正式库"时必须起不来（而不是悄悄连上去）。

    安全做法：这里的"正式库"是 tmp_path 下造出来的模拟正式库——
    `PRODUCTION_DB_PATH` 与 `DB_PATH` 同时指向它，绝不使用真实
    `data/huayoushu.db`。这样即使将来 `validate_paths()` 的保护逻辑失效，
    `db.init_db()` 也只会写这个临时文件（用例还会断言它没被创建）。
    """
    fake_production = tmp_path / "data" / "huayoushu.db"
    # 这个用例验证的是"test 环境下拒绝连正式库"，所以环境也要显式切成 test
    monkeypatch.setattr(config, "ENV", "test", raising=False)
    # 双重模拟：既让"正式库"这个概念指向临时路径，又让启动时连的库指向同一个临时路径
    monkeypatch.setattr(config, "PRODUCTION_DB_PATH", fake_production, raising=True)
    monkeypatch.setattr(config, "DB_PATH", fake_production, raising=False)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups", raising=False)

    # 安全前提：目标确实在 tmp 里，而且不是真实那份
    assert config._is_inside(fake_production, tmp_path)
    assert config.ENV == "test"
    assert fake_production.resolve() != (config.PROJECT_ROOT / "data" / "huayoushu.db").resolve()

    from fastapi.testclient import TestClient

    from app.main import app

    with pytest.raises(config.ConfigError):
        with TestClient(app):
            pass

    # 保护生效时，连数据库文件都不该被创建
    assert not fake_production.exists(), "被拒绝的启动不应该创建数据库文件"


def test_validate_paths_creates_upload_subdirectories(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "x.db", raising=False)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups", raising=False)

    config.validate_paths()

    for name in config.UPLOAD_SUBDIRS:
        assert (tmp_path / "uploads" / name).is_dir()


def test_validate_paths_reports_placeholder_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "x.db", raising=False)
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads", raising=False)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups", raising=False)
    monkeypatch.setattr(config, "TEXT_AI_API_KEY", "your-key-here", raising=False)

    warnings = config.validate_paths()
    assert any("占位符" in message for message in warnings)
