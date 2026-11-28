"""接口层测试：保存预算、重复提交、删除撤销后的统计恢复、清空数据。"""

from __future__ import annotations

import uuid

from app import config


def plan_payload(**overrides):
    data = {
        "mode": "total",
        "start_date": "2025-09-01",
        "end_date": "2025-09-30",
        "opening_cents": 250000,
        "savings_goal_cents": 20000,
        "buffer_cents": 10000,
        "focus_categories": ["娱乐社交"],
        "necessary": [
            {"name": "吃饭", "category": "餐饮", "amount_cents": 90000},
            {"name": "交通", "category": "交通", "amount_cents": 15000},
        ],
        "category_budgets": [{"category": "娱乐社交", "amount_cents": 20000}],
    }
    data.update(overrides)
    return data


def add_tx(client, *, trade_date="2025-09-05", amount_cents=3000, category="餐饮", **extra):
    payload = {
        "trade_date": trade_date,
        "amount_cents": amount_cents,
        "direction": "expense",
        "status": "success",
        "merchant": "三食堂",
        "category": category,
        "client_request_id": extra.pop("client_request_id", None) or f"tx-{uuid.uuid4()}",
    }
    payload.update(extra)
    response = client.post("/api/transactions", json=payload)
    return response


def test_health_and_meta(client):
    assert client.get("/api/health").json()["ok"] is True
    meta = client.get("/api/meta").json()
    assert any(item["key"] == "餐饮" for item in meta["categories"])
    assert len(meta["urgency_options"]) == 3


def test_meta_data_policy_matches_implemented_screenshot_import(client):
    """数据说明不能落后于实现：截图导入已经做了，就别说"还没实现"。

    同时要求把两件事写清楚：文本 AI 与截图识别**分别**同意；截图发出去的是**原图**。
    """
    policy = " ".join(client.get("/api/meta").json()["data_policy"])
    assert "截图识别还没有实现" not in policy
    assert "还没做" not in policy
    assert "单独同意" in policy
    assert "原图" in policy
    # 文本功能仍然不该声称会发送原始 Excel
    assert "原始 Excel 文件不会被发送" in policy


def test_ai_status_reports_not_configured(client, monkeypatch):
    monkeypatch.setattr(config, "TEXT_AI_API_KEY", "", raising=False)
    body = client.get("/api/ai/status").json()
    assert body["text"]["configured"] is False
    assert body["text"]["status_text"] == "未配置模型服务"


def test_save_plan_computes_budget(client):
    saved = client.put("/api/plan", json=plan_payload())
    assert saved.status_code == 200, saved.text
    budget = saved.json()["budget"]
    assert budget["has_plan"] is True
    assert budget["window"] == {"lower": "2025-09-01", "upper": "2025-09-30", "empty": False}
    assert budget["totals"]["available_cents"] == 250000
    assert budget["allocation"]["reserved_cents"] == 90000 + 15000 + 20000 + 10000
    assert budget["allocation"]["free_total_cents"] == 250000 - 135000
    assert budget["allocation"]["free_cents"] == 250000 - 135000
    assert budget["allocation"]["unallocated_cents"] == 250000 - 135000 - 20000

    # 重新读取仍然是同一份计划
    again = client.get("/api/plan").json()
    assert again["budget"]["allocation"]["free_cents"] == 250000 - 135000
    assert len(again["form"]["necessary"]) == 2


def test_plan_rejects_bad_dates(client):
    response = client.put("/api/plan", json=plan_payload(start_date="2025-09-30", end_date="2025-09-01"))
    assert response.status_code == 422
    assert "结束日期" in response.json()["detail"]


def test_plan_rejects_duplicate_necessary_category(client):
    response = client.put(
        "/api/plan",
        json=plan_payload(
            necessary=[
                {"name": "吃饭", "category": "餐饮", "amount_cents": 50000},
                {"name": "外卖", "category": "餐饮", "amount_cents": 40000},
            ]
        ),
    )
    assert response.status_code == 422
    assert "同一个类别" in response.json()["detail"]


def test_plan_rejects_allocation_over_free_amount(client):
    response = client.put(
        "/api/plan",
        json=plan_payload(
            opening_cents=100000,
            necessary=[{"name": "吃饭", "category": "餐饮", "amount_cents": 90000}],
            category_budgets=[{"category": "娱乐社交", "amount_cents": 20000}],
        ),
    )
    assert response.status_code == 400
    assert "超过" in response.json()["detail"]


