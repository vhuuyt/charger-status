"""
用抓到的登录态验证 7 个充电桩的空闲状态接口。

用法：
    python verify.py --token <jwt_token 或 session_id>

或从 mitm 抓取结果文件读：
    python verify.py --from-hits hits.json
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

BASE = "https://www.washpayer.com"

# 用户现有 index.html 里的 7 个桩
PILES = [
    ("G383693", "东南校区工训楼-左", "868739055110856"),
    ("G6107746", "东南校区工训楼-中", "868327078407358"),
    ("G6107747", "东南校区工训楼-右", "868327078501580"),
    ("G6291260", "南食堂南侧-左", "869018081960819"),
    ("G601485", "南食堂南侧-右", "861714054676519"),
    ("G443463", "生态楼-左", "861714051972234"),
    ("G443452", "生态楼-右", "861714051941643"),
]

# 前端 index-qsK5dd97.js / selectPort chunk 里的状态枚举
STATUS_MAP = {
    "idle": "空闲",
    "busy": "繁忙",
    "finished": "完成",
    "connected": "已插枪",
    "wait_disconnect": "待拔枪",
    "working": "充电中",
    "forbidden": "已禁用",
    "fault": "故障",
    "ban": "禁用",
    "estop": "急停状态",
    "ready": "就绪",
    "bcu": "电池可用",
    "0": "空闲",
    "1": "繁忙",
    "2": "故障",
    "3": "禁用",
    "5": "已插枪",
}

# 视为「可充」的状态（与前端 enableStatus 口径一致）
FREE_STATES = {"idle", "0"}

# 视为「被占用」
BUSY_STATES = {"busy", "working", "connected", "wait_disconnect", "finished", "1", "5"}

# 视为「不可用」
UNAVAILABLE_STATES = {"fault", "forbidden", "ban", "estop", "2", "3"}


def classify(status: Any) -> str:
    """把端口原始状态归一为 free / busy / unavailable / unknown。"""
    if status is None:
        return "unknown"
    key = str(status).strip()
    if key in FREE_STATES:
        return "free"
    if key in BUSY_STATES:
        return "busy"
    if key in UNAVAILABLE_STATES:
        return "unavailable"
    return "unknown"


def status_text(status: Any) -> str:
    if status is None:
        return "未知"
    key = str(status).strip()
    return STATUS_MAP.get(key, key)


def build_headers(token: str) -> dict[str, str]:
    """
    构造请求头。前端拦截器逻辑（index-qsK5dd97.js）：
      - cookie MyUser_session_id -> header jwt-token + jwt-auth-domain: MyUser
      - 或 userInfo.token -> header jwt-token
    两种都带上，兼容服务端任一校验分支。
    """
    return {
        "platform": "h5",
        "jwt-token": token,
        "jwt-auth-domain": "MyUser",
        "Cookie": f"MyUser_session_id={token}",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Referer": f"{BASE}/user/index.html",
        "Accept": "application/json, text/plain, */*",
    }


def api_get(path: str, params: dict[str, str], token: str, timeout: int = 20) -> dict:
    url = f"{BASE}{path}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())

    req = urllib.request.Request(url, headers=build_headers(token), method="GET")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return {"http": resp.status, "body": json.loads(raw)}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return {"http": e.code, "body": body}
    except Exception as e:
        return {"http": 0, "body": {"error": f"{type(e).__name__}: {e}"}}


def parse_ports(payload: dict) -> list[dict]:
    """
    从 refreshPortStatus 的返回里抽取端口列表。

    前端 selectPort chunk：payload.devType.chargeIndex 是
    { chargeIndex: { portName, status, ... } } 结构。
    """
    dev_type = (payload or {}).get("devType") or {}
    charge_index = dev_type.get("chargeIndex") or {}

    ports: list[dict] = []
    if isinstance(charge_index, dict):
        items = charge_index.items()
    elif isinstance(charge_index, list):
        items = [(str(i), v) for i, v in enumerate(charge_index)]
    else:
        items = []

    for idx, info in items:
        info = info or {}
        if not isinstance(info, dict):
            info = {"status": info}
        raw_status = info.get("status")
        ports.append(
            {
                "chargeIndex": str(idx),
                "portName": info.get("portName") or f"{idx}号",
                "rawStatus": raw_status,
                "statusText": status_text(raw_status),
                "group": classify(raw_status),
            }
        )
    ports.sort(key=lambda p: (len(p["chargeIndex"]), p["chargeIndex"]))
    return ports


def summarize(ports: list[dict]) -> dict:
    total = len(ports)
    free = sum(1 for p in ports if p["group"] == "free")
    busy = sum(1 for p in ports if p["group"] == "busy")
    unavailable = sum(1 for p in ports if p["group"] == "unavailable")
    unknown = sum(1 for p in ports if p["group"] == "unknown")
    return {
        "total": total,
        "free": free,
        "busy": busy,
        "unavailable": unavailable,
        "unknown": unknown,
    }


def test_one(logical: str, name: str, device: str, token: str, delay: float) -> dict:
    res = api_get("/user/device/refreshPortStatus", {"logicalCode": logical}, token)
    entry = {
        "logicalCode": logical,
        "deviceNo": device,
        "name": name,
        "http": res["http"],
        "ports": [],
        "summary": {"total": 0, "free": 0, "busy": 0, "unavailable": 0, "unknown": 0},
        "error": None,
    }

    body = res["body"] or {}
    if res["http"] == 401:
        entry["error"] = (
            "HTTP 401 登录态无效或已过期 —— 需要重新在 PC 微信里授权抓取 token"
        )
        return entry
    if res["http"] != 200:
        entry["error"] = f"HTTP {res['http']}: {body.get('description') or body.get('error') or body}"
        return entry

    if body.get("result") != 1:
        entry["error"] = f"result={body.get('result')}: {body.get('description')}"
        return entry

    payload = body.get("payload") or {}
    ports = parse_ports(payload)
    entry["ports"] = ports
    entry["summary"] = summarize(ports)
    entry["devTypeCode"] = (payload.get("devType") or {}).get("code")
    return entry


def load_token(args) -> str:
    if args.token:
        return args.token.strip()
    if args.from_hits:
        path = Path(args.from_hits)
        if not path.exists():
            raise SystemExit(f"找不到文件: {path}")
        raw = path.read_text(encoding="utf-8").strip()
        hits: list[dict] = []
        # 同时兼容 JSON 数组、JSON 对象、JSONL
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                hits = parsed
            elif isinstance(parsed, dict):
                hits = parsed.get("hits", [parsed])
        except json.JSONDecodeError:
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    hits.append(json.loads(line))
                except Exception:
                    continue

        token = None
        for h in hits:
            if h.get("kind") == "jwt_token":
                token = h["value"]
                break
        if not token:
            for h in hits:
                if h.get("kind") == "session_id":
                    token = h["value"]
                    break
        if not token:
            raise SystemExit("hits 里没找到 jwt-token 或 MyUser_session_id")
        return token
    raise SystemExit("需要 --token 或 --from-hits")


def main() -> int:
    ap = argparse.ArgumentParser(description="验证 washpayer 7 个桩的空闲状态")
    ap.add_argument("--token", help="jwt-token 或 MyUser_session_id")
    ap.add_argument("--from-hits", help="mitm 抓取结果 JSON 文件")
    ap.add_argument("--out", default="result.json", help="结果输出 JSON 路径")
    ap.add_argument("--delay", type=float, default=1.5, help="每个桩之间的间隔秒数")
    ap.add_argument("--json", action="store_true", help="只输出 JSON，不打印表格")
    args = ap.parse_args()

    token = load_token(args)
    print(f"使用 token: {token[:12]}...{token[-6:] if len(token) > 18 else ''} (len={len(token)})")
    print(f"API base   : {BASE}")
    print()

    results = []
    for i, (logical, name, device) in enumerate(PILES):
        if i:
            time.sleep(args.delay)
        entry = test_one(logical, name, device, token, 20)
        results.append(entry)

        s = entry["summary"]
        if entry["error"]:
            print(f"[失败] {name:<16} {logical:<10} {entry['error']}")
        else:
            detail = " ".join(
                f"{p['portName']}={p['statusText']}" for p in entry["ports"]
            ) or "(无端口数据)"
            print(
                f"[成功] {name:<16} {logical:<10} "
                f"空闲 {s['free']}/{s['total']}  "
                f"占用 {s['busy']}  不可用 {s['unavailable']}  未识别 {s['unknown']}"
            )
            print(f"         {detail}")

    ok = [r for r in results if not r["error"]]
    print()
    print(f"===== 汇总：{len(ok)}/{len(results)} 个桩取数成功 =====")
    total_free = sum(r["summary"]["free"] for r in ok)
    total_ports = sum(r["summary"]["total"] for r in ok)
    print(f"全场空闲端口： {total_free} / {total_ports}")

    if ok:
        print()
        print(f"{'站点':<18}{'桩号':<12}{'空闲':<8}{'占用':<6}{'不可用':<8}")
        print("-" * 54)
        for r in ok:
            s = r["summary"]
            print(
                f"{r['name']:<18}{r['logicalCode']:<12}"
                f"{str(s['free'])+'/'+str(s['total']):<8}"
                f"{s['busy']:<6}{s['unavailable']:<8}"
            )

    Path(args.out).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n结果已写入: {args.out}")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))

    return 0 if len(ok) == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
