"""阶段 3B.1：个人分类记忆（写入、匹配、套用、管理）与两条 AI 分类流程。

所有测试都用临时库 + 假的模型提供方（`fake_ai` / 显式 `call_json` 替换），
不会向真实模型发请求，也不碰 development / trial 的真实数据库。
"""

from __future__ import annotations

import pytest

from app.db import connect
from app.services import ai_client, category_memory
from conftest import create_account, login
from test_import_commit import commit
from test_import_api import upload

CATEGORIES = ["餐饮", "交通", "学习", "日用", "娱乐社交", "医疗", "住宿水电", "通讯", "其他"]

COLUMNS = ["交易时间", "金额", "收支方向", "交易状态", "商户", "分类", "备注", "交易号", "商品"]

# 带「商品」列的映射：记忆优先按「商户 + 商品」匹配，所以要真的把商品传进去
MAPPING = {
    "trade_date": 0,
    "amount": 1,
    "direction": 2,
    "status": 3,
    "merchant": 4,
    "category": 5,
    "note": 6,
    "external_id": 7,
    "product": 8,
}


# ----------------------------------------------------------------- 小工具


def _login_new(client, username: str, password: str = "Passw0rd!") -> None:
    create_account(client, username=username, password=password)
    client.post("/api/auth/logout")
    assert login(client, username=username, password=password).status_code == 200


