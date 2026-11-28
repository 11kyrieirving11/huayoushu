r"""一次性初始化：创建第一个管理员账号。

为什么要单独一个命令：
    项目关闭了公开注册。第一个管理员没有任何人可以邀请，所以必须由运行服务的人
    在这台电脑上用命令行创建。密码不写死在代码里、不从命令行参数传（避免留在历史里），
    只能用交互输入。

用法（在项目根目录，PowerShell）：

    # 试用环境（默认，库在 data\trial\）
    .\scripts\make_admin.ps1

    # 或者直接用 python，指定环境
    .\backend\.venv\Scripts\python.exe scripts\make_admin.py --env trial
    .\backend\.venv\Scripts\python.exe scripts\make_admin.py --env development

规则：
    - 用户名 2–32 位，只允许字母、数字、下划线和短横线。
    - 密码至少 8 位，输入两次要一致。
    - 已经存在管理员时默认拒绝（避免手滑又建一个），确实需要再加用 `--allow-existing`。
    - 全程不打印密码；日志里只有账号名。

退出码：0 成功；1 失败（参数不对、已存在管理员、写入出错）。
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _fail(message: str) -> int:
    print(f"[创建失败] {message}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="创建第一个管理员账号（一次性初始化）")
    parser.add_argument("--env", choices=("development", "test", "trial"), help="环境；不填用 HUAYOUSHU_ENV 或 development")
    parser.add_argument("--username", help="账号名；不填会提示输入")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="从标准输入读一行密码（给自动化用；不写命令行历史、不回显）",
    )
    parser.add_argument("--allow-existing", action="store_true", help="已经存在管理员时仍然继续创建")
    args = parser.parse_args(argv)

    if args.env:
        import os

        os.environ["HUAYOUSHU_ENV"] = args.env

    from app import db
    from app.services import auth

    try:
        config_warnings = db.config.validate_paths()
    except db.config.ConfigError as exc:  # 配置不安全就不要往下走
        return _fail(str(exc))

    for warning in config_warnings:
        print(f"[注意] {warning}")

    print(f"环境：{db.config.ENV}（{db.config.ENV_LABELS.get(db.config.ENV, '')}）")
    print(f"数据库：{db.config.DB_PATH}")

    db.init_db()

    username = (args.username or input("管理员账号名（2–32 位字母数字_-）：")).strip()
    if not username:
        return _fail("账号名不能为空")

    password = getpass.getpass("设置密码（至少 8 位）：") if not args.password_stdin else sys.stdin.readline().rstrip("\n")
    if args.password_stdin:
        again = password
    else:
        again = getpass.getpass("再输一次：")
    if password != again:
        return _fail("两次输入的密码不一样")

    with db.connect() as conn:
        admin_count = conn.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'").fetchone()["n"]
        if admin_count and not args.allow_existing:
            return _fail(
                f"这个库里已经有 {admin_count} 个管理员了。"
                "请用那个账号登录后在页面上发邀请码；确实要再加一个管理员，加 --allow-existing 参数。"
            )
        if auth.get_user_by_name(conn, username):
            return _fail(f"账号「{username}」已经存在，换一个名字")
        try:
            user = auth.create_user(conn, username=username, password=password, role="admin")
        except auth.AuthError as exc:
            return _fail(str(exc))

    print("[创建成功] 管理员账号：", user["username"])
    print("下一步：")
    print("  1) 启动服务（.\\start.ps1），打开 http://127.0.0.1:8000/login")
    print("  2) 用这个账号登录，进「邀请码管理」发邀请码给组员")
    print("  3) 邀请码明文只显示一次，记得当场复制")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
