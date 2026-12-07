"""
轻量后端：定时抓取 7 个桩的空闲状态，缓存并以 JSON 暴露给网页。

零依赖，只用 Python 标准库。

    python server.py                # 默认 0.0.0.0:8787，60 秒一轮
    python server.py --port 9000
    python server.py --interval 30

接口：
    GET /api/status     -> {"updatedAt":..., "piles":[...]}
    GET /api/status/<logicalCode> -> 单个桩
    GET /healthz        -> {"ok":true}

网页只要 fetch('/api/status') 就能拿到空闲数。
"""

from __future__ import annotations

import argparse
import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent

BASE = "https://www.washpayer.com"
TOKEN_FILE = HERE / "token.txt"

# 站名完全沿用你现有 index.html 的写法，不要改
PILES = [
    ("G383693", "东南校区工训楼-左"),
    ("G6107746", "东南校区工训楼-中"),
    ("G6107747", "东南校区工训楼-右"),
    ("G6291260", "南食堂南侧-左"),
    ("G601485", "南食堂南侧-右"),
    ("G443463", "生态楼-左"),
    ("G443452", "生态楼-右"),
]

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

FREE_STATES = {"idle", "0"}
BUSY_STATES = {"busy", "working", "connected", "wait_disconnect", "finished", "1", "5"}
UNAVAILABLE_STATES = {"fault", "forbidden", "ban", "estop", "2", "3"}


def classify(status: Any) -> str:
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


def read_token() -> Optional[str]:
    if not TOKEN_FILE.exists():
        return None
    t = TOKEN_FILE.read_text(encoding="utf-8").strip()
    return t or None


def api_get(path: str, params: dict[str, str], token: str, timeout: int = 20) -> dict:
    url = f"{BASE}{path}"
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    req = urllib.request.Request(
        url,
        headers={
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
        },
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return {"http": resp.status, "body": json.loads(resp.read().decode("utf-8", "replace"))}
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            body = {}
        return {"http": e.code, "body": body}
    except Exception as e:
        return {"http": 0, "body": {"error": f"{type(e).__name__}: {e}"}}


def fetch_pile(logical: str, name: str, token: str) -> dict:
    res = api_get("/user/device/refreshPortStatus", {"logicalCode": logical}, token)
    out = {
        "logicalCode": logical,
        "name": name,
        "ok": False,
        "free": 0,
        "busy": 0,
        "unavailable": 0,
        "unknown": 0,
        "total": 0,
        "ports": [],
        "error": None,
    }

    body = res["body"] or {}
    if res["http"] == 401:
        out["error"] = "登录态已失效，请在 PC 微信重新授权抓取 token"
        return out
    if res["http"] != 200:
        out["error"] = f"HTTP {res['http']}"
        return out
    if body.get("result") != 1:
        out["error"] = body.get("description") or f"result={body.get('result')}"
        return out

    payload = body.get("payload") or {}
    dev_type = payload.get("devType") or {}
    charge_index = dev_type.get("chargeIndex") or {}

    ports = []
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
        raw = info.get("status")
        ports.append(
            {
                "chargeIndex": str(idx),
                "portName": info.get("portName") or str(idx),
                "rawStatus": raw,
                "statusText": status_text(raw),
                "group": classify(raw),
            }
        )
    ports.sort(key=lambda p: (len(p["chargeIndex"]), p["chargeIndex"]))

    out["ports"] = ports
    out["total"] = len(ports)
    out["free"] = sum(1 for p in ports if p["group"] == "free")
    out["busy"] = sum(1 for p in ports if p["group"] == "busy")
    out["unavailable"] = sum(1 for p in ports if p["group"] == "unavailable")
    out["unknown"] = sum(1 for p in ports if p["group"] == "unknown")
    out["online"] = dev_type.get("online")
    out["ok"] = True
    return out


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.piles: list[dict] = []
        self.updated_at: Optional[str] = None
        self.last_error: Optional[str] = None

    def set(self, piles: list[dict], err: Optional[str]) -> None:
        with self.lock:
            self.piles = piles
            self.updated_at = datetime.now(timezone.utc).astimezone().isoformat(
                timespec="seconds"
            )
            self.last_error = err

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "updatedAt": self.updated_at,
                "error": self.last_error,
                "piles": self.piles,
            }