def _seed(client, *, merchant="三食堂", product="午饭", category="餐饮", amount=1550,
          trade_date="2025-09-05", direction="expense", external_id=None) -> int:
    payload = {
        "trade_date": trade_date,
        "amount_cents": amount,
        "direction": direction,
        "status": "success",
        "merchant": merchant,
        "category": category,
        "product": product,
    }
    if external_id:
        payload["external_id"] = external_id
    resp = client.post("/api/transactions", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()["item"]["id"]


def _consent(client) -> None:
    assert client.put("/api/ai/preferences", json={"consent": True}).status_code == 200


def _rules(client) -> list[dict]:
    data = client.get("/api/category-memory").json()
    assert data["ok"] is True
    return data["rules"]


def _ai_log_count() -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM ai_call_log").fetchone()["n"]


def _xlsx(rows: list[list]) -> bytes:
    """自己造一份带「商品」列的 xlsx（测试样例表头 = COLUMNS）。"""
    from datetime import datetime  # noqa: F401  （只用于对齐类型，不参与逻辑）
    from io import BytesIO

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "账单"
    sheet.append(COLUMNS)
    for row in rows:
        sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload_rows(client, rows: list[list]) -> dict:
    response = upload(client, filename="账单.xlsx", data=_xlsx(rows))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def single_user(temp_db):
    """直接开一个临时库连接，用来测纯函数（不经过 HTTP）。"""
    with connect() as conn:
        yield conn


@pytest.fixture
def fake_classifier(monkeypatch):
    """假的分类/复核模型：记录每次请求，并回一份可控的 items。"""
    calls: list[str] = []
    state = {"items": []}

    def fake_call(system_prompt, user_prompt, max_tokens=None, temperature=0.4):
        calls.append(user_prompt)
        return {
            "data": {"items": list(state["items"])},
            "text": "{}",
            "tokens_in": 20,
            "tokens_out": 10,
            "latency_ms": 3,
            "model": "fake-model",
        }

    monkeypatch.setattr(ai_client, "is_configured", lambda: True)
    monkeypatch.setattr(
        ai_client,
        "status",
        lambda: {
            "configured": True,
            "model": "fake-model",
            "base_url": "http://127.0.0.1:9/v1",
            "endpoint": "http://127.0.0.1:9/v1/chat/completions",
            "timeout_seconds": 5,
            "status_text": "已配置文本模型",
        },
    )
    monkeypatch.setattr(ai_client, "call_json", fake_call)
    return {"calls": calls, "state": state}


# ----------------------------------------------------------- 规范化与匹配


def test_normalize_key_is_conservative():
    # 只做「去首尾空格 + 合并连续空格」，不会把中间的空格删掉：
    # "三 食堂" 和 "三食堂" 是两个不同的键（宁可少命中，也不张冠李戴）。
    assert category_memory.normalize_key("  三  食堂 ") == "三 食堂"
    assert category_memory.normalize_key("三食堂") == "三食堂"
    assert category_memory.normalize_key("Starbucks") == category_memory.normalize_key("starbucks")
    # 只统一常见标点，不做任何模糊处理
    assert category_memory.normalize_key("美团（外卖）") == "美团(外卖)"
    # 子串 / 相似名称不能算同一个商户
    assert category_memory.normalize_key("三食堂") != category_memory.normalize_key("三食堂二楼")
    assert category_memory.normalize_key("海底捞火锅") != category_memory.normalize_key("海底捞")


def test_upsert_uses_product_key_and_skips_other(single_user):
    conn = single_user
    exact = category_memory.upsert_rule(
        conn, None, merchant="三食堂", product="午饭", category="餐饮", source="manual"
    )
    assert exact["scope"] == category_memory.SCOPE_MERCHANT_PRODUCT
    assert exact["merchant_key"] == "三食堂"
    assert exact["product_key"] == "午饭"

    merchant_only = category_memory.upsert_rule(
        conn, None, merchant="三食堂", product="", category="餐饮", source="manual"
    )
    assert merchant_only["scope"] == category_memory.SCOPE_MERCHANT
    assert merchant_only["product_key"] == ""

    # 「其他」等于"还不知道"，不能变成规则
    assert category_memory.upsert_rule(
        conn, None, merchant="三食堂", product="晚饭", category="其他", source="manual"
    ) is None
    # 没有商户名就没有规则
    assert category_memory.upsert_rule(
        conn, None, merchant="", product="", category="餐饮", source="manual"
    ) is None


def test_find_prefers_exact_then_merchant(single_user):
    conn = single_user
    exact = category_memory.upsert_rule(
        conn, None, merchant="三食堂", product="午饭", category="餐饮", source="manual"
    )
    found = category_memory.find_for(conn, None, merchant="三食堂", product="午饭")
    assert found["id"] == exact["id"]
    assert found["scope"] == category_memory.SCOPE_MERCHANT_PRODUCT

    # 商品名不同：不能靠"相似"匹配到"午饭"
    assert category_memory.find_for(conn, None, merchant="三食堂", product="晚饭") is None

    category_memory.upsert_rule(
        conn, None, merchant="三食堂", product="", category="日用", source="manual"
    )
    fallback = category_memory.find_for(conn, None, merchant="三食堂", product="晚饭")
    assert fallback["category"] == "日用"
    assert fallback["scope"] == category_memory.SCOPE_MERCHANT
    # 精确命中优先于商户级兜底
    assert category_memory.find_for(conn, None, merchant="三食堂", product="午饭")["category"] == "餐饮"


def test_apply_to_rows_marks_source_and_keeps_user_choice(single_user):
    conn = single_user
    category_memory.upsert_rule(conn, None, merchant="三食堂", product="午饭", category="餐饮", source="manual")
    category_memory.upsert_rule(conn, None, merchant="三食堂", product="", category="日用", source="manual")
    rows = [
        {"row_no": 1, "values": {"merchant": "三食堂", "product": "午饭", "category": "其他", "category_source": "default"}},
        {"row_no": 2, "values": {"merchant": "三食堂", "product": "晚饭", "category": "其他", "category_source": "default"}},
        {"row_no": 3, "values": {"merchant": "三食堂", "product": "午饭", "category": "学习", "category_source": "user"}},
        {"row_no": 4, "values": {"merchant": "全家", "product": "", "category": "其他", "category_source": "default"}},
    ]
    stats = category_memory.apply_to_rows(conn, None, rows)
    assert rows[0]["values"]["category"] == "餐饮"
    assert rows[0]["values"]["category_source"] == "memory"
    assert rows[0]["memory"]["scope"] == category_memory.SCOPE_MERCHANT_PRODUCT
    assert rows[1]["values"]["category"] == "日用"
    assert rows[1]["memory"]["needs_confirm"] is True
    # 用户当前明确改过的分类不能被记忆覆盖
    assert rows[2]["values"]["category"] == "学习"
    assert rows[2]["values"]["category_source"] == "user"
    assert rows[3].get("memory") is None
    assert stats["applied"] == 2
    assert stats["exact"] == 1
    assert stats["merchant"] == 1
    assert set(stats["rows"]) == {1, 2}


def test_apply_to_rows_is_pure_and_writes_no_memory(single_user):
    conn = single_user
    rows = [{"row_no": 1, "values": {"merchant": "三食堂", "product": "午饭", "category": "其他", "category_source": "default"}}]
    category_memory.apply_to_rows(conn, None, rows)
    assert category_memory.list_rules(conn, None) == []


# ------------------------------------------------------------ 记忆的写入


def test_manual_category_edit_creates_and_updates_memory(client):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="餐饮")
    assert _rules(client) == []

    assert client.patch(f"/api/transactions/{tx_id}", json={"category": "日用"}).status_code == 200
    rules = _rules(client)
    assert len(rules) == 1
    assert rules[0]["scope"] == category_memory.SCOPE_MERCHANT_PRODUCT
    assert rules[0]["category"] == "日用"
    assert rules[0]["source"] == "manual"

    # 再改一次是"更新"，不是新增一条重复规则
    assert client.patch(f"/api/transactions/{tx_id}", json={"category": "学习"}).status_code == 200
    rules = _rules(client)
    assert len(rules) == 1
    assert rules[0]["category"] == "学习"


