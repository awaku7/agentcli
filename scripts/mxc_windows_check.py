"""Check the UAG Sandbox (MXC) on a real Windows machine in one go.

CI cannot run the Windows sandbox, so run this after changing the MXC SDK or
its adapter. It prints a short summary to paste into the pull request.

    py scripts/mxc_windows_check.py
    py scripts/mxc_windows_check.py --node "F:\\Program Files\\nodejs"

It tests the commit checked out here (uncommitted changes are not included),
in a separate clone and Python environment next to the repository. Only the
MXC SDK goes to the place UAG always uses, %LOCALAPPDATA%\\uagent\\mxc_runtime.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TEST = "tests/test_mxc_windows_integration.py"

NOTICE = """
from uagent.runtime.sandbox_config import sandbox_data_notice
from uagent.runtime.mxc_backend import SDK_VERSION, mxc_sdk_is_installed
print("SDK", SDK_VERSION, "installed" if mxc_sdk_is_installed() else "missing")
print(sandbox_data_notice() or "(no notice)")
"""
START = """
from uagent.runtime.runtime_init import capture_startup_uagent_env_snapshot
capture_startup_uagent_env_snapshot(force=True)  # makes UAGENT_MXC_NODE count
from uagent.runtime.mxc_backend import MxcSessionManager, describe_probe
manager, report = MxcSessionManager.initialize(allow_install=True)
print("[sandbox] enabled:", describe_probe(report))
manager.close_all()
"""


class Stop(Exception):
    pass


class Log:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.write_text("", encoding="utf-8")

    def __call__(self, text: str = "") -> None:
        print(text, flush=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def run(
    log: Log, command: list[str], cwd: Path, env: dict[str, str]
) -> tuple[int, str]:
    """Run a command, show its output as it comes, and keep a copy."""
    process = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdout is not None
    lines = []
    for line in process.stdout:
        lines.append(line.rstrip("\r\n"))
        log(lines[-1])
    return process.wait(), "\n".join(lines)


def windows_build() -> str:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        ) as key:
            build = winreg.QueryValueEx(key, "CurrentBuild")[0]
            revision = winreg.QueryValueEx(key, "UBR")[0]
            release = winreg.QueryValueEx(key, "DisplayVersion")[0]
        return f"{release} ({build}.{revision})"
    except (ImportError, OSError):
        return platform.platform()


def node_version(node: Path) -> tuple[int, ...]:
    try:
        text = subprocess.run(
            [str(node), "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    match = re.match(r"v(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(int(part) for part in match.groups()) if match else ()


def node_is_supported(version: tuple[int, ...]) -> bool:
    if not version:
        return False
    return (version[0] == 24 and version >= (24, 21, 0)) or (
        version[0] == 26 and version >= (26, 8, 0)
    )


def find_node(log: Log, given: str | None) -> Path:
    name = "node.exe" if os.name == "nt" else "node"
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates: list[Path] = []
    if given:
        path = Path(given)
        candidates.append(path / name if path.is_dir() else path)
    else:
        configured = os.environ.get("UAGENT_MXC_NODE")
        if configured:
            candidates.append(Path(configured))
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
        candidates += [
            local / "uagent" / "toolchains" / "node-v24.22.0" / name,
            local / "Programs" / "nodejs" / name,
        ]
        candidates += [
            Path(f"{drive}:/Program Files/nodejs") / name for drive in "CDEFG"
        ]
    seen = []
    for candidate in candidates:
        if not candidate.is_file():
            continue
        version = node_version(candidate)
        if node_is_supported(version):
            return candidate.resolve()
        seen.append(f"{candidate} ({'.'.join(map(str, version)) or '不明'})")
    for item in seen:
        log(f"  使えない Node.js: {item}")
    raise Stop(
        "使える Node.js が見つかりません。24.21 以上の 24 系か、26.8 以上が必要です。\n"
        '場所が分かるときは  --node "Node.js のフォルダ"  を付けて指定してください。'
    )


def check(
    log: Log,
    root: Path,
    given_node: str | None,
    facts: dict[str, str],
    only: str | None = None,
) -> None:
    facts["Windows"] = windows_build()
    facts["Python"] = f"{platform.python_version()} {platform.machine()}"
    if sys.version_info < (3, 11):
        raise Stop(
            "Python 3.11 以上で実行してください (例: py -3.12 scripts/mxc_windows_check.py)。"
        )
    if sys.maxsize <= 2**32:
        raise Stop("64 ビット版の Python で実行してください。")
    if not shutil.which("git"):
        raise Stop("git が見つかりません。Git for Windows を入れてください。")
    node = find_node(log, given_node)
    facts["Node.js"] = ".".join(map(str, node_version(node)))

    env = {
        key: value
        for key, value in os.environ.items()
        # Settings of the everyday UAG must not change this check.
        if not key.upper().startswith("UAGENT_")
        and key.upper() not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
    }
    path_key = next((key for key in env if key.upper() == "PATH"), "PATH")
    env[path_key] = str(node.parent) + os.pathsep + env.get(path_key, "")
    # UAG looks in other places before PATH; use exactly this one.
    env["UAGENT_MXC_NODE"] = str(node)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"

    source, venv = root / "agentcli", root / "venv"
    log("\n[1/4] ソースを取り込みます")
    if (source / ".git").is_dir():
        steps = [
            ["git", "fetch", str(REPO), "HEAD"],
            ["git", "checkout", "--force", "--detach", "FETCH_HEAD"],
        ]
        for step in steps:
            if run(log, step, source, env)[0] != 0:
                raise Stop("ソースを更新できませんでした。")
    else:
        command = ["git", "clone", "--no-hardlinks", str(REPO), str(source)]
        if run(log, command, root, env)[0] != 0:
            raise Stop("ソースを取り込めませんでした。")
    facts["コミット"] = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(source),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()

    log("\n[2/4] 専用の Python 環境を用意します (数分かかります)")
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    create = [sys.executable, "-m", "venv", str(venv)]
    if not python.is_file() and run(log, create, root, env)[0] != 0:
        raise Stop("Python 環境を作れませんでした。")
    install = [
        str(python),
        "-m",
        "pip",
        "install",
        "-q",
        "-e",
        ".[core,providers,test]",
    ]
    if run(log, install, source, env)[0] != 0:
        raise Stop("UAG の部品を入れられませんでした。")

    log("\n[3/4] MXC を入れて起動します")
    code, text = run(log, [str(python), "-c", NOTICE], source, env)
    if code != 0:
        raise Stop("UAG を読み込めませんでした。")
    facts["診断データの説明"] = "表示あり" if "Microsoft" in text else "表示なし"
    if "missing" in text.splitlines()[0]:
        answer = input("MXC (約 190 MB) をインストールしますか? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            raise Stop("インストールしなかったので、ここで終わりました。")
    code, text = run(log, [str(python), "-c", START], source, env)
    enabled = [line for line in text.splitlines() if "[sandbox] enabled:" in line]
    if code != 0 or not enabled:
        last = text.strip().splitlines()[-1:] or ["(出力なし)"]
        facts["起動"] = "失敗: " + last[0][:1000]
        raise Stop("サンドボックスを起動できませんでした。")
    facts["起動"] = enabled[-1]

    log("\n[4/4] 本物のサンドボックスでテストします (数分かかります)")
    env["UAGENT_RUN_MXC_INTEGRATION"] = "1"
    command = [str(python), "-m", "pytest", "-v", "-rfsP", "--tb=short", TEST]
    if only:
        command += ["-k", only]
        facts["対象"] = f"名前に {only} を含むテストだけ"
    code, text = run(log, command, source, env)
    totals = [
        line.strip("= ")
        for line in text.splitlines()
        if re.search(r"\d+ (passed|failed|skipped|error)", line)
    ]
    facts["テスト"] = totals[-1] if totals else f"結果なし (終了コード {code})"
    errors = {
        line[1:].strip()[:400]
        for line in text.splitlines()
        if line.startswith("E  ") and "[sandbox error]" in line
    }
    if errors:
        facts["サンドボックスのエラー"] = sorted(errors)[0]
    if code != 0 or "skipped" in facts["テスト"]:
        raise Stop("通らなかったテストがあります。")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Windows で UAG のサンドボックス (MXC) を確認します"
    )
    parser.add_argument("--node", help="Node.js のフォルダ、または node.exe")
    parser.add_argument("--only", help="名前にこの文字を含むテストだけを動かす")
    args = parser.parse_args()
    if os.name != "nt":
        print("Windows で実行してください。")
        return 2
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")

    root = REPO.parent / "agentcli-mxc-check"
    root.mkdir(exist_ok=True)
    log = Log(root / "result.txt")
    facts: dict[str, str] = {}
    verdict = "成功"
    try:
        check(log, root, args.node, facts, args.only)
    except Stop as exc:
        verdict = f"問題あり: {exc}"
    except KeyboardInterrupt:
        verdict = "中断しました"
    except Exception as exc:
        verdict = f"スクリプトのエラー: {type(exc).__name__}: {exc}"

    log("\n" + "=" * 60)
    log("ここから下をコピーして送ってください")
    log("=" * 60)
    log(f"判定: {verdict}")
    for key, value in facts.items():
        log(f"{key}: {value}")
    log("=" * 60)
    log(f"くわしい記録: {log.path}")
    log(f"終わったら、このフォルダは消してかまいません: {root}")
    return 0 if verdict == "成功" else 1


if __name__ == "__main__":
    raise SystemExit(main())
