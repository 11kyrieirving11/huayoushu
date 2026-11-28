"""Tailscale 访问条件检查（只读，不会改任何配置）。

为什么要单独一个脚本：Tailscale 的报错经常是"没装 / 没开 / 没登录 / 没配 Serve"
混在一起，学生看不出差别。这里把四种情况拆开，用不同退出码告诉调用方下一步该做什么。

退出码
    0   一切就绪：已安装、在运行、已登录、有地址、Serve 已指向本机端口、没有 Funnel
    10  没装 tailscale 命令
    11  装了但 Tailscale 服务没在运行
    12  在运行但没登录（或登录已过期）
    13  登录了但没拿到 Tailscale 地址
    14  有地址，但 Serve 还没把端口转发出来
    15  检测到 Funnel 或公网暴露风险（必须关掉）
    16  应用本身没在监听（本地服务没启动）

安全约定
    * 只读：不执行 login / up / serve / funnel 这类会改配置的命令。
    * 不打印认证密钥、OAuth 密钥、节点私钥、账号邮箱、完整设备清单。
    * 不打印数据库、上传、备份目录等本机绝对路径。
    * 不加任何参数也能跑；`--json` 只输出下面这些字段本身。

用法
    py -3.12 scripts/tailscale_check.py
    py -3.12 scripts/tailscale_check.py --port 8000 --json
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
from typing import Any, Callable

OK = 0
NOT_INSTALLED = 10
NOT_RUNNING = 11
NOT_LOGGED_IN = 12
NO_ADDRESS = 13
SERVE_MISSING = 14
FUNNEL_RISK = 15
APP_DOWN = 16

EXIT_LABELS = {
    OK: "可用",
    NOT_INSTALLED: "未安装 Tailscale",
    NOT_RUNNING: "Tailscale 没在运行",
    NOT_LOGGED_IN: "Tailscale 还没登录",
    NO_ADDRESS: "没有拿到 Tailscale 地址",
    SERVE_MISSING: "Serve 还没配置",
    FUNNEL_RISK: "检测到公网暴露风险（Funnel）",
    APP_DOWN: "应用端口没在监听",
}

INSTALL_HINT = (
    "没找到 tailscale 命令。请到 https://tailscale.com/download 下载 Windows 版安装，"
    "装完在托盘图标里登录你自己的账号（不要用小号或共享账号）。\n"
    "不想装也可以：本机 development 模式照常使用，只是别的设备连不上。"
)


class CommandResult:
    def __init__(self, code: int, out: str, err: str = "") -> None:
        self.code = code
        self.out = out
        self.err = err

    @property
    def ok(self) -> bool:
        return self.code == 0


Runner = Callable[[list[str]], CommandResult]


def run_command(cmd: list[str], timeout: float = 12.0) -> CommandResult:
    try:
        proc = subprocess.run(  # noqa: S603 - 固定参数、无 shell
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return CommandResult(proc.returncode, proc.stdout or "", proc.stderr or "")
    except FileNotFoundError:
        return CommandResult(127, "", "not found")
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", "timeout")
    except OSError as exc:  # pragma: no cover - 权限等极端情况
        return CommandResult(1, "", str(exc))


def _load_json(result: CommandResult) -> dict[str, Any] | None:
    if not result.ok or not result.out.strip():
        return None
    try:
        data = json.loads(result.out)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _tailscale_ips(status: dict[str, Any]) -> list[str]:
    self_info = status.get("Self")
    if not isinstance(self_info, dict):
        return []
    ips = self_info.get("TailscaleIPs")
    if not isinstance(ips, list):
        return []
    return [str(ip) for ip in ips if isinstance(ip, str) and ip.strip()]


def _dns_name(status: dict[str, Any]) -> str:
    self_info = status.get("Self")
    if not isinstance(self_info, dict):
        return ""
    name = self_info.get("DNSName")
    return str(name).rstrip(".") if isinstance(name, str) else ""


def _serve_mentions_port(serve: dict[str, Any], port: int) -> bool:
    """`tailscale serve status --json` 的结构随版本变化，这里按"整段 JSON 里有没有
    这个端口的转发目标"来判断，并且要求目标指向本机回环。"""
    text = json.dumps(serve, ensure_ascii=False)
    markers = (f"127.0.0.1:{port}", f"localhost:{port}", f"http://127.0.0.1:{port}")
    return any(marker in text for marker in markers)


def _funnel_exposed(funnel: dict[str, Any]) -> bool:
    """任何非空的 Funnel 配置都算公网暴露。"""
    if not funnel:
        return False
    allow = funnel.get("AllowFunnel")
    if isinstance(allow, dict) and any(bool(v) for v in allow.values()):
        return True
    if allow is True:
        return True
    # 有的版本把映射直接写在 TCP/Web 下；有内容就当暴露，宁可报错让人确认。
    for key in ("TCP", "Web", "Services"):
        value = funnel.get(key)
        if isinstance(value, dict) and value:
            return True
        if isinstance(value, list) and value:
            return True
    return False


