"""路径保护回归测试（阶段 0 修整版）。

这里盯的是"真正要操作的那个路径"有没有被校验：
配置文件里的默认路径、命令行 `--db` 传进来的路径，必须走**同一套**规则。

安全前提（很重要）：

1. 本文件**不把真实 data/huayoushu.db 当作任何操作目标**。
   需要"正式库"场景时，`sim` 夹具会把 `config.PRODUCTION_DB_PATH`
   改到 `tmp_path/data/huayoushu.db`，并在夹具里断言它确实在 tmp 里、
   且不等于真实路径。
2. `real_database_untouched` 自动夹具在每个用例前后比对真实正式库的
   （存在性、大小、SHA256），一旦被改动就让用例失败。
3. `test_protection_disabled_still_writes_only_into_tmp` 故意把
   `config.check_db_path` 换成"永远放行"，用来证明：**即使保护逻辑失效，
   被写到的也只是 tmp 里的模拟库**——安全性不依赖"保护代码恰好生效"。
"""

from __future__ import annotations

import hashlib
import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config, db

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
# 只用于"前后比对"的只读指纹，绝不作为任何写操作的目标。
REAL_PRODUCTION_DB = (PROJECT_ROOT / "data" / "huayoushu.db").resolve()


# --- 小工具 ---------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(path: Path) -> tuple[bool, int, str]:
    """(是否存在, 大小, SHA256)。用于证明"没有被改动"。"""
    if not path.exists():
        return (False, 0, "")
    return (True, path.stat().st_size, sha256_of(path))


def _load_script(name: str):
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.import_module(name)


# --- 夹具 -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def real_database_untouched():
    """任何用例都不许改动真实正式库：前后比对，变了就失败。"""
    before = fingerprint(REAL_PRODUCTION_DB)
    yield
    after = fingerprint(REAL_PRODUCTION_DB)
    assert after == before, (
        "有测试改动了真实正式库 data/huayoushu.db（存在性 / 大小 / SHA256 变了）。"
        "测试只能用 tmp_path 里的模拟库。"
    )


@pytest.fixture(autouse=True)
def _restore_env_name():
    """脚本里的 _bootstrap() 会直接写 os.environ，这里负责还原，避免污染其他用例。"""
    before = os.environ.get("HUAYOUSHU_ENV")
    yield
    if before is None:
        os.environ.pop("HUAYOUSHU_ENV", None)
    else:
        os.environ["HUAYOUSHU_ENV"] = before


@pytest.fixture()
def sim(tmp_path, monkeypatch):
    """把三种环境的所有"根目录"都搬到 tmp_path 里，并断言模拟正式库不在真实位置。"""
    data = tmp_path / "data"
    trial_root = data / "trial"
    tmp_root = tmp_path / "tmp"
    test_data = tmp_root / "test_data"
    production = data / "huayoushu.db"

    monkeypatch.setattr(config, "PRODUCTION_DB_PATH", production, raising=True)
    monkeypatch.setattr(config, "TRIAL_DB_ROOT", trial_root, raising=True)
    monkeypatch.setattr(config, "TEST_DB_ROOT", tmp_root, raising=True)
    monkeypatch.setattr(config, "TEST_DB_PATH", test_data / "huayoushu_test.db", raising=True)
    monkeypatch.setattr(config, "REHEARSAL_ROOT", tmp_root, raising=True)

    # 让 validate_paths()（测试环境）也落在 tmp 里，不去碰项目的 tmp/
    monkeypatch.setattr(config, "DB_PATH", test_data / "huayoushu_test.db", raising=False)
    monkeypatch.setattr(config, "UPLOAD_DIR", test_data / "uploads", raising=False)
    monkeypatch.setattr(config, "BACKUP_DIR", test_data / "backups", raising=False)

    # 安全前提：模拟正式库必须真的在 tmp 里，而且不是真实那份
    assert config._is_inside(production, tmp_path)
    assert production.resolve() != REAL_PRODUCTION_DB

    return SimpleNamespace(
        root=tmp_path,
        data=data,
        production=production,
        trial_root=trial_root,
        trial_db=trial_root / "huayoushu_trial.db",
        tmp_root=tmp_root,
        test_data=test_data,
        test_db=test_data / "huayoushu_test.db",
        rehearsal_dir=tmp_root / "restore_demo",
        rehearsal_db=tmp_root / "restore_demo" / "restored.db",
        backups=tmp_path / "backups",
    )


