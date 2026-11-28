r"""初始化数据库（阶段 0）。

用法（项目根目录）：

    # 建一个空的试用库（data/trial/huayoushu_trial.db）
    $env:HUAYOUSHU_ENV='trial'; backend\.venv\Scripts\python.exe scripts\init_db.py

    # 只建表、不做别的（已经存在的库会先自动备份，再跑迁移）
    backend\.venv\Scripts\python.exe scripts\init_db.py --env trial

规则：
- 不会删除任何数据库；已存在的库只会"补表、补列"（迁移是幂等的）。
- 已存在的库如果非空，先自动备份一份，再跑迁移。
- 不会从正式库复制任何账单。
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"


def _bootstrap(env: str | None) -> None:
    if env:
        os.environ["HUAYOUSHU_ENV"] = env
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))


def _counts(db_path: Path) -> dict[str, int]:
    result: dict[str, int] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return result
    try:
        for table in ("transactions", "plans", "purchases"):
            try:
                result[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                result[table] = 0
    finally:
        conn.close()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="花有数：初始化某个环境的数据库")
    parser.add_argument("--env", choices=["development", "test", "trial"], help="初始化哪个环境（默认取 HUAYOUSHU_ENV）")
    parser.add_argument("--db", help="直接指定数据库文件（可选）")
    args = parser.parse_args(argv)

    _bootstrap(args.env)
    from app import config, db  # noqa: PLC0415
    from app.services import dbadmin  # noqa: PLC0415

    try:
        # 先校验"真正要迁移的那个路径"（--db 优先），再让 validate_paths 去建目录。
        # 顺序很重要：被拒绝时不应该先创建目录、备份或迁移任何东西。
        # 环境取 --env 优先：这样同一进程里也能按命令行声明的环境做校验，
        # 而不是只认 import 时读到的 HUAYOUSHU_ENV。
        env_name = args.env or config.ENV
        checked = config.check_db_path(
            args.db or config.DB_PATH,
            env=env_name,
            purpose="初始化数据库",
            allow_production=(env_name == "development"),
        )
    except config.ConfigError as exc:
        print(f"[初始化失败] {exc}", file=sys.stderr)
        return 1
    db_path = Path(checked["path"])

    # 注意：这里不能调 config.validate_paths()——它校验的是"配置里的默认库"，
    # 而本次操作的真实目标是上面那个 db_path（可能来自 --db）。
    # 校验已经做完，现在只建这个目标需要的目录。
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        config.ensure_dirs()
    except OSError as exc:
        print(f"[初始化失败] 目录建不出来：{exc}", file=sys.stderr)
        return 1

    existed = db_path.exists() and db_path.stat().st_size > 0

    if existed:
        before = _counts(db_path)
        print(f"数据库已存在：{db_path}（{db_path.stat().st_size} 字节，账单 {before.get('transactions', 0)} 笔）")
        try:
            made = dbadmin.backup_database(db_path=db_path)
            print(f"迁移前已自动备份：{made['path']}")
        except dbadmin.BackupError as exc:
            print(f"[初始化失败] 备份没做成，为了不冒险改数据，先停下：{exc}", file=sys.stderr)
            return 1
    else:
        print(f"要新建的数据库：{db_path}（现在还不存在）")

    try:
        db.init_db(db_path)
    except Exception as exc:  # noqa: BLE001
        print(f"[初始化失败] {exc}", file=sys.stderr)
        print("原数据库文件没有被删除；如果是刚建的，可以直接删掉重来。", file=sys.stderr)
        return 1

    ok, detail = dbadmin.integrity_check(db_path)
    after = _counts(db_path)
    print("初始化完成。")
    print(f"  环境：{config.ENV}")
    print(f"  数据库：{db_path}")
    print(f"  大小：{db_path.stat().st_size} 字节")
    print(f"  完整性检查：{detail}")
    print(f"  账单 {after.get('transactions', 0)} 笔 / 预算计划 {after.get('plans', 0)} 份 / 购买记录 {after.get('purchases', 0)} 条")
    if not ok:
        print("[警告] 完整性检查没通过，请勿使用这个库。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
