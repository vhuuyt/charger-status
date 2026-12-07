"""
生成 status.json —— 静态托管方案的数据生产端。

被 GitHub Actions 定时调用（见 .github/workflows/update-status.yml），
把结果 commit 回仓库，静态页面直接读 status.json，无需任何服务器。

用法：
    WASHPAYER_TOKEN=<jwt> python update_status.py
    # 或从 token.txt 读：
    python update_status.py

输出：status.json（与 /api/status 完全同构，页面无需区分）
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 复用 server.py 的取数逻辑
from server import PILES, fetch_pile  # noqa: E402


# 写出前强制剥离的字段名（防止接口新增字段导致凭证泄露到公开仓库）
#
# 注意：不能用 `code$` 这类宽泛后缀——那会把 logicalCode（必需字段）误删。
# 这里只匹配真正的凭证类字段名。
BLOCKED_KEYS = re.compile(
    r"token|jwt|cookie|session|openid|unionid|secret|passw|credential|"
    r"authorization|authkey|authcode|jscode|wxcode|loginc|accesskey|"
    r"privatekey|signkey|idcard|"
    r"^phone|^mobile|^tel$|^email$|"
    r"^user_?id$|^user_?name$|^nickname$|^avatar_?url$|^realname$",
    re.I,
)


def sanitize(obj):
    """递归剔除敏感字段。只保留『哪个桩、几个端口、空闲几个』这类公开信息。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if BLOCKED_KEYS.search(str(k)):
                continue
            out[k] = sanitize(v)
        return out
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


def get_token() -> str:
    # 1) 环境变量（GitHub Actions Secret）
    tok = os.environ.get("WASHPAYER_TOKEN", "").strip()
    if tok:
        return tok
    # 2) 本地文件
    f = HERE / "token.txt"
    if f.exists():
        tok = f.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    raise SystemExit(
        "找不到 token。设置环境变量 WASHPAYER_TOKEN，或在同目录放 token.txt"
    )


def main() -> int:
    token = get_token()
    piles = []
    failed = 0

    for logical, name in PILES:
        entry = fetch_pile(logical, name, token)
        piles.append(entry)
        if entry["error"]:
            failed += 1
            print(f"  [失败] {name} {logical}: {entry['error']}", file=sys.stderr)
        else:
            print(f"  [成功] {name} {logical}: 空闲 {entry['free']}/{entry['total']}")
        # 控制频率，避免被风控
        import time

        time.sleep(1.2)

    payload = {
        "updatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "error": None if failed == 0 else f"{failed} 个桩取数失败",
        "piles": piles,
    }

    ok = len(piles) - failed

    # 全部失败时保留原有 status.json —— 宁可显示旧数据，也不要把好数据覆盖成空
    if ok == 0:
        print("全部失败，保留原有 status.json 不覆盖", file=sys.stderr)
        return 1

    # 安全网：写盘前再剥一次敏感字段
    payload = sanitize(payload)

    out = HERE / "status.json"
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    out.write_text(text, encoding="utf-8")

    # 写完再自查一遍：万一还有残留，宁可不写
    if token in text:
        out.unlink(missing_ok=True)
        print("!! 检测到 token 残留在输出中，已删除 status.json", file=sys.stderr)
        return 1

    free = sum(p["free"] for p in piles if p["ok"])
    total = sum(p["total"] for p in piles if p["ok"])
    print(f"\n{ok}/{len(piles)} 个桩成功，全场空闲 {free}/{total}")
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