def test_plan_rejects_duplicate_category_budget(client):
    # 报告问题 5：两条同类别分类预算以前会撞 UNIQUE 约束抛 500
    response = client.put(
        "/api/plan",
        json=plan_payload(
            category_budgets=[
                {"category": "娱乐社交", "amount_cents": 20000},
                {"category": "娱乐社交", "amount_cents": 10000},
            ]
        ),
    )
    assert response.status_code == 422
    assert "合并" in response.json()["detail"]
    # 校验必须发生在写库之前，坏请求不能留下脏数据
    assert client.get("/api/plan").json()["budget"]["has_plan"] is False


def test_plan_still_saves_after_category_has_spending(client):
    # 报告问题 3：这个类别已经花过钱，改预算不该被要求缩减原来的分类预算
    payload = plan_payload(
        opening_cents=200000,
        savings_goal_cents=0,
        buffer_cents=0,
        necessary=[{"name": "吃饭", "category": "餐饮", "amount_cents": 100000}],
        category_budgets=[{"category": "娱乐社交", "amount_cents": 100000}],
    )
    assert client.put("/api/plan", json=payload).status_code == 200
    add_tx(client, amount_cents=10000, category="娱乐社交")

    # 花掉 100 元后，只改「重点控制类别」再保存，应该仍然成功
    again = dict(payload, focus_categories=["娱乐社交"])
    saved = client.put("/api/plan", json=again)
    assert saved.status_code == 200, saved.text
    allocation = saved.json()["budget"]["allocation"]
    assert allocation["free_total_cents"] == 100000
    assert allocation["free_cents"] == 90000

    # 但期初就过度分配（超过 free_total）仍然要被拦下来
    over = dict(payload, category_budgets=[{"category": "娱乐社交", "amount_cents": 120000}])
    assert client.put("/api/plan", json=over).status_code == 400


def test_remaining_mode_deducts_purchase_confirmed_after_snapshot(client):
    # 报告问题 1：先填余额、当天再确认购买，预算要跟着少
    day = "2025-09-20"
    payload = plan_payload(
        mode="remaining",
        start_date=day,
        end_date="2025-09-30",
        baseline_date=day,
        include_baseline_day=False,
        opening_cents=80000,
        savings_goal_cents=0,
        buffer_cents=0,
        necessary=[],
        category_budgets=[],
    )
    assert client.put("/api/plan", json=payload).status_code == 200
    before = client.get("/api/plan").json()["budget"]
    assert before["totals"]["available_cents"] == 80000

    confirmed = client.post(
        "/api/purchases/confirm",
        json=purchase_payload(
            name="耳机",
            price_cents=10000,
            category="娱乐社交",
            purchase_date=day,
            client_request_id=f"purchase-{uuid.uuid4()}",
        ),
    )
    assert confirmed.status_code == 200, confirmed.text
    after = client.get("/api/plan").json()["budget"]
    assert after["totals"]["expense_cents"] == 10000
    assert after["totals"]["available_cents"] == 70000


def test_transaction_is_idempotent(client):
    client.put("/api/plan", json=plan_payload())
    cid = f"tx-{uuid.uuid4()}"
    first = add_tx(client, client_request_id=cid)
    second = add_tx(client, client_request_id=cid)
    assert first.json()["created"] is True
    assert second.json()["created"] is False

    listing = client.get("/api/transactions").json()
    assert listing["total"] == 1
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["spent_cents"] == 3000


def test_delete_transaction_restores_budget(client):
    client.put("/api/plan", json=plan_payload())
    created = add_tx(client, amount_cents=12345).json()["item"]
    assert client.get("/api/plan").json()["budget"]["totals"]["available_cents"] == 250000 - 12345

    deleted = client.delete(f"/api/transactions/{created['id']}")
    assert deleted.status_code == 200
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["available_cents"] == 250000
    assert budget["totals"]["spent_cents"] == 0

    # 再删一次：应明确报"不存在"，而不是静默成功
    assert client.delete(f"/api/transactions/{created['id']}").status_code == 404


def test_transaction_category_can_be_corrected(client):
    client.put("/api/plan", json=plan_payload())
    created = add_tx(client, amount_cents=5000, category="其他").json()["item"]
    patched = client.patch(f"/api/transactions/{created['id']}", json={"category": "餐饮"})
    assert patched.status_code == 200
    assert patched.json()["item"]["category"] == "餐饮"


