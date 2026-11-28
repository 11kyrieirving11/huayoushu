"""pytest 公共夹具：每个测试用独立的临时数据库，绝不动 data/huayoushu.db。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 阶段 0：测试的数据库必须在临时目录里，碰不到 data/huayoushu.db。
# 阶段 3A：默认用 development 环境跑历史用例——那套用例假设"本机单人、不用登录"。
# 需要验证登录/隔离的用例自己把 config.ENV 改成 test 或 trial（见 auth_env 夹具）。
# 环境名是在导入时读出来的，所以必须在 import app.config 之前设置。
os.environ["HUAYOUSHU_ENV"] = "development"
os.environ.pop("APP_DB_PATH", None)
os.environ.pop("APP_DATA_DIR", None)

from app import config, db  # noqa: E402


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(config, "DB_PATH", path, raising=False)
    db.init_db()
    return path


@pytest.fixture()
def env_test(temp_db, monkeypatch):
    """把环境切成 test：这时候所有财务接口都必须先登录。"""
    from app import config as cfg

    monkeypatch.setattr(cfg, "ENV", "test", raising=False)
    yield "test"


@pytest.fixture()
def client_test(temp_db, env_test):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def create_account(client, username="alice", password="Passw0rd!", role="user"):
    """直接建号（绕过邀请码），返回用户 dict。测试里用得最多。"""
    from app import db
    from app.services import auth

    with db.connect() as conn:
        user = auth.create_user(conn, username=username, password=password, role=role)
    return user


def login(client, username="alice", password="Passw0rd!"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response


@pytest.fixture()
def client(temp_db):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


def make_plan(**overrides):
    plan = {
        "id": 1,
        "mode": "total",
        "start_date": "2025-09-01",
        "end_date": "2025-09-30",
        "baseline_date": "2025-09-01",
        "include_baseline_day": 1,
        "opening_cents": 250000,
        "savings_goal_cents": 0,
        "buffer_cents": 0,
        "focus_categories": "[]",
        "is_demo": 0,
    }
    plan.update(overrides)
    return plan


def make_tx(trade_date: str, amount_cents: int, **overrides):
    tx = {
        "trade_date": trade_date,
        "amount_cents": amount_cents,
        "direction": "expense",
        "status": "success",
        "merchant": "测试商户",
        "category": "餐饮",
        "source": "manual",
        "is_demo": 0,
    }
    tx.update(overrides)
    return tx

# ---------- 阶段 3B：AI 测试隔离（任何用例都不许连真实模型） ----------
# 本机可能配了 backend/.env（真实密钥）、系统环境变量或 CI secrets，测试不能"假定没配置"。
# 两道锁：
#   1) 把模型配置清空 → ai_client.is_configured() 恒为 False，未配置用例稳定得到 503；
#   2) 把真正发 HTTP 的那一步（ai_client._post_chat）换成"一调就失败" →
#      万一哪条用例忘了 fake，也会立刻炸在这里，而不是悄悄连外网、花真钱。
# 需要"模型已配置"的用例请用 tests/test_ai.py 里的 fake_ai 夹具，它会替换 call_json。
@pytest.fixture(autouse=True)
def ai_isolation(monkeypatch):
    from app.services import ai_client

    for field in ("TEXT_AI_BASE_URL", "TEXT_AI_MODEL", "TEXT_AI_API_KEY"):
        monkeypatch.setattr(config, field, "", raising=False)

    def blocked(*_args, **_kwargs):
        raise AssertionError(
            "测试里不允许真的调用模型服务：请用 fake_ai 夹具替换 ai_client.call_json"
        )

    monkeypatch.setattr(ai_client, "_post_chat", blocked)
    yield
