"""阶段 2C：确定性分类规则（只用商品/商户原文，不因为平台名就猜分类）。"""

from __future__ import annotations

from app.services import category_rules as rules


def test_platform_name_alone_does_not_decide_category():
    # 「美团」只是下单平台，不说明买了什么
    result = rules.suggest_category(["美团", "美团点评"])
    assert result["category"] == "其他"
    assert result["source"] == "default"


def test_store_name_still_counts_as_evidence():
    result = rules.suggest_category(["美团", "第三食堂二楼"])
    assert result["category"] == "餐饮"
    assert result["source"] == "rule"
    assert "食堂" in result["reason"]


def test_public_transport_is_transport():
    result = rules.suggest_category(["绍兴市公共交通集团有限公司", ""])
    assert result["category"] == "交通"


def test_platform_alias_wins_over_keywords():
    result = rules.suggest_category(
        ["食堂"], platform_category="餐饮美食", platform_alias="餐饮"
    )
    assert result["category"] == "餐饮"
    assert result["source"] == "platform"
    assert "平台分类" in result["reason"]


def test_platform_alias_to_other_falls_back_to_rules():
    result = rules.suggest_category(
        ["第三食堂"], platform_category="生活服务", platform_alias="其他"
    )
    assert result["category"] == "餐饮"
    assert result["source"] == "rule"


def test_order_numbers_are_cleaned_before_matching():
    text = "2026102522001499901400000001 食堂"
    cleaned = rules.clean_text(text)
    assert "2026102522001499901400000001" not in cleaned
    assert "食堂" in cleaned


def test_empty_input_is_default_other_with_explanation():
    result = rules.suggest_category(["", ""])
    assert result["category"] == "其他"
    assert result["source"] == "default"
    assert result["reason"]


def test_every_rule_targets_a_known_category():
    from app.categories import CATEGORIES

    known = set(CATEGORIES)
    for category, keywords in rules.RULES:
        assert category in known
        assert keywords


def test_category_sources_have_chinese_labels():
    assert rules.CATEGORY_SOURCES["user"] == "你手动选的"
    assert rules.CATEGORY_SOURCES["platform"] == "平台分类转换"
    assert rules.CATEGORY_SOURCES["rule"] == "关键词规则"
    assert rules.CATEGORY_SOURCES["default"].startswith("没认出来")
