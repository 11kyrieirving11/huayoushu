"""阶段 3C：Tailscale 私人网络访问的安全边界。

这些用例只验证"默认不会暴露"和"开了远程也必须登录、必须隔离"，
不会真的连 Tailscale（本机没有安装，测试里用命令替身模拟各版本输出）。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app import config
from app.services import auth

ROOT = Path(__file__).resolve().parent.parent.parent


def _load_check_module():
    """把 scripts/tailscale_check.py 当模块加载（scripts 不是包）。"""
    path = ROOT / "scripts" / "tailscale_check.py"
    spec = importlib.util.spec_from_file_location("tailscale_check_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    """按命令返回预设输出；记录调用过的命令，方便断言"只读"。"""

    def __init__(self, responses: dict[tuple[str, ...], tuple[int, str]]):
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]):
        self.calls.append(cmd)
        key = tuple(cmd[1:])  # 去掉可执行文件路径
        code, out = self.responses.get(key, (1, ""))
        return ts_check.CommandResult(code, out)


ts_check = _load_check_module()

STATUS_JSON = {
    "BackendState": "Running",
    "Self": {
        "DNSName": "my-pc.tailnet-abc.ts.net.",
        "TailscaleIPs": ["100.101.102.103", "fd7a:115c:a1e0::1"],
    },
}
SERVE_JSON = {"TCP": {"443": {"HTTPS": True}}, "Web": {"my-pc.tailnet-abc.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}}}}


def _runner(status=None, serve=None, funnel=None):
    responses = {
        ("status", "--json"): (0, json.dumps(status)) if status else (1, ""),
    }
    if serve is not None:
        responses[("serve", "status", "--json")] = (0, json.dumps(serve))
    if funnel is not None:
        responses[("funnel", "status", "--json")] = (0, json.dumps(funnel))
    return FakeRunner(responses)


def _up(_port):
    return True


# ---------------------------------------------------------------- 监听配置

def test_default_bind_is_loopback():
    bind = config.resolve_bind(env="development", host="127.0.0.1", port=8000, remote="off")
    assert bind["host"] == "127.0.0.1"
    assert bind["loopback"] is True
    assert bind["remote_mode"] == "off"
    assert bind["url_remote"] is None
    assert bind["access_label"] == "仅本机"


def test_development_rejects_remote_mode():
    with pytest.raises(config.ConfigError) as excinfo:
        config.resolve_bind(env="development", host="127.0.0.1", port=8000, remote="tailscale")
    message = str(excinfo.value)
    assert "development" in message
    assert "trial" in message


def test_test_env_also_rejects_remote_mode():
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="test", host="127.0.0.1", port=8000, remote="tailscale")


def test_trial_without_explicit_remote_stays_local():
    bind = config.resolve_bind(env="trial", host="127.0.0.1", port=8000, remote="off")
    assert bind["access_label"] == "仅本机"
    assert bind["url_remote"] is None


def test_wildcard_bind_is_rejected():
    for bad in ("0.0.0.0", "::", ""):
        with pytest.raises(config.ConfigError):
            config.resolve_bind(env="development", host=bad, port=8000, remote="off")


def test_non_loopback_bind_requires_tailscale_mode():
    with pytest.raises(config.ConfigError) as excinfo:
        config.resolve_bind(env="trial", host="100.101.102.103", port=8000, remote="off")
    assert "回环" in str(excinfo.value)


def test_public_ip_bind_is_rejected_even_in_bind_mode():
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="trial", host="8.8.8.8", port=8000, remote="tailscale", tailscale_mode="bind")


def test_serve_mode_keeps_loopback_and_bind_mode_accepts_tailnet():
    serve = config.resolve_bind(env="trial", host="127.0.0.1", port=8000, remote="tailscale", tailscale_mode="serve")
    assert serve["loopback"] is True
    assert serve["access_label"] == "私人网络（Tailscale）"

    bound = config.resolve_bind(
        env="trial", host="100.101.102.103", port=8000, remote="tailscale", tailscale_mode="bind"
    )
    assert bound["tailnet_bind"] == "ipv4"
    assert bound["url_remote"] == "http://100.101.102.103:8000"
    assert any("HTTPS" in note for note in bound["notes"])


def test_invalid_port_and_modes_are_rejected():
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="development", host="127.0.0.1", port=80, remote="off")
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="development", host="127.0.0.1", port=70000, remote="off")
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="development", host="127.0.0.1", port=8000, remote="lan")
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="trial", host="127.0.0.1", port=8000, remote="tailscale", tailscale_mode="funnel")


def test_unknown_env_is_rejected():
    with pytest.raises(config.ConfigError):
        config.resolve_bind(env="production", host="127.0.0.1", port=8000, remote="off")


# ---------------------------------------------------------------- 检查脚本

def test_check_reports_not_installed_with_hint():
    result = ts_check.check(port=8000, command=None, runner=_runner(), port_probe=_up)
    # 本机没装 tailscale：check() 用 shutil.which 找不到就会报 10
    if result["installed"]:
        pytest.skip("本机装了 Tailscale，这条用例只验证未安装分支")
    assert result["code"] == ts_check.NOT_INSTALLED
    assert "tailscale.com/download" in "\n".join(result["next_steps"])


def test_check_distinguishes_running_but_logged_out(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")
    runner = _runner(status={"BackendState": "NeedsLogin", "Self": {"TailscaleIPs": []}})
    result = ts_check.check(port=8000, command=str(fake), runner=runner, port_probe=_up)
    assert result["code"] == ts_check.NOT_LOGGED_IN
    assert "登录" in result["label"]


def test_check_reports_serve_missing_and_funnel_risk(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")

    missing = ts_check.check(
        port=8000, command=str(fake), runner=_runner(status=STATUS_JSON, serve={}), port_probe=_up
    )
    assert missing["code"] == ts_check.SERVE_MISSING
    assert any("tailscale serve" in step for step in missing["next_steps"])

    exposed = ts_check.check(
        port=8000,
        command=str(fake),
        runner=_runner(status=STATUS_JSON, serve=SERVE_JSON, funnel={"AllowFunnel": {"my-pc.tailnet-abc.ts.net:443": True}}),
        port_probe=_up,
    )
    assert exposed["code"] == ts_check.FUNNEL_RISK
    assert any("funnel reset" in step for step in exposed["next_steps"])


def test_check_ok_when_everything_ready(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")
    runner = _runner(status=STATUS_JSON, serve=SERVE_JSON, funnel={})
    result = ts_check.check(port=8000, command=str(fake), runner=runner, port_probe=_up)
    assert result["code"] == ts_check.OK
    assert result["serve_ready"] is True
    assert result["funnel_enabled"] is False
    assert "https://my-pc.tailnet-abc.ts.net" in "\n".join(result["next_steps"])


def test_check_reports_app_down(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")
    runner = _runner(status=STATUS_JSON, serve=SERVE_JSON, funnel={})
    result = ts_check.check(port=8000, command=str(fake), runner=runner, port_probe=lambda _p: False)
    assert result["code"] == ts_check.APP_DOWN


def test_check_is_read_only(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")
    runner = _runner(status=STATUS_JSON, serve=SERVE_JSON, funnel={})
    ts_check.check(port=8000, command=str(fake), runner=runner, port_probe=_up)
    subcommands = {call[1] for call in runner.calls}
    # 只允许查询类子命令，绝不能出现 up / login / serve 设置 / funnel 设置
    assert subcommands <= {"status", "serve", "funnel"}
    flat = [arg for call in runner.calls for arg in call[1:]]
    assert "reset" not in flat
    assert "--bg" not in flat


def test_check_output_has_no_secrets_or_absolute_paths(tmp_path):
    fake = tmp_path / "fake-tailscale.exe"
    fake.write_text("", encoding="utf-8")
    runner = _runner(status=STATUS_JSON, serve=SERVE_JSON, funnel={})
    result = ts_check.check(port=8000, command=str(fake), runner=runner, port_probe=_up)
    text = ts_check.render(result) + json.dumps(result, ensure_ascii=False)
    assert "sk-" not in text
    assert "C:\\" not in text
    assert "D:\\" not in text
    assert "huayoushu.db" not in text
    # 邮箱之类也不该出现
    assert "@" not in text


# ---------------------------------------------------------------- 请求安全

def test_health_does_not_leak_paths(client):
    body = client.get("/api/health").json()
    text = json.dumps(body, ensure_ascii=False)
    assert "D:\\" not in text and "C:\\" not in text
    assert "huayoushu.db" not in text
    assert set(body) == {"ok", "app", "version", "env", "env_label", "database", "access"}
    assert body["access"]["mode"] in {"local", "tailnet"}


def test_financial_api_requires_login_in_trial(temp_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app import db
    from app.main import app

    monkeypatch.setattr(config, "ENV", "trial", raising=False)
    with TestClient(app) as client:
        for path in ("/api/transactions", "/api/plan", "/api/purchases", "/api/category-memory", "/api/import/batches"):
            response = client.get(path)
            assert response.status_code in (401, 403), f"{path} 未登录却返回 {response.status_code}"


def test_spoofed_identity_headers_are_rejected(client):
    for header in ("X-User-Id", "X-Env", "X-Role", "X-Admin", "X-User"):
        response = client.get("/api/transactions", headers={header: "1"})
        assert response.status_code == 400, f"{header} 没有被拒绝"
        assert "身份" in response.json()["detail"]


def test_foreign_host_is_rejected_in_trial(temp_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(config, "ENV", "trial", raising=False)
    with TestClient(app) as client:
        ok = client.get("/api/health", headers={"host": "my-pc.tailnet-abc.ts.net"})
        assert ok.status_code == 200

        blocked = client.get("/api/health", headers={"host": "evil.example.com"})
        assert blocked.status_code == 400
        assert "Tailscale" in blocked.json()["detail"]


def test_session_cookie_is_secure_only_for_serve_mode(monkeypatch, client):
    from conftest import create_account

    create_account(client, username="cookie_user", password="Passw0rd!")

    monkeypatch.setattr(config, "ENV", "trial", raising=False)
    monkeypatch.setattr(config, "REMOTE_MODE", "off", raising=False)
    local = client.post("/api/auth/login", json={"username": "cookie_user", "password": "Passw0rd!"})
    assert local.status_code == 200
    local_cookie = local.headers.get("set-cookie", "")
    assert "HttpOnly" in local_cookie
    assert "Secure" not in local_cookie

    monkeypatch.setattr(config, "REMOTE_MODE", "tailscale", raising=False)
    monkeypatch.setattr(config, "TAILSCALE_MODE", "serve", raising=False)
    remote = client.post("/api/auth/login", json={"username": "cookie_user", "password": "Passw0rd!"})
    assert remote.status_code == 200
    assert "Secure" in remote.headers.get("set-cookie", "")


def test_two_trial_users_are_fully_isolated(temp_db, monkeypatch):
    from fastapi.testclient import TestClient

    from conftest import create_account, login
    from app.main import app

    monkeypatch.setattr(config, "ENV", "trial", raising=False)

    with TestClient(app) as setup:
        create_account(setup, username="alpha", password="Passw0rd!")
        create_account(setup, username="beta", password="Passw0rd!")

    with TestClient(app) as alpha_client:
        login(alpha_client, "alpha")
        created = alpha_client.post(
            "/api/transactions",
            json={
                "trade_date": "2026-10-01",
                "amount_cents": 1234,
                "direction": "expense",
                "status": "success",
                "merchant": "alpha 的食堂",
                "category": "餐饮",
            },
        )
        assert created.status_code == 200, created.text
        alpha_client.patch(f"/api/transactions/{created.json()['item']['id']}", json={"category": "学习"})
        alpha_client.put(
            "/api/plan",
            json={
                "mode": "total",
                "start_date": "2026-10-01",
                "end_date": "2026-10-31",
                "opening_cents": 100000,
                "savings_goal_cents": 0,
                "buffer_cents": 0,
                "necessary": [],
                "category_budgets": [],
                "focus_categories": [],
            },
        )
        alpha_memory = alpha_client.get("/api/category-memory").json()
        assert alpha_memory["rules"], "改了分类应该产生一条记忆"

    with TestClient(app) as beta_client:
        login(beta_client, "beta")
        assert beta_client.get("/api/transactions").json()["total"] == 0
        assert beta_client.get("/api/purchases").json()["items"] == []
        assert beta_client.get("/api/plan").json()["budget"]["has_plan"] is False
        assert beta_client.get("/api/category-memory").json()["rules"] == []
        assert beta_client.get("/api/import/batches").json()["items"] == []