def purchase_payload(**overrides):
    data = {
        "name": "蓝牙耳机",
        "price_cents": 20000,
        "category": "娱乐社交",
        "purpose": "跑步时听歌",
        "urgency": "medium",
        "has_alternative": False,
        "planned_date": "2025-09-10",
        "purchase_date": "2025-09-10",
        "client_request_id": f"buy-{uuid.uuid4()}",
    }
    data.update(overrides)
    return data


def test_purchase_preview_does_not_write(client):
    client.put("/api/plan", json=plan_payload())
    body = client.post("/api/purchases/preview", json=purchase_payload()).json()
    assert body["analysis"]["verdict"] == "ok"
    assert client.get("/api/transactions").json()["total"] == 0


def test_purchase_confirm_is_idempotent(client):
    client.put("/api/plan", json=plan_payload())
    payload = purchase_payload()
    first = client.post("/api/purchases/confirm", json=payload).json()
    second = client.post("/api/purchases/confirm", json=payload).json()

    assert first["created"] is True
    assert second["created"] is False
    assert client.get("/api/transactions").json()["total"] == 1
    assert len(client.get("/api/purchases").json()["items"]) == 1

    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["spent_cents"] == 20000
    assert budget["categories"][0]["remaining_cents"] == 0


def test_purchase_cancel_restores_statistics(client):
    client.put("/api/plan", json=plan_payload())
    confirmed = client.post("/api/purchases/confirm", json=purchase_payload()).json()
    purchase_id = confirmed["purchase"]["id"]

    cancelled = client.post(f"/api/purchases/{purchase_id}/cancel").json()
    assert cancelled["changed"] is True
    assert client.get("/api/transactions").json()["total"] == 0
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["spent_cents"] == 0
    assert budget["categories"][0]["remaining_cents"] == 20000

    again = client.post(f"/api/purchases/{purchase_id}/cancel").json()
    assert again["changed"] is False


def test_deleting_purchase_transaction_marks_purchase_cancelled(client):
    client.put("/api/plan", json=plan_payload())
    confirmed = client.post("/api/purchases/confirm", json=purchase_payload()).json()
    tx_id = confirmed["transaction"]["id"]

    client.delete(f"/api/transactions/{tx_id}")
    items = client.get("/api/purchases").json()["items"]
    assert items[0]["status"] == "cancelled"


def test_clear_requires_confirm_word(client):
    response = client.post("/api/data/clear", json={"scope": "all", "confirm_text": "清空吧"})
    assert response.status_code == 422
    assert "清空" in response.json()["detail"]


def test_clear_bills_keeps_plan_and_purchase(client):
    client.put("/api/plan", json=plan_payload())
    add_tx(client, amount_cents=1000)
    client.post("/api/purchases/confirm", json=purchase_payload())

    body = client.post("/api/data/clear", json={"scope": "bills", "confirm_text": "清空"}).json()
    assert body["ok"] is True

    listing = client.get("/api/transactions").json()
    sources = [item["source"] for item in listing["items"]]
    assert sources == ["purchase_confirm"]
    assert client.get("/api/plan").json()["budget"]["has_plan"] is True


def test_clear_all_resets_everything(client):
    client.put("/api/plan", json=plan_payload())
    add_tx(client, amount_cents=1000)
    client.post("/api/data/clear", json={"scope": "all", "confirm_text": "清空"})

    assert client.get("/api/transactions").json()["total"] == 0
    assert client.get("/api/plan").json()["budget"]["needs_plan"] is True
    assert client.get("/api/purchases").json()["items"] == []


def test_demo_data_load_and_remove(client):
    loaded = client.post("/api/data/demo")
    assert loaded.status_code == 200, loaded.text

    overview = client.get("/api/overview").json()
    assert overview["has_demo"] is True
    assert overview["totals"]["counted_count"] > 0
    assert "模拟" in overview["completeness_text"]
    assert overview["budget"]["has_plan"] is True

    removed = client.post("/api/data/demo/remove")
    assert removed.status_code == 200
    overview_after = client.get("/api/overview").json()
    assert overview_after["totals"]["counted_count"] == 0
    assert overview_after["budget"]["needs_plan"] is True


def test_demo_refuses_to_overwrite_real_plan(client):
    client.put("/api/plan", json=plan_payload())
    response = client.post("/api/data/demo")
    assert response.status_code == 400
    assert "覆盖" in response.json()["detail"]


