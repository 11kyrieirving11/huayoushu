r"""命令行备份工具（阶段 0）。

用法（在项目根目录 <项目目录> 下执行）：

    backend\\.venv\\Scripts\\python.exe scripts\\backup_db.py --env trial
    backend\\.venv\\Scripts\\python.exe scripts\\backup_db.py --env development
    backend\\.venv\\Scripts\\python.exe scripts\\backup_db.py --list --env trial

规则：
- 备份文件名带环境和时间戳，**不覆盖**已有备份（同名自动加 -2）。
- 备份后做 SQLite 完整性检查，不通过就算失败。
- 失败时退出码是 1，不会打印"备份成功"。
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
    parser = argparse.ArgumentParser(description="花有数：备份数据库")
    parser.add_argument("--env", choices=["development", "test", "trial"], help="要备份哪个环境（默认取 HUAYOUSHU_ENV）")
    parser.add_argument("--db", help="直接指定数据库文件（可选）")
    parser.add_argument("--backup-dir", help="直接指定备份目录（可选）")
    parser.add_argument("--list", action="store_true", help="只列出已有备份，不做新备份")
    args = parser.parse_args(argv)

    _bootstrap(args.env)
    from app import config  # noqa: PLC0415 - 必须在设置环境变量之后导入
    from app.services import dbadmin  # noqa: PLC0415

    try:
        # 这里不校验"配置里的默认库"：真正要动的是 --db 指定的目标，
        # 它已经在 dbadmin.resolve_paths 里按实际路径校验过了。
        config.ensure_dirs()
    except (config.ConfigError, OSError) as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 1

    try:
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

        result = dbadmin.backup_database(env=env_name, db_path=args.db, backup_dir=args.backup_dir)
    except dbadmin.BackupError as exc:
        print(f"[备份失败] {exc}", file=sys.stderr)
        return 1

    print("备份成功。")
    print(f"  环境：{result['env']}")
    print(f"  来源：{result['source']}")
    print(f"  文件：{result['path']}")
    print(f"  大小：{result['size_bytes']} 字节")
    print(f"  完整性检查：{result['integrity']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
