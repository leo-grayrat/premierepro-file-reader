#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gui/server.py — 本地审阅 GUI（只读）

纯标准库：http.server + 单页前端（guiserver/static/index.html）。
仅绑定 127.0.0.1；无任何写接口，样本文件只读。

启动：python gui/server.py [端口默认8790]
打开：http://127.0.0.1:8790/
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "parser"))

import extract  # noqa: E402
import fontmap  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parent / "static"
EXAMPLES_DIR = ROOT / "examples"
UPLOADS_DIR = ROOT / "output" / "uploads"
_model_cache: dict[str, dict] = {}
_font_cache: dict | None = None
HOST, PORT = "127.0.0.1", 8797
MAX_UPLOAD = 300 * 1024 * 1024  # 300MB
_thumb_cache: dict[tuple, bytes] = {}
import subprocess  # noqa: E402
from urllib.parse import urlparse, parse_qs  # noqa: E402


def make_thumb(path: str, kind: str) -> tuple[int, bytes | None]:
    """即时生成缩略图（ffmpeg 抽取，pipe 不落盘；内存缓存避免重复计算）。
    kind: img(任意图像→340px jpeg) / video(第1s帧) / audio(内嵌封面)。"""
    p = Path(path)
    if not p.exists() or p.stat().st_size > 3 * 1024 ** 3:
        return 404, None
    key = (str(p.resolve()), kind, p.stat().st_mtime_ns)
    if key in _thumb_cache:
        return 200, _thumb_cache[key]
    if len(_thumb_cache) > 200:
        _thumb_cache.clear()
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if kind == "video":
        args += ["-ss", "1", "-i", str(p), "-frames:v", "1"]
    elif kind == "audio":
        args += ["-i", str(p), "-map", "0:v:0", "-frames:v", "1"]
    elif kind == "img":
        args += ["-i", str(p), "-frames:v", "1"]
    else:
        return 400, None
    args += ["-vf", "scale='min(340,iw)':-2", "-f", "mjpeg", "pipe:1"]
    try:
        proc = subprocess.run(args, capture_output=True, timeout=20)
    except Exception:  # noqa: BLE001
        return 500, None
    if proc.returncode != 0 or not proc.stdout:
        return 404, None
    _thumb_cache[key] = proc.stdout
    return 200, proc.stdout


def font_db() -> dict:
    """字体映射库（PR AdobeFnt*.lst 官方清单 + name table 扫描），进程内缓存。"""
    global _font_cache
    if _font_cache is None:
        try:
            _font_cache = fontmap.build_map()
        except Exception:  # noqa: BLE001
            _font_cache = {"font_map": {}, "families": [], "lst_path": None}
    return _font_cache


def load_model(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise ValueError(f"文件不存在: {path}")
    key = str(p.resolve())
    if key not in _model_cache:
        _model_cache[key] = extract.load_model(p)
    return _model_cache[key]


def sample_files() -> list[str]:
    if not EXAMPLES_DIR.exists():
        return []
    out = []
    for p in EXAMPLES_DIR.rglob("*.prproj"):
        sp = str(p).lower()
        if "auto-save" in sp or "autosave" in sp:
            continue  # 排除 PR 自动保存备份
        out.append(str(p.relative_to(ROOT)))
    return sorted(out)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n == 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):  # noqa: N802
        if self.path in ("/", "/index.html"):
            html = (STATIC_DIR / "index.html").read_bytes()
            return self._send(200, html, "text/html")
        if self.path == "/api/samples":
            return self._json({"samples": sample_files()})
        if self.path == "/api/fonts":
            db = font_db()
            return self._json({"font_map": db["font_map"], "families": db["families"],
                               "lst_path": db.get("lst_path")})
        if self.path.startswith("/api/thumb"):
            q = parse_qs(urlparse(self.path).query)
            p = q.get("path", [""])[0]
            kind = q.get("kind", ["img"])[0]
            if not p:
                return self._json({"error": "缺少 path"}, 400)
            code, data = make_thumb(p, kind)
            if data is None:
                return self._json({"error": "缩略图生成失败"}, code)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        if self.path == "/api/open":
            body = self._body()
            file = body.get("file", "")
            if not file:
                return self._json({"error": "缺少 file 参数"}, 400)
            try:
                model = load_model(file)
                return self._json({"ok": True, "model": model})
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)}, 500)
        if self.path.startswith("/api/thumb"):
            q = parse_qs(urlparse(self.path).query)
            p = q.get("path", [""])[0]
            kind = q.get("kind", ["img"])[0]
            if not p:
                return self._json({"error": "缺少 path"}, 400)
            code, data = make_thumb(p, kind)
            if data is None:
                return self._json({"error": "缩略图生成失败"}, code)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/api/open-file":
            body = self._body()
            path = body.get("path", "")
            if not path or not Path(path).exists():
                return self._json({"error": "文件不存在: " + path}, 404)
            try:
                os.startfile(str(Path(path).resolve()))  # 只读：用默认程序打开
                return self._json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                return self._json({"error": str(exc)}, 500)
        if self.path == "/api/upload":
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_UPLOAD * 2:
                return self._json({"error": "文件过大(>300MB)"}, 413)
            body = self._body()
            name = body.get("name", "")
            data = body.get("data", "")  # base64(prproj 内容)
            if not name or not data:
                return self._json({"error": "缺少 name/data"}, 400)
            if not name.lower().endswith(".prproj"):
                return self._json({"error": "仅支持 .prproj 工程文件"}, 400)
            try:
                raw = base64.b64decode(data, validate=False)
            except Exception:  # noqa: BLE001
                return self._json({"error": "base64 解码失败"}, 400)
            if len(raw) > MAX_UPLOAD:
                return self._json({"error": "文件过大(>300MB)"}, 413)
            if not raw.startswith(b"\x1f\x8b"):
                return self._json({"error": "不是有效的 .prproj(gzip) 文件"}, 400)
            UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w\-]", "_", Path(name).stem)[:64] or "upload"
            dst = UPLOADS_DIR / f"{safe}_{int(time.time() * 1000)}.prproj"
            dst.write_bytes(raw)
            try:
                model = load_model(dst)
            except Exception as exc:  # noqa: BLE001
                dst.unlink(missing_ok=True)
                return self._json({"error": "解析失败: " + str(exc)}, 500)
            return self._json({"ok": True, "model": model, "file": str(dst), "uploaded": True})
        return self._json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):  # 静默访问日志
        pass


def main() -> int:
    base = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    port = base
    srv = None
    # 自动避让：系统保留段(Hyper-V 排除范围)或占用端口会导致 WinError 10013/98
    for off in range(24):
        try:
            srv = ThreadingHTTPServer((HOST, base + off), Handler)
            port = base + off
            break
        except OSError:
            continue
    if srv is None:
        print(f"[GUI] 无法绑定端口 {base}..{base + 23}（均被占用或系统保留）", file=sys.stderr)
        return 1
    if port != base:
        print(f"[GUI] 注意：端口 {base} 不可用（占用/系统保留），已改用 {port}")
    print(f"[GUI] 审阅工具已启动: http://{HOST}:{port}/  (只读，Ctrl+C 退出)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[GUI] 已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
