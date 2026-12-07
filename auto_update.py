"""
本地定时更新：抓取空闲状态 → 提交到 GitHub → GitHub Pages 自动发布。

用法：
    python auto_update.py            # 跑一次（抓取 + push）
    python auto_update.py --no-push  # 只抓取，不 push

建议配合 Windows 任务计划程序每 3 分钟跑一次。
"""

from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = "vhuuyt/charger-status"
TOKEN_FILE = HERE / "tools" / "token.txt"


def sh(cmd: list[str], cwd=HERE, timeout=180) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-push", action="store_true", help="只抓取不推送")
    args = ap.parse_args()

    if not TOKEN_FILE.exists():
        print(f"找不到 {TOKEN_FILE}", file=sys.stderr)
        print("请先运行 tools/run.py 抓取登录态", file=sys.stderr)
        return 1

    # 1) 抓取
    env = dict(os.environ)
    env["WASHPAYER_TOKEN"] = TOKEN_FILE.read_text(encoding="utf-8").strip()
    p = subprocess.run(
        [sys.executable, "update_status.py"], cwd=str(HERE), env=env,
        capture_output=True, encoding="utf-8", errors="replace", timeout=180,
    )
    out = (p.stdout or "") + (p.stderr or "")
    print(out.strip()[-600:])
    if p.returncode != 0:
        print("抓取失败，保留原数据，未推送", file=sys.stderr)
        return p.returncode

    if args.no_push:
        return 0

    # 2) 提交
    if not (HERE / ".git").exists():
        print("不是 git 仓库，跳过推送", file=sys.stderr)
        return 0

    sh(["git", "add", "status.json"])
    diff = sh(["git", "diff", "--staged", "--quiet"])
    if diff.returncode == 0:
        print("数据无变化，无需推送")
        return 0

    stamp = subprocess.run(
        ["git", "log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%d %H:%M"],
        cwd=str(HERE), capture_output=True, encoding="utf-8", errors="replace",
    ).stdout.strip()
    sh(["git", "commit", "-m", f"chore: 更新充电桩空闲状态 {stamp}"])

    push = sh(["git", "push", "origin", "main"], timeout=180)
    if push.returncode != 0:
        print("推送失败：\n" + (push.stderr or push.stdout), file=sys.stderr)
        return push.returncode
    print("已推送，GitHub Pages 会在 1~2 分钟内自动更新")
    return 0


if __name__ == "__main__":
    sys.exit(main())