def test_overview_excludes_failed_and_transfer(client):
    client.put("/api/plan", json=plan_payload())
    add_tx(client, amount_cents=10000)
    add_tx(client, amount_cents=20000, direction="transfer")
    add_tx(client, amount_cents=30000, status="failed")
    add_tx(client, amount_cents=40000, direction="income")

    overview = client.get("/api/overview").json()
    assert overview["totals"]["expense_cents"] == 10000
    assert overview["totals"]["transfer_cents"] == 20000
    assert overview["totals"]["income_cents"] == 40000
    assert overview["totals"]["failed_count"] == 1
    # 覆盖范围统计的是"全部已确认记录"（含收入与转账），失败记录不计入
    assert overview["coverage"]["counted_count"] == 3
    assert overview["coverage"]["first_date"] == "2025-09-05"
    assert "尚未确认" in overview["completeness_text"]


# ---------------------------------------------------------------- 复测问题 1、2
# 余额口径：基日当天「先记账、后填余额」的旧账不能重复扣；
# 「填余额、再买」的新支出必须扣；只改储蓄/缓冲不能重置快照水位。

DAY = "2025-09-20"


def remaining_plan_payload(**overrides):
    data = plan_payload(
        mode="remaining",
        start_date="2025-09-01",
        end_date="2025-09-30",
        baseline_date=DAY,
        include_baseline_day=False,
        opening_cents=80000,
        savings_goal_cents=0,
        buffer_cents=0,
        necessary=[],
        category_budgets=[],
    )
    data.update(overrides)
    return data


def test_same_day_expense_before_balance_is_not_deducted_again(client):
    # 先记账（快照之前）
    add_tx(client, trade_date=DAY, amount_cents=5000)
    # 再保存余额 800
    assert client.put("/api/plan", json=remaining_plan_payload()).status_code == 200
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["expense_cents"] == 0
    assert budget["totals"]["available_cents"] == 80000


def test_same_day_expense_after_balance_is_deducted(client):
    assert client.put("/api/plan", json=remaining_plan_payload()).status_code == 200
    add_tx(client, trade_date=DAY, amount_cents=10000)
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["expense_cents"] == 10000
    assert budget["totals"]["available_cents"] == 70000


def test_saving_preferences_does_not_reset_snapshot(client):
    assert client.put("/api/plan", json=remaining_plan_payload()).status_code == 200
    add_tx(client, trade_date=DAY, amount_cents=10000)
    assert client.get("/api/plan").json()["budget"]["totals"]["available_cents"] == 70000

    # 只改储蓄目标：快照水位不能重置，已扣的那笔仍算新支出
    assert client.put(
        "/api/plan", json=remaining_plan_payload(savings_goal_cents=5000)
    ).status_code == 200
    after = client.get("/api/plan").json()["budget"]
    assert after["totals"]["available_cents"] == 70000

    # 改期初金额相当于重新填余额：快照水位重置，那笔记录变成"快照之前"
    assert client.put(
        "/api/plan", json=remaining_plan_payload(savings_goal_cents=5000, opening_cents=60000)
    ).status_code == 200
    reset = client.get("/api/plan").json()["budget"]
    assert reset["totals"]["expense_cents"] == 0
    assert reset["totals"]["available_cents"] == 60000


def test_snapshot_excluded_override_can_be_changed(client):
    assert client.put("/api/plan", json=remaining_plan_payload()).status_code == 200
    created = add_tx(client, trade_date=DAY, amount_cents=10000).json()["item"]
    assert client.get("/api/plan").json()["budget"]["totals"]["available_cents"] == 70000

    # 用户判断"这笔其实已经含在余额里"→ 手动排除
    patched = client.patch(f"/api/transactions/{created['id']}", json={"snapshot_excluded": 1})
    assert patched.status_code == 200
    assert client.get("/api/plan").json()["budget"]["totals"]["available_cents"] == 80000

    # 再改回自动 → 重新计入
    client.patch(f"/api/transactions/{created['id']}", json={"snapshot_excluded": None})
    assert client.get("/api/plan").json()["budget"]["totals"]["available_cents"] == 70000


def test_refund_after_later_expense_in_api(client):
    client.put("/api/plan", json=plan_payload(opening_cents=200000, necessary=[], category_budgets=[]))
    add_tx(client, trade_date="2025-09-01", amount_cents=10000)
    add_tx(client, trade_date="2025-09-02", amount_cents=50000, direction="refund")
    add_tx(client, trade_date="2025-09-03", amount_cents=100000)
    budget = client.get("/api/plan").json()["budget"]
    assert budget["totals"]["refund_cents"] == 10000
    assert budget["totals"]["refund_unmatched_cents"] == 40000
    assert budget["totals"]["available_cents"] == 100000