def test_manual_edit_without_product_falls_back_to_merchant_rule(client):
    tx_id = _seed(client, merchant="一卡通", product="", category="其他")
    assert client.patch(f"/api/transactions/{tx_id}", json={"category": "住宿水电"}).status_code == 200
    rules = _rules(client)
    assert len(rules) == 1
    assert rules[0]["scope"] == category_memory.SCOPE_MERCHANT
    assert rules[0]["product_key"] == ""


def test_bulk_category_writes_one_rule_per_row(client):
    first = _seed(client, merchant="打印店", product="打印", category="其他")
    second = _seed(client, merchant="打印店", product="复印", category="其他")
    resp = client.post(
        "/api/transactions/bulk-category", json={"ids": [first, second], "category": "学习"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["updated"] == 2
    rules = _rules(client)
    assert {rule["product_key"] for rule in rules} == {"打印", "复印"}
    assert all(rule["category"] == "学习" for rule in rules)


def test_patch_without_category_does_not_touch_memory(client):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="餐饮")
    assert client.patch(f"/api/transactions/{tx_id}", json={"merchant": "四食堂"}).status_code == 200
    assert _rules(client) == []


# ------------------------------------------------------- Excel 导入与记忆


def test_preview_applies_memory_and_reports_source(client):
    # 先在账单里手动定一次分类 → 建立记忆
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    assert client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"}).status_code == 200

    uploaded = _upload_rows(client, [
        ["2025-09-06", "15.50", "支出", "交易成功", "三食堂", "其他", "", "T-1", "午饭"],
        ["2025-09-07", "8.00", "支出", "交易成功", "打印店", "其他", "", "T-2", "打印"],
    ])
    preview = client.post("/api/import/preview", json={
        "file_id": uploaded["file"]["file_id"],
        "sheet": uploaded["sheets"][0]["name"],
        "header_row": 1,
        "mapping": MAPPING,
        "defaults": {"direction": "", "status": "", "category": ""},
        "offset": 0,
        "limit": 50,
    })
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["memory"]["applied"] == 1
    first = body["rows"][0]
    assert first["values"]["category"] == "餐饮"
    assert first["values"]["category_source"] == "memory"
    assert first["memory"]["scope"] == category_memory.SCOPE_MERCHANT_PRODUCT
    # 没命中的行保持原样，也不会因为预览就写进记忆
    assert body["rows"][1]["values"]["category_source"] != "memory"
    assert len(_rules(client)) == 1


def test_preview_does_not_write_new_memory(client):
    uploaded = _upload_rows(client, [
        ["2025-09-06", "15.50", "支出", "交易成功", "三食堂", "其他", "", "T-1", "午饭"],
    ])
    client.post("/api/import/preview", json={
        "file_id": uploaded["file"]["file_id"],
        "sheet": uploaded["sheets"][0]["name"],
        "header_row": 1,
        "mapping": MAPPING,
        "defaults": {"direction": "", "status": "", "category": ""},
        "offset": 0,
        "limit": 50,
    })
    assert _rules(client) == []


def test_commit_remembers_only_rows_the_user_classified(client):
    uploaded = _upload_rows(client, [
        ["2025-09-06", "15.50", "支出", "交易成功", "三食堂", "其他", "", "T-1", "午饭"],
        ["2025-09-07", "8.00", "支出", "交易成功", "打印店", "其他", "", "T-2", "打印"],
    ])
    sheet = uploaded["sheets"][0]["name"]
    checked = client.post("/api/import/check", json={
        "file_id": uploaded["file"]["file_id"],
        "sheet": sheet,
        "header_row": 1,
        "platform": "alipay",
        "mapping": MAPPING,
        "defaults": {"direction": "", "status": "", "category": ""},
        "edits": [{"row_no": 2, "trade_date": "2025-09-06", "amount_text": "15.50",
                   "direction": "expense", "status": "success", "merchant": "三食堂",
                   "product": "午饭", "category": "餐饮"}],
        "excluded_rows": [],
        "include_rows": [],
        "ownership": [],
    })
    assert checked.status_code == 200, checked.text
    result = commit(client, checked.json()["check_id"])
    assert result.status_code == 200, result.text

    rules = _rules(client)
    assert len(rules) == 1
    assert rules[0]["merchant_key"] == "三食堂"
    assert rules[0]["category"] == "餐饮"
    assert rules[0]["source"] == "import_confirmed"


def test_platform_category_from_excel_does_not_become_memory(client):
    # 支付宝文件里自带「交易分类=餐饮美食」，这属于平台映射，不能写进个人记忆
    uploaded = _upload_rows(client, [
        ["2025-09-06", "15.50", "支出", "交易成功", "三食堂", "餐饮美食", "", "T-1", "午饭"],
    ])
    sheet = uploaded["sheets"][0]["name"]
    checked = client.post("/api/import/check", json={
        "file_id": uploaded["file"]["file_id"],
        "sheet": sheet,
        "header_row": 1,
        "platform": "alipay",
        "mapping": MAPPING,
        "defaults": {"direction": "", "status": "", "category": ""},
        "edits": [],
        "excluded_rows": [],
        "include_rows": [],
        "ownership": [],
    })
    assert checked.status_code == 200, checked.text
    assert commit(client, checked.json()["check_id"]).status_code == 200
    assert _rules(client) == []


# ------------------------------------------------- AI 猜分类与记忆的关系


def test_classify_uses_memory_and_never_calls_provider(client, fake_classifier):
    _consent(client)
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    with connect() as conn:
        category_memory.upsert_rule(conn, None, merchant="三食堂", product="午饭", category="餐饮", source="manual")

    before = _ai_log_count()
    data = client.post(
        "/api/ai/classify", json={"tx_ids": [tx_id], "request_key": "req-mem-1"}
    ).json()

    assert data["ai_called"] is False
    assert data["memory_applied"] == 1
    assert fake_classifier["calls"] == []
    assert _ai_log_count() == before
    candidate = data["candidates"][0]
    assert candidate["suggested_category"] == "餐饮"
    assert candidate["source"] == "memory"
    # 命中也只是候选，账本不动
    row = client.get("/api/transactions").json()["items"][0]
    assert row["category"] == "其他"


def test_classify_sends_only_rows_without_memory(client, fake_classifier):
    _consent(client)
    known = _seed(client, merchant="三食堂", product="午饭", category="其他")
    unknown = _seed(client, merchant="打印店", product="打印", category="其他", external_id="T-9")
    with connect() as conn:
        category_memory.upsert_rule(conn, None, merchant="三食堂", product="午饭", category="餐饮", source="manual")

    fake_classifier["state"]["items"] = [{"i": 1, "category": "学习", "reason": "打印"}]
    data = client.post(
        "/api/ai/classify", json={"tx_ids": [known, unknown], "request_key": "req-mem-2"}
    ).json()

    assert data["ai_called"] is True
    assert data["ai_requested"] == 1
    assert len(fake_classifier["calls"]) == 1
    prompt = fake_classifier["calls"][0]
    assert "打印店" in prompt
    assert "三食堂" not in prompt
    by_id = {item["tx_id"]: item for item in data["candidates"]}
    assert by_id[known]["source"] == "memory"
    assert by_id[unknown]["source"] == "ai"
    assert by_id[unknown]["suggested_category"] == "学习"


def test_classify_without_consent_never_reaches_provider(client, fake_classifier):
    tx_id = _seed(client, merchant="打印店", product="打印", category="其他")
    resp = client.post("/api/ai/classify", json={"tx_ids": [tx_id], "request_key": "req-noc-1"})
    assert resp.status_code == 403
    assert fake_classifier["calls"] == []
    assert _ai_log_count() == 0


# ------------------------------------------------------- 已分类 AI 复核


def test_review_is_separate_endpoint_and_only_flags_suspects(client, fake_classifier):
    _consent(client)
    wrong = _seed(client, merchant="三食堂", product="午饭", category="交通")
    right = _seed(client, merchant="打印店", product="打印", category="学习", external_id="T-8")

    fake_classifier["state"]["items"] = [{"i": 1, "category": "餐饮", "reason": "在食堂吃饭"}]
    data = client.post(
        "/api/ai/review", json={"tx_ids": [wrong, right], "request_key": "req-rev-1"}
    ).json()

    assert data["ok"] is True
    assert data["kind"] == "review"
    assert data["flagged_count"] == 1
    by_id = {item["tx_id"]: item for item in data["candidates"]}
    assert by_id[wrong]["has_suggestion"] is True
    assert by_id[wrong]["current_category"] == "交通"
    assert by_id[wrong]["suggested_category"] == "餐饮"
    assert by_id[right]["has_suggestion"] is False
    # 复核绝不改账本
    rows = {row["id"]: row for row in client.get("/api/transactions").json()["items"]}
    assert rows[wrong]["category"] == "交通"
    assert rows[right]["category"] == "学习"


def test_review_skips_unclassified_and_rejects_foreign_rows(client, fake_classifier):
    _consent(client)
    # 未分类的记录：接口不允许 category 为空，所以直接写库；复核时应当被跳过
    with connect() as conn:
        conn.execute(
            "INSERT INTO transactions (user_id, trade_date, amount_cents, direction, status,"
            " merchant, product, category, source, created_at, updated_at)"
            " VALUES (NULL, '2025-09-05', 800, 'expense', 'success', '打印店', '打印', '',"
            " 'manual', '2025-09-05T10:00:00', '2025-09-05T10:00:00')"
        )
        unclassified = conn.execute(
            "SELECT id FROM transactions ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
    resp = client.post("/api/ai/review", json={"tx_ids": [unclassified], "request_key": "req-rev-2"})
    assert resp.status_code == 400
    assert fake_classifier["calls"] == []

    foreign = _seed(client, merchant="别人的店", product="东西", category="餐饮")
    create_account(client, "bob", "Passw0rd!", "user")
    client.post("/api/auth/logout")
    login(client, "bob", "Passw0rd!")
    client.put("/api/ai/preferences", json={"consent": True})
    resp = client.post("/api/ai/review", json={"tx_ids": [foreign], "request_key": "req-rev-3"})
    assert resp.status_code == 400
    assert fake_classifier["calls"] == []


def test_review_ignores_illegal_model_output(client, fake_classifier):
    _consent(client)
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="交通")
    fake_classifier["state"]["items"] = [
        {"i": 1, "category": "不存在的分类", "reason": "乱写"},
        {"i": 9, "category": "餐饮", "reason": "越界序号"},
    ]
    data = client.post("/api/ai/review", json={"tx_ids": [tx_id], "request_key": "req-rev-4"}).json()
    assert data["flagged_count"] == 0
    assert data["candidates"][0]["has_suggestion"] is False
    row = client.get("/api/transactions").json()["items"][0]
    assert row["category"] == "交通"


def test_review_confirm_writes_memory_only_after_user_action(client, fake_classifier):
    _consent(client)
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="交通")
    fake_classifier["state"]["items"] = [{"i": 1, "category": "餐饮", "reason": "在食堂吃饭"}]
    client.post("/api/ai/review", json={"tx_ids": [tx_id], "request_key": "req-rev-5"})
    # 复核完成但用户还没点确认：记忆里不该出现任何东西
    assert _rules(client) == []

    assert client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"}).status_code == 200
    rules = _rules(client)
    assert len(rules) == 1
    assert rules[0]["category"] == "餐饮"
    assert rules[0]["source"] == "manual"


