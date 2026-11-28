"""Per-user switches for including income and transfers in consumption reports."""

from __future__ import annotations

from typing import Any

from .. import db

_DEFAULTS = {"include_income": False, "include_transfer": False}
_KEY_PREFIX = "consumption."


def get(conn, user_id: int | None) -> dict[str, bool]:
    values: dict[str, Any] = {}
    if user_id is None:
        rows = db.fetch_all(
            conn,
            "SELECT key, value FROM app_settings WHERE key LIKE ?",
            (f"{_KEY_PREFIX}%",),
        )
    else:
        rows = db.fetch_all(
            conn,
            "SELECT key, value FROM user_settings WHERE user_id = ? AND key LIKE ?",
            (user_id, f"{_KEY_PREFIX}%"),
        )
    values = {row["key"][len(_KEY_PREFIX):]: row["value"] == "1" for row in rows}
    return {key: values.get(key, default) for key, default in _DEFAULTS.items()}


def save(conn, user_id: int | None, preferences: dict[str, bool]) -> dict[str, bool]:
    timestamp = db.now_iso()
    for key, value in preferences.items():
        setting_key = f"{_KEY_PREFIX}{key}"
        setting_value = "1" if value else "0"
        if user_id is None:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (setting_key, setting_value),
            )
        else:
            conn.execute(
                "INSERT INTO user_settings (user_id, key, value, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (user_id, setting_key, setting_value, timestamp),
            )
    return get(conn, user_id)
