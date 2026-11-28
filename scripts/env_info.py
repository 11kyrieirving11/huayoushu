r"""打印当前运行环境（不动任何数据）。

用法（项目根目录）：

    backend\\.venv\\Scripts\\python.exe scripts\\env_info.py
    $env:HUAYOUSHU_ENV='trial'; backend\\.venv\\Scripts\\python.exe scripts\\env_info.py

它会告诉你：现在是什么环境、连的是哪个数据库、上传与备份目录在哪、配置有没有问题。
这些信息和后端启动时打印的是同一套。
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config  # noqa: E402


def main() -> int:
    print(config.describe())
    print()
    print(f"数据库路径来源：{config.DB_PATH_SOURCE}")
    print(f"数据库文件存在：{'是' if config.DB_PATH.exists() else '否（第一次启动时会自动新建空库）'}")
    if config.DB_PATH.exists():
        print(f"数据库大小：{config.DB_PATH.stat().st_size} 字节")
    print(f"上传目录来源：{config.UPLOAD_DIR_SOURCE}")
    print(f"备份目录来源：{config.BACKUP_DIR_SOURCE}")
    print()

    try:
        warnings = config.validate_paths()
    except config.ConfigError as exc:
        print("[配置错误] 程序不会启动：")
        print(f"  {exc}")
        return 1

    if warnings:
        print("提示：")
        for message in warnings:
            print(f"  - {message}")
    else:
        print("配置检查通过，没有需要注意的地方。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