def test_review_requires_consent(client, fake_classifier):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="交通")
    resp = client.post("/api/ai/review", json={"tx_ids": [tx_id], "request_key": "req-rev-6"})
    assert resp.status_code == 403
    assert fake_classifier["calls"] == []


# ------------------------------------------------------------ 记忆管理接口


def test_memory_api_lists_edits_and_deletes(client):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"})
    rule = _rules(client)[0]

    patched = client.patch(f"/api/category-memory/{rule['id']}", json={"category": "学习"})
    assert patched.status_code == 200
    assert patched.json()["rule"]["category"] == "学习"

    assert client.patch(f"/api/category-memory/{rule['id']}", json={"category": "肯德基"}).status_code == 422
    assert client.delete(f"/api/category-memory/{rule['id']}").status_code == 200
    assert _rules(client) == []


def test_memory_api_is_per_user(client):
    first = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{first}", json={"category": "餐饮"})

    create_account(client, "bob", "Passw0rd!", "user")
    client.post("/api/auth/logout")
    login(client, "bob", "Passw0rd!")
    assert _rules(client) == []

    second = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{second}", json={"category": "学习"})
    own = _rules(client)
    assert len(own) == 1 and own[0]["category"] == "学习"
    # 别人的规则看不到、改不了、删不掉
    assert client.patch("/api/category-memory/1", json={"category": "餐饮"}).status_code == 404
    assert client.delete("/api/category-memory/1").status_code == 404


