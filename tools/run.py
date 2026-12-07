"""
一键运行器：启动代理 -> 打印指引 -> 等待抓到 token -> 自动验证 7 个桩。

    python run.py

流程：
  1. 生成本地 CA 与叶子证书，尝试安装到 Windows 受信任根证书库。
  2. 启动 8899 代理。
  3. 提示你在 PC 微信里打开 washpayer 链接（见 URLS）。
  4. 侦测到 MyUser_session_id / jwt-token 后自动跑验证。

证书未安装时，微信会报「证书无效」，需要手动信任一次（脚本会给出指引）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import mitm
import verify

HERE = Path(__file__).resolve().parent

URLS = [
    ("东南校区工训楼-左", "https://www.washpayer.com/userLogin?l=G383693"),
    ("东南校区工训楼-中", "https://www.washpayer.com/userLogin?l=G6107746"),
    ("东南校区工训楼-右", "https://www.washpayer.com/userLogin?l=G6107747"),
    ("南食堂南侧-左", "https://www.washpayer.com/userLogin?l=G6291260"),
    ("南食堂南侧-右", "https://www.washpayer.com/userLogin?l=G601485"),
    ("生态楼-左", "https://www.washpayer.com/userLogin?l=G443463"),
    ("生态楼-右", "https://www.washpayer.com/userLogin?l=G443452"),
]


def install_ca_windows() -> bool:
    """把本地 CA 装到当前用户受信任根证书库（不需要管理员）。"""
    ca = HERE / "certs" / "ca.crt"
    if not ca.exists():
        return False
    cmd = ["certutil", "-user", "-addstore", "-f", "Root", str(ca)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return p.returncode == 0
    except Exception:
        return False


def print_instructions() -> None:
    print("=" * 66)
    print("  接下来在【PC 微信】里操作：")
    print("=" * 66)
    print()
    print("1) 确认微信已登录，且 PC 微信版本支持打开网页链接。")
    print()
    print("2) 把系统代理指向本脚本：")
    print(f"     HTTP/HTTPS 代理 = {mitm.HOST}:{mitm.PORT}")
    print("     (Windows: 设置 → 网络和 Internet → 代理 → 手动)")
    print()
    print("3) 在 PC 微信里依次打开下面任意一个链接（先点第一个即可）：")
    print()
    for name, url in URLS:
        print(f"   • {name}")
        print(f"     {url}")
    print()
    print("4) 微信里会走一遍授权，然后跳到充电桩页面。")
    print("   授权完成后【关掉系统代理】，回到本窗口。")
    print()
    print("5) 本窗口会自动侦测到 cookie 并立即验证 7 个桩。")
    print()
    print("若微信提示证书错误 → 说明 CA 没被信任，见下方说明。")
    print("=" * 66)
    print()


def ca_help() -> None:
    ca = HERE / "certs" / "ca.crt"
    print("【手动信任 CA 证书】")
    print(f"证书文件: {ca}")
    print()
    print("方法 A（管理员 PowerShell）：")
    print(f'  certutil -addstore -f Root "{ca}"')
    print()
    print("方法 B（双击证书 → 安装证书 → 本地计算机 → 受信任的根证书颁发机构）：")
    print(f"  打开 {ca} 按向导安装")
    print()


def watcher(done: threading.Event, token_box: dict) -> None:
    """后台轮询抓取结果。"""
    while not done.is_set():
        hits = mitm.dump_hits()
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
        if token:
            token_box["token"] = token
            hits_file = HERE / "hits.json"
            hits_file.write_text(
                json.dumps(hits, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            mitm.log(f"已保存抓取结果 -> {hits_file}")
            done.set()
            return
        time.sleep(0.8)


def main() -> int:
    print("=" * 66)
    print("  washpayer 充电桩空闲状态抓取 / 验证工具")
    print("=" * 66)
    print()

    print("[1/4] 准备证书 ...")
    mitm.ensure_ca()
    ok = install_ca_windows()
    ca = HERE / "certs" / "ca.crt"
    if ok:
        print(f"      CA 已安装到当前用户受信任根证书库: {ca}")
    else:
        print(f"      CA 生成成功，但自动安装失败: {ca}")
        print("      可能需要管理员权限，或微信会报证书错误。")
        ca_help()

    print()
    print("[2/4] 启动代理 ...")
    t = threading.Thread(target=mitm.serve, daemon=True)
    t.start()
    time.sleep(1.2)

    print()
    print("[3/4] 等待 PC 微信授权 ...")
    print_instructions()

    done = threading.Event()
    token_box: dict = {}
    w = threading.Thread(target=watcher, args=(done, token_box), daemon=True)
    w.start()

    print("等待中（Ctrl+C 退出）...")
    try:
        while not done.is_set():
            done.wait(timeout=2)
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130

    token = token_box["token"]
    print()
    print(f"[4/4] 已抓到 token，开始验证 7 个桩 ...")
    print("=" * 66)
    print()

    # 直接调用 verify 的主逻辑
    sys.argv = [
        "verify.py",
        "--token",
        token,
        "--out",
        str(HERE / "result.json"),
    ]
    return verify.main()


if __name__ == "__main__":
    sys.exit(main())
