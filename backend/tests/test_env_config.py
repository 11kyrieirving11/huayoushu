"""阶段 0：环境与配置的测试。

配置是在导入时读环境变量的，所以这些用例都开子进程跑——
否则同一个进程里改 os.environ 不会重新计算路径。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

PROBE = """
import json, sys
sys.path.insert(0, {backend!r})
try:
    from app import config
    {setup}
    config.validate_paths(check_writable=False)
    print(json.dumps({{
        "ok": True,
        "env": config.ENV,
        "db": str(config.DB_PATH),
        "db_source": config.DB_PATH_SOURCE,
        "uploads": str(config.UPLOAD_DIR),
        "backups": str(config.BACKUP_DIR),
        "describe": config.describe(),
        "report": config.startup_report(),
    }}, ensure_ascii=False))
except Exception as exc:  # noqa: BLE001
    print(json.dumps({{"ok": False, "type": type(exc).__name__, "error": str(exc)}}, ensure_ascii=False))
"""


def probe(**env_overrides) -> dict:
    setup = env_overrides.pop("setup", "pass")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "HUAYOUSHU_", "TEXT_AI_", "VISION_AI_"))}
    env["PYTHONIOENCODING"] = "utf-8"
    env.update({k: str(v) for k, v in env_overrides.items()})
    result = subprocess.run(
        [sys.executable, "-c", PROBE.format(backend=str(BACKEND_DIR), setup=setup)],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- 三种环境
def test_default_environment_is_development():
    info = probe()
    assert info["ok"] is True
    assert info["env"] == "development"
    assert Path(info["db"]).name == "huayoushu.db"
    assert Path(info["db"]).parent.name == "data"


def test_test_environment_uses_temp_paths():
    info = probe(HUAYOUSHU_ENV="test")
    assert info["ok"] is True
    assert info["env"] == "test"
    assert "tmp" in Path(info["db"]).parts


def test_trial_environment_uses_trial_dir():
    info = probe(HUAYOUSHU_ENV="trial")
    assert info["ok"] is True
    assert info["env"] == "trial"
    assert Path(info["db"]).parent.parts[-2:] == ("data", "trial")
    assert Path(info["db"]).name == "huayoushu_trial.db"
    assert "uploads" in info["uploads"]


def test_describe_prints_environment_and_paths():
    info = probe(HUAYOUSHU_ENV="trial")
    describe = info["describe"]
    assert "Environment: trial" in describe
    assert "Database:" in describe
    assert "Upload dir:" in describe
    assert "Backup dir:" in describe
    assert info["report"]["env"] == "trial"


# ---------------------------------------------------------------- 错误配置必须拒绝启动
def test_invalid_environment_name_is_rejected():
    info = probe(HUAYOUSHU_ENV="production")
    assert info["ok"] is False
    assert "HUAYOUSHU_ENV" in info["error"]


def test_trial_cannot_point_at_production_database(tmp_path):
    """试用环境指向"正式库"必须被拒绝。

    安全做法：子进程里的 `PRODUCTION_DB_PATH` 先用 setup 片段改到 tmp_path 下的
    模拟正式库，再把 `HUAYOUSHU_DB_PATH` 指向同一个临时路径。
    这样即使保护逻辑回归，子进程也只会碰 tmp，不会碰真实 data/huayoushu.db。
    """
    fake_production = tmp_path / "data" / "huayoushu.db"
    setup = (
        "import os, pathlib;"
        " config.PRODUCTION_DB_PATH = pathlib.Path(os.environ['PROBE_FAKE_PRODUCTION'])"
    )
    info = probe(
        HUAYOUSHU_ENV="trial",
        HUAYOUSHU_DB_PATH=str(fake_production),
        PROBE_FAKE_PRODUCTION=str(fake_production),
        setup=setup,
    )
    assert info["ok"] is False
    assert info["type"] == "ConfigError"
    # 现在是按"规范化后的实际路径"判定，报错措辞跟着统一了
    assert "被拒绝" in info["error"]
    assert "个人正式库" in info["error"]
    assert "--confirm-production" in info["error"]
    # 被拒绝时不应该创建数据库文件
    assert not fake_production.exists()


def test_test_environment_cannot_use_data_directory():
    info = probe(HUAYOUSHU_ENV="test", HUAYOUSHU_DB_PATH="data/some.db")
    assert info["ok"] is False
    assert "测试环境的数据库不能放在 data 下" in info["error"]


def test_database_path_must_look_like_a_database_file():
    info = probe(HUAYOUSHU_DB_PATH="data/notes.txt")
    assert info["ok"] is False
    assert ".db" in info["error"]


def test_upload_dir_inside_frontend_is_rejected():
    info = probe(HUAYOUSHU_UPLOAD_DIR="frontend/public/uploads")
    assert info["ok"] is False
    assert "前端目录" in info["error"]


def test_legacy_app_db_path_still_works():
    info = probe(APP_DB_PATH="tmp/legacy/legacy.db")
    assert info["ok"] is True
    assert Path(info["db"]).name == "legacy.db"
    assert "APP_DB_PATH" in info["db_source"]


# ---------------------------------------------------------------- 仓库卫生
def test_env_example_has_no_real_secrets():
    text = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        value = value.strip()
        if name.strip().endswith("_API_KEY"):
            assert value == "", f"{name} 在 .env.example 里不能有值"
        if any(word in value.lower() for word in ("sk-", "bearer ", "password", "token=")):
            pytest.fail(f".env.example 里的 {name} 看起来像真密钥：{value}")


def test_env_example_documents_environment_variables():
    text = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    for name in ("HUAYOUSHU_ENV", "HUAYOUSHU_DB_PATH", "HUAYOUSHU_UPLOAD_DIR", "HUAYOUSHU_BACKUP_DIR"):
        assert name in text, f".env.example 缺少 {name} 的说明"


def test_gitignore_covers_data_and_secrets():
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".env", "*.db", "*.sqlite", "data/", "backups/", "uploads/", "tmp/"):
        assert pattern in gitignore, f".gitignore 缺少 {pattern}"


def test_env_file_is_ignored_and_not_committed():
    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    ignored_lines = [line.strip() for line in gitignore.splitlines() if line.strip() and not line.startswith("#")]
    assert ".env" in ignored_lines
    assert "backend/.env" in ignored_lines
