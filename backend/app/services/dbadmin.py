"""数据库备份、恢复与完整性检查。

设计原则（阶段 0）：
1. 备份用 sqlite3 自带的 backup API，而不是直接复制文件——正在写的库直接 copy 可能拿到半个事务。
2. 备份文件名带环境与时间戳，**绝不覆盖**已有备份。
3. 恢复前先给当前库做一份 `before-restore` 备份；恢复后跑迁移与完整性检查；
   任何一步失败都把原库放回去，并明确报告"已回滚"。
4. 路径保护按**规范化后的实际路径**判断，而不是只看 `--env`：
   非 development 环境指向 data/huayoushu.db（个人正式库）时一律拒绝，
   加 --confirm-production 也绕不过；只有 development + 显式确认才能动正式库。
5. 校验发生在建目录、备份、写暂存文件之前，被拒绝时目标文件不会被创建或改动。

这里不碰 bill 内容：只处理文件与本机 SQLite。
"""

from __future__ import annotations

import os
import shutil
import time
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import config, db

BACKUP_SUFFIX = ".db"
DEFAULT_LABEL = "backup"


class BackupError(RuntimeError):
    """备份/恢复过程中的可预期错误（给用户看的中文提示）。"""


def _timestamp(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y%m%d_%H%M%S")


def _unique_path(path: Path) -> Path:
    """同名就加 -2、-3……绝不覆盖已有备份。"""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(2, 1000):
        candidate = path.with_name(f"{stem}-{index}{suffix}")
        if not candidate.exists():
            return candidate
    raise BackupError(f"备份文件名冲突太多次：{path}")


def resolve_paths(
    env: str | None = None,
    *,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    purpose: str = "操作",
    allow_production: bool = True,
) -> dict[str, Any]:
    """算出这次操作要用哪套路径，并**先校验真正要用的数据库路径**。

    这里不能只看 --env 名字：`--db` 可以指向任何地方，所以必须拿规范化后的
    实际路径去问 config.check_db_path()。校验不过就抛错，绝不退回默认库。
    """
    env_name = (env or config.ENV).strip().lower()
    if env_name not in config.ENV_NAMES:
        raise BackupError(f"环境名只能是 {' / '.join(config.ENV_NAMES)}，当前是「{env_name}」。")

    candidate = db_path if db_path else config.DB_PATH
    try:
        checked = config.check_db_path(
            candidate,
            env=env_name,
            purpose=purpose,
            allow_production=allow_production,
        )
    except config.ConfigError as exc:
        raise BackupError(str(exc)) from exc

    resolved_backup = config.resolve_target(backup_dir, config.BACKUP_DIR) if backup_dir else config.BACKUP_DIR
    return {
        "env": env_name,
        "db_path": Path(checked["path"]),
        "db_kind": checked["kind"],
        "db_kind_label": checked["kind_label"],
        "backup_dir": resolved_backup,
    }



def integrity_check(db_path: Path) -> tuple[bool, str]:
    """SQLite 自带完整性检查。返回 (是否正常, 说明)。"""
    if not Path(db_path).exists():
        return False, "文件不存在"
    try:
        conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as exc:  # pragma: no cover - 极少见
        return False, f"打不开：{exc}"
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        result = str(row[0]) if row else "unknown"
        return result.lower() == "ok", result
    except sqlite3.Error as exc:
        return False, f"检查失败：{exc}"
    finally:
        conn.close()


def _atomic_replace(source: Path, destination: Path, attempts: int = 6) -> None:
    """把 source 换成 destination。

    Windows 上 os.replace 偶尔会因为文件被杀毒/索引短暂占用而报"拒绝访问"，
    所以这里重试几次；仍然不行就把旧文件挪到 .old 再换，失败了再挪回来。
    """
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:  # Windows 上更常见的是 PermissionError(WinError 5)
            last_error = exc
            time.sleep(0.05 * (attempt + 1))

    old = destination.with_name(destination.name + ".old")
    if destination.exists():
        for attempt in range(attempts):
            try:
                os.replace(destination, old)
                break
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        else:
            raise last_error or BackupError(f"替换数据库文件失败：{destination}")
    try:
        os.replace(source, destination)
    except OSError:
        if old.exists():
            os.replace(old, destination)
        raise
    old.unlink(missing_ok=True)


def backup_database(
    *,
    env: str | None = None,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    label: str = DEFAULT_LABEL,
    now: datetime | None = None,
) -> dict[str, Any]:
    """给当前数据库做一份备份。失败抛 BackupError，绝不谎报成功。

    注意：来源路径也要过环境校验——试用环境不能把个人正式库的内容
    以"试用备份"的名义复制进 backups/trial/。
    """
    target = resolve_paths(env, db_path=db_path, backup_dir=backup_dir, purpose="备份数据库")
    source = target["db_path"]
    folder = target["backup_dir"]

    if not source.exists():
        raise BackupError(f"数据库不存在，没法备份：{source}")
    if source.stat().st_size == 0:
        raise BackupError(f"数据库文件是空的（0 字节），看起来不正常：{source}")

    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(f"备份目录建不出来：{folder}（{exc}）") from exc

    name = f"huayoushu_{target['env']}_{_timestamp(now)}{'' if label in ('', DEFAULT_LABEL) else '_' + label}{BACKUP_SUFFIX}"
    destination = _unique_path(folder / name)

    try:
        # 注意：sqlite3.Connection 的 with 只负责提交/回滚，不负责关连接。
        # 不显式 close 的话，Windows 上文件一直被占用，后面 os.replace 会报"拒绝访问"。
        src_conn = sqlite3.connect(str(source), timeout=15)
        try:
            dst_conn = sqlite3.connect(str(destination))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
    except sqlite3.Error as exc:
        # 半成品不要留在备份目录里，否则以后会误以为备份是好的
        if destination.exists():
            destination.unlink(missing_ok=True)
        raise BackupError(f"备份失败：{exc}") from exc

    if not destination.exists() or destination.stat().st_size == 0:
        raise BackupError(f"备份文件没写成功：{destination}")
    ok, detail = integrity_check(destination)
    if not ok:
        raise BackupError(f"备份文件完整性检查没通过（{detail}），这份备份不能用：{destination}")

    return {
        "ok": True,
        "env": target["env"],
        "source": str(source),
        "path": str(destination),
        "size_bytes": destination.stat().st_size,
        "integrity": detail,
    }


def list_backups(
    *,
    env: str | None = None,
    backup_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """列出某个环境的备份，最新的在前。

    这里只读目录、不碰数据库文件，所以不需要（也不应该）通过数据库路径校验——
    否则在 test 环境下列 trial 的备份会被误拦。
    """
    env_name = (env or config.ENV).strip().lower()
    if env_name not in config.ENV_NAMES:
        raise BackupError(f"环境名只能是 {' / '.join(config.ENV_NAMES)}，当前是「{env_name}」。")
    folder = config.resolve_target(backup_dir, config.BACKUP_DIR) if backup_dir else config.BACKUP_DIR
    if not folder.exists():
        return []
    prefix = f"huayoushu_{env_name}_"
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob(f"{prefix}*{BACKUP_SUFFIX}")):
        stat = path.stat()
        ok, detail = integrity_check(path)
        items.append(
            {
                "path": str(path),
                "name": path.name,
                "size_bytes": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "integrity_ok": ok,
                "integrity": detail,
            }
        )
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items


def restore_database(
    *,
    env: str | None = None,
    backup_file: str | Path,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    confirm_production: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """把备份恢复回去。先给当前库做 before-restore 备份，失败就回滚。"""
    # 先校验"实际要写入的那个路径"，再做任何备份、建目录、写暂存文件。
    # 非 development 环境指向正式库时，check_db_path 会直接拒绝（confirm 也绕不过）。
    target = resolve_paths(
        env,
        db_path=db_path,
        backup_dir=backup_dir,
        purpose="恢复数据库",
        allow_production=True,
    )
    source = Path(backup_file)
    destination = target["db_path"]

    if target["db_kind"] == "production":
        if target["env"] != "development":
            # 双保险：check_db_path 已经拦过，这里再拦一次，避免以后改坏
            raise BackupError(
                f"恢复被拒绝：目标是个人正式库 {destination}，但当前环境是「{target['env']}」。"
                "只有 development 环境可以恢复正式库。"
            )
        if not confirm_production:
            raise BackupError(
                "恢复目标是个人正式库（development）。"
                "确实要覆盖的话，请在命令后加上 --confirm-production，程序会先自动备份当前库。"
            )

    if not source.exists():
        raise BackupError(f"找不到这个备份文件：{source}")
    if source.suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
        raise BackupError(f"这不像一个数据库文件：{source}")
    ok, detail = integrity_check(source)
    if not ok:
        raise BackupError(f"备份文件本身完整性检查没通过（{detail}），不敢拿它覆盖现有数据。")

    pre_backup = None
    if destination.exists() and destination.stat().st_size > 0:
        # 演练库（tmp 下）的 before-restore 备份就放在它旁边，
        # 免得把一次演练的产物塞进 backups/trial，看上去像正式备份。
        pre_backup_dir = (
            destination.parent / "_backups" if target["db_kind"] == "rehearsal" else target["backup_dir"]
        )
        pre_backup = backup_database(
            env=target["env"],
            db_path=destination,
            backup_dir=pre_backup_dir,
            label="before-restore",
            now=now,
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.with_name(destination.name + ".restoring")
    try:
        shutil.copy2(source, staging)
        _atomic_replace(staging, destination)
    except OSError as exc:
        staging.unlink(missing_ok=True)
        raise BackupError(f"写入恢复文件失败：{exc}。原数据库没有被删除。") from exc

    try:
        db.init_db(destination)
    except Exception as exc:  # noqa: BLE001 - 迁移失败要把原库放回去
        rollback_note = "没有可回滚的备份"
        if pre_backup:
            try:
                shutil.copy2(pre_backup["path"], destination)
                rollback_note = f"已用 {pre_backup['path']} 回滚"
            except OSError as rollback_exc:  # pragma: no cover
                rollback_note = f"回滚失败：{rollback_exc}（备份仍在 {pre_backup['path']}）"
        raise BackupError(f"恢复后执行迁移失败：{exc}。{rollback_note}。") from exc

    ok, detail = integrity_check(destination)
    if not ok:
        rollback_note = "没有可回滚的备份"
        if pre_backup:
            shutil.copy2(pre_backup["path"], destination)
            rollback_note = f"已用 {pre_backup['path']} 回滚"
        raise BackupError(f"恢复后的数据库完整性检查没通过（{detail}），{rollback_note}。")

    return {
        "ok": True,
        "env": target["env"],
        "restored_from": str(source),
        "db_path": str(destination),
        "size_bytes": destination.stat().st_size,
        "integrity": detail,
        "pre_backup": pre_backup["path"] if pre_backup else None,
        "message": "恢复完成，数据库可以正常使用。",
    }
