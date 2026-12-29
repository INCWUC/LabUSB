"""A loopback-only control panel. It never listens on the USB/IP interface."""
import asyncio
import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .control import Control

ROOT = Path(__file__).parent
ASSETS = {"/": ("index.html", "text/html"), "/panel.js": ("panel.js", "text/javascript"),
          "/panel.css": ("panel.css", "text/css")}


class Panel(ThreadingHTTPServer):
    def __init__(self, control: Control):
        self.control = control
        self.loop = asyncio.get_running_loop()
        self.secret = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.host}/#{self.secret}"
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        self.monitor = self.loop.create_task(self.control.monitor())

    async def close(self):
        self.monitor.cancel()
        await asyncio.gather(self.monitor, return_exceptions=True)
        await asyncio.to_thread(self.shutdown)
        self.server_close()
        self.thread.join()
        async with self.control.lock:
            await self.control.stop()


class Handler(BaseHTTPRequestHandler):
    server: Panel
    timeout = 8

    def log_message(self, *args):
        pass

    def respond(self, content, mime="application/json", code=200):
        data = content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host or self.path not in ASSETS:
            return self.respond({}, code=404)
        name, mime = ASSETS[self.path]
        self.respond((ROOT / name).read_bytes(), mime)

    def do_POST(self):
        if (self.path != "/control" or self.headers.get("Host") != self.server.host
                or self.headers.get("Origin") != "http://" + self.server.host
                or not secrets.compare_digest(self.headers.get("X-LabUSB", "").encode(),
                                              self.server.secret.encode())):
            return self.respond({"error": "请使用终端内本次启动的完整链接。"}, code=403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                raise ValueError("请求大小无效")
            request = json.loads(self.rfile.read(size))
            if not isinstance(request, dict):
                raise ValueError("请求格式无效")
            work = self.server.control.handle(request)
            state = asyncio.run_coroutine_threadsafe(work, self.server.loop).result(timeout=45)
        except (ValueError, OSError, RuntimeError) as exc:
            return self.respond({"error": str(exc) or "操作超时，请刷新后检查状态。"}, code=400)
        except Exception:
            logging.exception("控制台请求失败")
            return self.respond({"error": "操作失败，请查看终端日志。"}, code=500)
        self.respond(state)