def test_memory_clear_endpoint(client):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"})
    assert len(_rules(client)) == 1
    assert client.delete("/api/category-memory").status_code == 200
    assert _rules(client) == []


# --------------------------------------------------------------- 清除口径


def test_clear_bills_keeps_memory_but_clear_all_removes_it(client):
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"})
    assert len(_rules(client)) == 1

    bills = client.post("/api/data/clear", json={"scope": "bills", "confirm_text": "清空"})
    assert bills.status_code == 200
    assert "分类记忆也保留" in bills.json()["message"]
    assert len(_rules(client)) == 1

    allclear = client.post("/api/data/clear", json={"scope": "all", "confirm_text": "清空"})
    assert allclear.status_code == 200
    assert _rules(client) == []


def test_deleting_account_removes_memory(client):
    create_account(client, "carol", "Car0lPass!", "user")
    client.post("/api/auth/logout")
    login(client, "carol", "Car0lPass!")
    tx_id = _seed(client, merchant="三食堂", product="午饭", category="其他")
    client.patch(f"/api/transactions/{tx_id}", json={"category": "餐饮"})
    assert len(_rules(client)) == 1
    with connect() as conn:
        user_id = conn.execute("SELECT id FROM users WHERE username = 'carol'").fetchone()["id"]

    resp = client.post("/api/account/delete", json={"password": "Car0lPass!", "confirm_text": "删除"})
    assert resp.status_code == 200, resp.text
    with connect() as conn:
        left = conn.execute(
            "SELECT COUNT(*) AS n FROM category_memory WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]
    assert left == 0