def port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.6) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def check(
    *,
    port: int = 8000,
    command: str | None = None,
    runner: Runner = run_command,
    port_probe: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    """跑完所有检查，返回结构化结果（不含密钥、不含本机路径）。"""
    probe = port_probe or port_listening
    exe = command or shutil.which("tailscale") or shutil.which("tailscale.exe")

    result: dict[str, Any] = {
        "status": "unknown",
        "code": OK,
        "label": EXIT_LABELS[OK],
        "installed": bool(exe),
        "running": False,
        "logged_in": False,
        "addresses": [],
        "dns_name": "",
        "serve_ready": False,
        "funnel_enabled": False,
        "app_port": port,
        "app_listening": False,
        "next_steps": [],
    }

    if not probe(port):
        result["app_listening"] = False
    else:
        result["app_listening"] = True

    if not exe:
        result.update(
            status="not_installed",
            code=NOT_INSTALLED,
            label=EXIT_LABELS[NOT_INSTALLED],
            next_steps=[INSTALL_HINT],
        )
        return result

    status_json = _load_json(runner([exe, "status", "--json"]))
    if status_json is None:
        result.update(
            status="not_running",
            code=NOT_RUNNING,
            label=EXIT_LABELS[NOT_RUNNING],
            next_steps=[
                "Tailscale 装了但没在运行。请从开始菜单打开 Tailscale（或重启电脑），"
                "等托盘图标变成已连接再跑一次这个检查。",
            ],
        )
        return result

    backend_state = str(status_json.get("BackendState") or "")
    result["running"] = backend_state == "Running"
    addresses = _tailscale_ips(status_json)
    result["addresses"] = addresses
    result["dns_name"] = _dns_name(status_json)
    result["logged_in"] = bool(addresses) and backend_state in ("Running", "Starting")

    if backend_state in ("NeedsLogin", "NeedsMachineAuth", "Stopped") or not addresses:
        label = EXIT_LABELS[NOT_LOGGED_IN] if backend_state != "Running" else EXIT_LABELS[NO_ADDRESS]
        code = NOT_LOGGED_IN if backend_state != "Running" else NO_ADDRESS
        result.update(
            status="not_logged_in",
            code=code,
            label=label,
            next_steps=[
                "Tailscale 在运行但没登录（或登录过期了）。请点托盘图标 → Log in，"
                "用你自己的账号登录；登录成功后这个检查会显示你的 Tailscale 地址。",
            ],
        )
        return result

    serve_json = _load_json(runner([exe, "serve", "status", "--json"]))
    serve_ready = bool(serve_json) and _serve_mentions_port(serve_json, port)
    result["serve_ready"] = serve_ready

    funnel_json = _load_json(runner([exe, "funnel", "status", "--json"]))
    funnel_on = _funnel_exposed(funnel_json or {})
    result["funnel_enabled"] = funnel_on

    if funnel_on:
        result.update(
            status="funnel_risk",
            code=FUNNEL_RISK,
            label=EXIT_LABELS[FUNNEL_RISK],
            next_steps=[
                "检测到 Funnel（公网访问）已开启。请立刻关掉：",
                "  tailscale funnel reset",
                "本项目**不需要** Funnel：私人网络试用只用 Serve，公网部署是另一个阶段的事。",
            ],
        )
        return result

    if not result["app_listening"]:
        result.update(
            status="app_down",
            code=APP_DOWN,
            label=EXIT_LABELS[APP_DOWN],
            next_steps=[
                f"本机 {port} 端口没人监听：应用没启动。先启动服务（trial 环境），再跑这个检查。",
            ],
        )
        return result

    if not serve_ready:
        hostname = result["dns_name"] or "<本机名>.<tailnet>.ts.net"
        result.update(
            status="serve_missing",
            code=SERVE_MISSING,
            label=EXIT_LABELS[SERVE_MISSING],
            next_steps=[
                "Tailscale 已登录，但还没把本机端口转发出来。执行一次（只做一次，之后会一直有效）：",
                f"  tailscale serve --bg --https=443 http://127.0.0.1:{port}",
                f"之后组员在同一个 Tailscale 网络里访问： https://{hostname}",
                "注意：不要用 `tailscale funnel`，那是公网访问。",
            ],
        )
        return result

    hostname = result["dns_name"] or "<本机名>.<tailnet>.ts.net"
    result.update(
        status="ok",
        code=OK,
        label=EXIT_LABELS[OK],
        next_steps=[f"可以用私人网络地址访问： https://{hostname}"],
    )
    return result


def render(result: dict[str, Any]) -> str:
    """给人看的摘要：只列状态，不打印密钥、邮箱、设备清单和本机路径。"""
    lines = [
        "=== Tailscale 访问检查（只读）===",
        f"结论：{result['label']}（退出码 {result['code']}）",
        f"tailscale 命令：{'找到' if result['installed'] else '没找到'}",
        f"运行状态：{'在运行' if result['running'] else '没在运行'}",
        f"登录状态：{'已登录' if result['logged_in'] else '未登录'}",
        f"Tailscale 地址：{', '.join(result['addresses']) if result['addresses'] else '（没有）'}",
        f"本机域名：{result['dns_name'] or '（未知）'}",
        f"Serve：{'已指向本机 ' + str(result['app_port']) if result['serve_ready'] else '没配置'}",
        f"Funnel（公网）：{'已开启——需要关闭' if result['funnel_enabled'] else '未开启'}",
        f"本机 {result['app_port']} 端口：{'在监听' if result['app_listening'] else '没在监听'}",
    ]
    if result["next_steps"]:
        lines.append("")
        lines.append("下一步：")
        lines.extend(f"  {step}" for step in result["next_steps"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="只读检查 Tailscale 私人网络访问条件")
    parser.add_argument("--port", type=int, default=8000, help="本机应用端口，默认 8000")
    parser.add_argument("--json", action="store_true", help="输出机器可读的 JSON")
    parser.add_argument(
        "--tailscale-cmd",
        default=None,
        help="指定 tailscale 可执行文件（排查多版本时用，一般不用填）",
    )
    args = parser.parse_args(argv)

    result = check(port=args.port, command=args.tailscale_cmd)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render(result))
    return int(result["code"])


if __name__ == "__main__":
    sys.exit(main())