STATE = State()


def refresh_loop(interval: int) -> None:
    while True:
        cycle_start = time.time()
        token = read_token()
        if not token:
            STATE.set(
                [
                    {
                        "logicalCode": c,
                        "name": n,
                        "ok": False,
                        "free": 0,
                        "busy": 0,
                        "unavailable": 0,
                        "unknown": 0,
                        "total": 0,
                        "ports": [],
                        "error": "未找到 token.txt，请先运行 run.py 抓取登录态",
                    }
                    for c, n in PILES
                ],
                "未找到 token.txt",
            )
            time.sleep(10)
            continue

        piles = []
        err = None
        for logical, name in PILES:
            entry = fetch_pile(logical, name, token)
            piles.append(entry)
            if entry["error"] and not err:
                err = entry["error"]
            # 控制请求频率，避免触发风控
            time.sleep(1.2)

        STATE.set(piles, err)
        free = sum(p["free"] for p in piles if p["ok"])
        total = sum(p["total"] for p in piles if p["ok"])
        print(
            f"[{datetime.now().strftime('%H:%M:%S')}] 更新完成 "
            f"{sum(1 for p in piles if p['ok'])}/{len(piles)} 个桩，"
            f"全场空闲 {free}/{total}",
            flush=True,
        )
        # 精确周期：扣掉本轮已耗时，保证每 interval 秒刷新一次
        elapsed = time.time() - cycle_start
        rest = max(1.0, interval - elapsed)
        time.sleep(rest)


class Handler(BaseHTTPRequestHandler):
    server_version = "wash-status/1.0"

    # 只白名单这几个静态文件，避免任意路径读取
    STATIC_FILES = {
        "/": "index.html",
        "/index.html": "index.html",
        "/status.json": "status.json",
    }

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_static(self, filename: str) -> bool:
        path = HERE / filename
        if not path.exists():
            return False
        ctype = "text/html; charset=utf-8" if filename.endswith(".html") else "application/json; charset=utf-8"
        self._send(200, path.read_bytes(), ctype)
        return True

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/") or "/"

        # 静态页面（与 API 同源，浏览器不再有跨域问题）
        if path in self.STATIC_FILES:
            if self._send_static(self.STATIC_FILES[path]):
                return

        if path == "/healthz":
            snap = STATE.snapshot()
            self._send(
                200,
                json.dumps(
                    {"ok": bool(snap["piles"]), "updatedAt": snap["updatedAt"]},
                    ensure_ascii=False,
                ).encode("utf-8"),
            )
            return

        if path == "/api/status":
            self._send(
                200,
                json.dumps(STATE.snapshot(), ensure_ascii=False).encode("utf-8"),
            )
            return

        if path.startswith("/api/status/"):
            code = path.rsplit("/", 1)[-1]
            snap = STATE.snapshot()
            for p in snap["piles"]:
                if p["logicalCode"] == code:
                    self._send(
                        200,
                        json.dumps(p, ensure_ascii=False).encode("utf-8"),
                    )
                    return
            self._send(404, b'{"error":"not found"}')
            return

        self._send(404, b'{"error":"not found"}')

    def log_message(self, fmt, *args):  # 静音访问日志
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="washpayer 空闲状态后端")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--interval", type=int, default=60, help="轮询间隔秒数")
    args = ap.parse_args()

    print("=" * 60)
    print("  washpayer 空闲状态后端")
    print("=" * 60)
    print(f"  监听   : http://{args.host}:{args.port}")
    print(f"  接口   : GET /api/status")
    print(f"  轮询   : 每 {args.interval} 秒")
    token = read_token()
    print(f"  token  : {'已加载 (' + str(len(token)) + ' 字符)' if token else '缺失，请先运行 run.py'}")
    print("=" * 60)

    threading.Thread(target=refresh_loop, args=(args.interval,), daemon=True).start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
