r"""命令行恢复工具（阶段 0）。

用法（在项目根目录执行）：

    # 1) 看有哪些备份
    backend\\.venv\\Scripts\\python.exe scripts\\restore_db.py --list --env trial

    # 2) 恢复到试用环境（恢复前会自动给当前库做一份 before-restore 备份）
    backend\\.venv\\Scripts\\python.exe scripts\\restore_db.py --env trial --input <备份文件>

    # 3) 确实要恢复个人正式库，必须加 --confirm-production
    backend\\.venv\\Scripts\\python.exe scripts\\restore_db.py --env development --input <备份文件> --confirm-production

规则：
- 默认只允许恢复 test / trial；动 development 必须显式确认。
- 恢复前自动备份当前库；恢复失败会用这份备份回滚，并报告回滚结果。
- 恢复后跑迁移 + SQLite 完整性检查，都通过才算成功。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"


def _bootstrap(env: str | None) -> None:
    if env:
        os.environ["HUAYOUSHU_ENV"] = env
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="花有数：从备份恢复数据库")
    parser.add_argument("--env", choices=["development", "test", "trial"], help="恢复到哪个环境（默认取 HUAYOUSHU_ENV）")
    parser.add_argument("--input", help="备份文件路径")
    parser.add_argument("--list", action="store_true", help="只列出该环境的备份")
    parser.add_argument("--db", help="直接指定目标数据库文件（可选）")
    parser.add_argument("--backup-dir", help="直接指定备份目录（可选）")
    parser.add_argument(
        "--confirm-production",
        action="store_true",
        help="允许恢复到 development（个人正式库）。不加这个参数时程序会拒绝",
    )
    args = parser.parse_args(argv)

    _bootstrap(args.env)
    from app import config  # noqa: PLC0415
    from app.services import dbadmin  # noqa: PLC0415

    try:
        # 这里不校验"配置里的默认库"：真正要动的是 --db 指定的目标，
        # 它已经在 dbadmin.resolve_paths 里按实际路径校验过了。
        config.ensure_dirs()
    except (config.ConfigError, OSError) as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 1

    env_name = args.env or config.ENV
    if args.list:
        items = dbadmin.list_backups(env=env_name, backup_dir=args.backup_dir)
        if not items:
            print(f"（{env_name} 环境还没有任何备份：{config.BACKUP_DIR}）")
            return 0
        print(f"{env_name} 环境的备份（最新在前）：")
        for item in items:
            flag = "OK" if item["integrity_ok"] else "损坏"
            print(f"  {item['mtime']}  {item['size_bytes']:>9} 字节  [{flag}]  {item['path']}")
        return 0

    if not args.input:
        print("[恢复失败] 请用 --input 指定备份文件；先用 --list 看有哪些。", file=sys.stderr)
        return 1

    try:
        result = dbadmin.restore_database(
            env=env_name,
            backup_file=args.input,
            db_path=args.db,
            backup_dir=args.backup_dir,
            confirm_production=args.confirm_production,
        )
    except dbadmin.BackupError as exc:
        print(f"[恢复失败] {exc}", file=sys.stderr)
        return 1

    print("恢复成功。")
    print(f"  环境：{result['env']}")
    print(f"  来源备份：{result['restored_from']}")
    print(f"  当前数据库：{result['db_path']}")
    print(f"  大小：{result['size_bytes']} 字节")
    print(f"  完整性检查：{result['integrity']}")
    if result["pre_backup"]:
        print(f"  恢复前的旧库已另存为：{result['pre_backup']}")
        print("  （如果发现恢复错了，用它再恢复回去即可）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
