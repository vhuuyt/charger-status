"""
极简 HTTPS 中间人代理（纯标准库 + OpenSSL CLI）。

用途：在 PC 微信里打开 washpayer 链接时，截获 OAuth 回调下发的
MyUser_session_id cookie 与后续请求里的 jwt-token 头。

原理：
  - 生成一个本地 CA（OpenSSL），并为每个域名动态签发叶子证书。
  - 监听 8899 端口，处理 CONNECT 隧道：与客户端用叶子证书做 TLS，
    与上游用真实证书做 TLS，双向转发字节流。
  - 明文解析 HTTP 请求/响应，从中提取目标 cookie 与 header。

只做「读」，不改写业务流量：除必要的 CONNECT 应答外，客户端到
上游的请求行、请求头、请求体全部原样透传。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

CERT_DIR = Path(__file__).resolve().parent / "certs"
HOST = "127.0.0.1"
PORT = 8899

# 需要重点关注的目标
TARGET_HOST = "washpayer.com"

_log_lock = threading.Lock()
_hit_lock = threading.Lock()
_hits: list[dict] = []

HITS_FILE = Path(__file__).resolve().parent / "hits.jsonl"


def log(msg: str) -> None:
    with _log_lock:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def record_hit(kind: str, detail: dict) -> None:
    """记录命中，同时落盘，保证独立进程运行时不丢数据。"""
    entry = {"kind": kind, **detail, "at": time.time()}
    with _hit_lock:
        _hits.append(entry)
        try:
            with HITS_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass


# --------------------------------------------------------------------------
# 证书
# --------------------------------------------------------------------------

def _openssl(*args: str) -> None:
    exe = shutil_which_openssl()
    proc = subprocess.run(
        [exe, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "openssl 执行失败: " + proc.stdout.decode("utf-8", "replace")
        )


def shutil_which_openssl() -> str:
    import shutil

    found = shutil.which("openssl")
    if found:
        return found
    for cand in (
        r"C:\Program Files\Git\usr\bin\openssl.exe",
        r"C:\Program Files\Git\ucrt64\bin\openssl.exe",
        r"C:\Program Files\OpenSSL-Win64\bin\openssl.exe",
    ):
        if os.path.exists(cand):
            return cand
    raise RuntimeError("未找到 openssl，请安装 Git for Windows 或 OpenSSL 并加入 PATH")


def ensure_ca() -> tuple[Path, Path]:
    """
    确保本地 CA 存在，返回 (ca_cert, ca_key)。

    注意：必须显式指定 keyUsage=keyCertSign,cRLSign。
    OpenSSL 默认生成的 CA 不带 Key Usage 扩展，Python 3.9+ / 3.14 的
    严格校验会报 "CA cert does not include key usage extension"，
    导致 TLS 握手被客户端拒绝。
    """
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    ca_crt = CERT_DIR / "ca.crt"
    ca_key = CERT_DIR / "ca.key"
    if not ca_crt.exists() or not ca_key.exists():
        log("生成本地 CA 证书 ...")
        ext = CERT_DIR / "ca.ext"
        ext.write_text(
            "basicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n",
            encoding="utf-8",
        )
        _openssl(
            "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(ca_key), "-out", str(ca_crt),
            "-days", "3650", "-subj", "/CN=washcapture-local-ca",
            "-extensions", "v3_ca",
            "-config", _make_openssl_conf(ext),
        )
    return ca_crt, ca_key


def _make_openssl_conf(ext_file: Path) -> Path:
    """生成一个最小 openssl.cnf，把扩展段落挂到 v3_ca 上。"""
    conf = CERT_DIR / "openssl-ca.cnf"
    conf.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "x509_extensions=v3_ca\n"
        "prompt=no\n"
        "[dn]\n"
        "CN=washcapture-local-ca\n"
        "[v3_ca]\n"
        + ext_file.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return conf


_LEAF_CACHE: dict[str, tuple[Path, Path]] = {}


def ensure_leaf(domain: str) -> tuple[Path, Path]:
    """为域名签发叶子证书（带 SAN），带缓存。"""
    if domain in _LEAF_CACHE:
        return _LEAF_CACHE[domain]

    safe = re.sub(r"[^A-Za-z0-9._-]", "_", domain)
    crt = CERT_DIR / f"{safe}.crt"
    key = CERT_DIR / f"{safe}.key"
    csr = CERT_DIR / f"{safe}.csr"
    ext = CERT_DIR / f"{safe}.ext"

    if not crt.exists() or not key.exists():
        ca_crt, ca_key = ensure_ca()
        ext.write_text(
            f"subjectAltName=DNS:{domain}\n"
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\n",
            encoding="utf-8",
        )
        _openssl(
            "req", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(csr),
            "-subj", f"/CN={domain}",
        )
        _openssl(
            "x509", "-req", "-in", str(csr),
            "-CA", str(ca_crt), "-CAkey", str(ca_key), "-CAcreateserial",
            "-out", str(crt), "-days", "825", "-extfile", str(ext),
        )
    _LEAF_CACHE[domain] = (crt, key)
    return crt, key


def server_ssl_context(domain: str) -> ssl.SSLContext:
    crt, key = ensure_leaf(domain)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(crt), keyfile=str(key))
    return ctx


# --------------------------------------------------------------------------
# HTTP 解析
# --------------------------------------------------------------------------

class Headers:
    """保留原始顺序与大小写的请求头容器。"""

    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    def add(self, k: str, v: str) -> None:
        self.items.append((k, v))

    def get(self, name: str, default: str = "") -> str:
        low = name.lower()
        for k, v in self.items:
            if k.lower() == low:
                return v
        return default

    def get_all(self, name: str) -> list[str]:
        low = name.lower()
        return [v for k, v in self.items if k.lower() == low]

    def raw(self) -> bytes:
        out = []
        for k, v in self.items:
            out.append(f"{k}: {v}\r\n".encode("latin-1"))
        return b"".join(out)


def read_headers(rfile) -> Headers:
    h = Headers()
    while True:
        line = rfile.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        text = line.decode("latin-1").rstrip("\r\n")
        if ":" not in text:
            continue
        k, v = text.split(":", 1)
        h.add(k.strip(), v.strip())
    return h


def read_body(rfile, headers: Headers) -> bytes:
    if headers.get("transfer-encoding", "").lower() == "chunked":
        chunks = []
        while True:
            size_line = rfile.readline().strip()
            if not size_line:
                break
            try:
                size = int(size_line.split(b";")[0], 16)
            except ValueError:
                break
            if size == 0:
                rfile.readline()
                break
            chunks.append(rfile.read(size))
            rfile.readline()
        return b"".join(chunks)

    cl = headers.get("content-length")
    if cl:
        try:
            n = int(cl)
        except ValueError:
            return b""
        return rfile.read(n)
    return b""


# --------------------------------------------------------------------------
# 目标提取
# --------------------------------------------------------------------------

def extract_cookie(headers: Headers, name: str) -> Optional[str]:
    for raw in headers.get_all("set-cookie"):
        first = raw.split(";")[0].strip()
        if "=" not in first:
            continue
        k, v = first.split("=", 1)
        if k.strip() == name:
            return v.strip()
    return None


def is_target(host: str) -> bool:
    return TARGET_HOST in (host or "").lower()


# --------------------------------------------------------------------------
# 单个连接处理
# --------------------------------------------------------------------------

def handle_plain(conn: socket.socket, rfile) -> None:
    """处理普通 HTTP（非 TLS）代理请求。"""
    request_line = rfile.readline()
    if not request_line:
        return
    try:
        method, target, version = request_line.decode("latin-1").split()
    except ValueError:
        return

    headers = read_headers(rfile)
    body = read_body(rfile, headers)

    from urllib.parse import urlparse

    p = urlparse(target)
    host = p.hostname or ""
    path = p.path or "/"
    if p.query:
        path += "?" + p.query

    upstream = http.client.HTTPConnection(host, p.port or 80, timeout=30)
    try:
        upstream.request(method, path, body=body, headers=dict(headers.items))
        resp = upstream.getresponse()
        data = resp.read()
        out = [f"HTTP/1.1 {resp.status} {resp.reason}\r\n".encode("latin-1")]
        for k, v in resp.getheaders():
            if k.lower() in ("transfer-encoding", "content-length", "connection"):
                continue
            out.append(f"{k}: {v}\r\n".encode("latin-1"))
        out.append(f"Content-Length: {len(data)}\r\n\r\n".encode("latin-1"))
        conn.sendall(b"".join(out) + data)
    finally:
        upstream.close()


def handle_connect(conn: socket.socket, rfile, target: str) -> None:
    """处理 CONNECT 隧道：动态签发叶子证书并双向转发。"""
    host, _, port_s = target.partition(":")
    port = int(port_s or 443)

    conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")

    try:
        ctx = server_ssl_context(host)
    except Exception as exc:
        log(f"签发证书失败 {host}: {exc}")
        conn.close()
        return

    try:
        tls_conn = ctx.wrap_socket(conn, server_side=True)
    except Exception as exc:
        log(f"TLS 握手失败 {host}: {exc}")
        conn.close()
        return

    tls_rfile = tls_conn.makefile("rb")

    upstream_ctx = ssl.create_default_context()
    upstream = http.client.HTTPSConnection(
        host, port, timeout=30, context=upstream_ctx
    )

    try:
        while True:
            request_line = tls_rfile.readline()
            if not request_line:
                break
            try:
                method, path, version = request_line.decode("latin-1").split()
            except ValueError:
                break

            headers = read_headers(tls_rfile)
            body = read_body(tls_rfile, headers)

            # --- 记录我们想抓的东西 ---
            if is_target(host):
                jt = headers.get("jwt-token")
                if jt:
                    log(f"★ 抓到 jwt-token 头 (len={len(jt)})")
                    record_hit("jwt_token", {"host": host, "path": path, "value": jt})
                cookie_hdr = headers.get("cookie")
                if cookie_hdr and "MyUser_session_id" in cookie_hdr:
                    for part in cookie_hdr.split(";"):
                        part = part.strip()
                        if part.startswith("MyUser_session_id="):
                            val = part.split("=", 1)[1]
                            log(f"★ 抓到 cookie MyUser_session_id (len={len(val)})")
                            record_hit(
                                "session_id",
                                {"host": host, "path": path, "value": val},
                            )

            upstream.request(method, path, body=body, headers=dict(headers.items))
            resp = upstream.getresponse()
            data = resp.read()

            # --- 记录响应里的 Set-Cookie ---
            if is_target(host):
                sid = extract_cookie(resp.headers, "MyUser_session_id")
                if sid:
                    log(f"★ 抓到 Set-Cookie MyUser_session_id (len={len(sid)})")
                    record_hit(
                        "session_id",
                        {
                            "host": host,
                            "path": path,
                            "value": sid,
                            "source": "set-cookie",
                        },
                    )

            out = [f"HTTP/1.1 {resp.status} {resp.reason}\r\n".encode("latin-1")]
            for k, v in resp.getheaders():
                if k.lower() in ("transfer-encoding", "content-length", "connection"):
                    continue
                out.append(f"{k}: {v}\r\n".encode("latin-1"))
            out.append(f"Content-Length: {len(data)}\r\n\r\n".encode("latin-1"))
            tls_conn.sendall(b"".join(out) + data)

            if headers.get("connection", "").lower() == "close":
                break
    except Exception as exc:
        log(f"隧道处理异常 {host}: {type(exc).__name__}: {exc}")
    finally:
        try:
            upstream.close()
        except Exception:
            pass
        try:
            tls_conn.close()
        except Exception:
            pass


def client_worker(conn: socket.socket, addr) -> None:
    rfile = conn.makefile("rb")
    try:
        request_line = rfile.readline()
        if not request_line:
            return
        try:
            method, target, version = request_line.decode("latin-1").split()
        except ValueError:
            return

        if method.upper() == "CONNECT":
            handle_connect(conn, rfile, target)
        else:
            # 需要先读掉 header/body 再转发，这里回退到明文处理
            # （重新组装成完整请求交给 handle_plain）
            headers = read_headers(rfile)
            body = read_body(rfile, headers)
            from urllib.parse import urlparse

            p = urlparse(target)
            path = p.path or "/"
            if p.query:
                path += "?" + p.query
            upstream = http.client.HTTPConnection(p.hostname or "", p.port or 80, timeout=30)
            try:
                upstream.request(method, path, body=body, headers=dict(headers.items))
                resp = upstream.getresponse()
                data = resp.read()
                out = [f"HTTP/1.1 {resp.status} {resp.reason}\r\n".encode("latin-1")]
                for k, v in resp.getheaders():
                    if k.lower() in ("transfer-encoding", "content-length", "connection"):
                        continue
                    out.append(f"{k}: {v}\r\n".encode("latin-1"))
                out.append(f"Content-Length: {len(data)}\r\n\r\n".encode("latin-1"))
                conn.sendall(b"".join(out) + data)
            finally:
                upstream.close()
    except Exception as exc:
        log(f"连接异常 {addr}: {type(exc).__name__}: {exc}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def serve() -> None:
    ensure_ca()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen(128)
    log(f"代理已启动： {HOST}:{PORT}")
    log(f"证书目录： {CERT_DIR}")
    log("等待客户端连接 ...")

    while True:
        conn, addr = srv.accept()
        t = threading.Thread(target=client_worker, args=(conn, addr), daemon=True)
        t.start()


def dump_hits() -> list[dict]:
    """返回所有命中记录，内存 + 落盘合并（跨进程可用）。"""
    with _hit_lock:
        memory = list(_hits)
    seen: set[tuple] = set()
    out: list[dict] = []
    for src in (memory, load_hits_file()):
        for h in src:
            key = (h.get("kind"), h.get("value"), h.get("at"))
            if key in seen:
                continue
            seen.add(key)
            out.append(h)
    return out


def load_hits_file() -> list[dict]:
    if not HITS_FILE.exists():
        return []
    out = []
    try:
        for line in HITS_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    except Exception:
        pass
    return out


if __name__ == "__main__":
    serve()