def _make_db(path: Path) -> Path:
    """在指定路径建一个真数据库（模拟正式库 / 演练库都用它）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    db.init_db(path)
    return path


# --- 分类与规则 -----------------------------------------------------------


def test_simulated_production_is_classified_as_production(sim):
    assert not sim.production.exists()
    path, kind = config.classify_db_path(sim.production)
    assert kind == "production"
    assert path == sim.production.resolve()


def test_trial_cannot_use_production_database(sim):
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(sim.production, env="trial")
    message = str(caught.value)
    assert "个人正式库" in message
    assert "confirm-production" in message


def test_trial_default_path_is_allowed(sim):
    checked = config.check_db_path(sim.trial_db, env="trial")
    assert checked["kind"] == "trial"
    assert Path(checked["path"]) == sim.trial_db.resolve()


def test_development_accepts_production_database(sim):
    checked = config.check_db_path(sim.production, env="development", allow_production=True)
    assert checked["kind"] == "production"


def test_development_cannot_use_trial_database(sim):
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(sim.trial_db, env="development")
    assert "试用库" in str(caught.value)


def test_development_cannot_use_test_default_database(sim):
    """开发环境不能借用测试环境的默认库（否则两边数据互相覆盖）。"""
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(sim.test_db, env="development")
    assert "测试环境" in str(caught.value)


def test_development_cannot_use_custom_data_path(sim):
    """data/custom.db 这类没列入规则的位置一律拒绝。

    注意：这里用的是项目 data/ 下的路径（不是 tmp_path），因为 tmp 属"演练位置"，
    本来就在允许范围内；这条用例只做"被拒绝"的断言，不会写入任何文件。
    """
    custom = config.PROJECT_ROOT / "data" / "custom.db"
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(custom, env="development")
    assert "不在开发环境允许的位置" in str(caught.value)
    assert not custom.exists()


def test_test_environment_accepts_tmp_path(sim):
    checked = config.check_db_path(sim.tmp_root / "anything.db", env="test")
    assert checked["kind"] == "rehearsal"


def test_test_environment_rejects_trial_database(sim):
    with pytest.raises(config.ConfigError):
        config.check_db_path(sim.trial_db, env="test")


def test_test_environment_rejects_custom_data_path(sim):
    custom = config.PROJECT_ROOT / "data" / "custom.db"
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(custom, env="test")
    assert "测试环境" in str(caught.value)


@pytest.mark.parametrize("env_name", ["development", "test", "trial"])
def test_rehearsal_target_is_allowed_in_every_environment(sim, env_name):
    """tmp/restore_demo/ 演练目标对三种环境都允许（文档里支持这个用法）。"""
    checked = config.check_db_path(sim.rehearsal_db, env=env_name)
    assert checked["kind"] == "rehearsal"


def test_dotdot_cannot_reach_production(sim):
    sneaky = str(sim.trial_root / ".." / "huayoushu.db")
    with pytest.raises(config.ConfigError):
        config.check_db_path(sneaky, env="trial")


def test_symlink_cannot_reach_production(sim, tmp_path):
    _make_db(sim.production)
    link = tmp_path / "innocent.db"
    try:
        link.symlink_to(sim.production)
    except (OSError, NotImplementedError):  # pragma: no cover - 需要开发者权限
        pytest.skip("这台机器不允许创建符号链接")
    with pytest.raises(config.ConfigError):
        config.check_db_path(link, env="trial")


def test_wrong_suffix_is_rejected(sim):
    with pytest.raises(config.ConfigError) as caught:
        config.check_db_path(sim.data / "huayoushu.txt", env="development")
    assert ".db" in str(caught.value)


def test_empty_path_is_rejected(sim):
    with pytest.raises(config.ConfigError):
        config.check_db_path("", env="development")


# --- 脚本层：拒绝要发生在任何写入之前 -------------------------------------


def test_init_script_rejects_before_creating_anything(sim):
    init_db = _load_script("init_db")
    code = init_db.main(["--env", "trial", "--db", str(sim.production)])
    assert code == 1
    assert not sim.production.exists(), "被拒绝时不应该创建数据库文件"
    assert not sim.data.exists(), "被拒绝时连目录都不该建"


def test_backup_script_rejects_production_source(sim):
    backup_db = _load_script("backup_db")
    _make_db(sim.production)
    before = fingerprint(sim.production)
    code = backup_db.main(
        ["--env", "trial", "--db", str(sim.production), "--backup-dir", str(sim.backups)]
    )
    assert code == 1
    assert fingerprint(sim.production) == before
    assert not sim.backups.exists(), "被拒绝时不应该创建备份目录"


def test_restore_script_rejects_production_even_with_confirm(sim):
    restore_db = _load_script("restore_db")
    backup_db = _load_script("backup_db")
    _make_db(sim.production)
    code = backup_db.main(
        ["--env", "development", "--db", str(sim.production), "--backup-dir", str(sim.backups)]
    )
    assert code == 0
    backup_file = sorted(sim.backups.glob("*.db"))[-1]
    before = fingerprint(sim.production)
    code = restore_db.main(
        [
            "--env",
            "trial",
            "--db",
            str(sim.production),
            "--input",
            str(backup_file),
            "--confirm-production",
        ]
    )
    assert code == 1, "--confirm-production 也不能让试用环境碰正式库"
    assert fingerprint(sim.production) == before


def test_restore_development_needs_confirm_and_then_works(sim):
    restore_db = _load_script("restore_db")
    backup_db = _load_script("backup_db")
    _make_db(sim.production)
    assert backup_db.main(
        ["--env", "development", "--db", str(sim.production), "--backup-dir", str(sim.backups)]
    ) == 0
    backup_file = sorted(sim.backups.glob("*.db"))[-1]

    # 不带确认：拒绝，文件不动
    before = fingerprint(sim.production)
    assert restore_db.main(
        ["--env", "development", "--db", str(sim.production), "--input", str(backup_file)]
    ) == 1
    assert fingerprint(sim.production) == before

    # 带确认：允许
    assert restore_db.main(
        [
            "--env",
            "development",
            "--db",
            str(sim.production),
            "--input",
            str(backup_file),
            "--confirm-production",
        ]
    ) == 0
    assert sim.production.exists()


def test_restore_rehearsal_target_needs_no_confirm(sim):
    restore_db = _load_script("restore_db")
    backup_db = _load_script("backup_db")
    _make_db(sim.production)
    assert backup_db.main(
        ["--env", "development", "--db", str(sim.production), "--backup-dir", str(sim.backups)]
    ) == 0
    backup_file = sorted(sim.backups.glob("*.db"))[-1]

    code = restore_db.main(
        ["--env", "trial", "--db", str(sim.rehearsal_db), "--input", str(backup_file)]
    )
    assert code == 0
    assert sim.rehearsal_db.exists()


def test_protection_disabled_still_writes_only_into_tmp(sim, monkeypatch):
    """故意让 check_db_path 失效：证明测试目标本身就在 tmp，不会碰真实库。"""
    monkeypatch.setattr(
        config,
        "check_db_path",
        lambda raw, **kwargs: {
            "path": str(config.resolve_target(raw)),
            "kind": "other",
            "kind_label": "其它位置",
            "env": kwargs.get("env") or "trial",
        },
    )
    init_db = _load_script("init_db")
    sim.data.mkdir(parents=True, exist_ok=True)  # sqlite 需要父目录存在
    code = init_db.main(["--env", "trial", "--db", str(sim.production)])
    assert code == 0
    assert sim.production.exists()
    # 模拟库确实在 tmp 里；真实库由 real_database_untouched 夹具负责断言未变
    assert config._is_inside(sim.production, sim.root)
    assert sim.production.resolve() != REAL_PRODUCTION_DB


# --- 健康接口不泄露主机路径 -----------------------------------------------


def test_health_hides_host_paths(sim, monkeypatch):
    # 这个用例断言返回体里 env 是 test，所以显式把环境切成 test
    monkeypatch.setattr(config, "ENV", "test", raising=False)
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    text = str(payload)

    assert payload["ok"] is True
    assert payload["env"] == "test"
    # 阶段 3C 增加了 access（本机 / 私人网络），仍然只有模式标签，不带地址或路径
    assert set(payload) <= {
        "ok",
        "app",
        "version",
        "env",
        "env_label",
        "database",
        "access",
    }, "健康接口不应该扩大返回字段（尤其不要带路径）"
    assert "database" in payload
    assert set(payload["database"]) <= {"configured", "kind"}
    assert set(payload["access"]) == {"mode", "label"}
    assert payload["access"]["mode"] in ("local", "tailnet")
    for leak in (str(PROJECT_ROOT), "\\", "/", ".db", "uploads", "backups", ":\\"):
        assert leak not in text, f"健康接口泄露了主机信息：{leak}"
