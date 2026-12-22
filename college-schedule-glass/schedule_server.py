"""Локальный сайт и API расписания КЭУП."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import re
import threading
from urllib.parse import unquote, urlsplit

from vk_schedule import ROOT, Schedule, VK_CHECK_INTERVAL


def serve(port, interval):
    schedule = Schedule()
    schedule.interval = max(VK_CHECK_INTERVAL, interval)
    stop = threading.Event()

    def update():
        while not stop.is_set():
            stop.wait(schedule.refresh_if_due())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/schedule":
                content = json.dumps(schedule.public(), ensure_ascii=False).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            else:
                if path in {"/", "/groups", "/html/index.html"}:
                    file = ROOT / "html/index.html"
                elif path in {"/rooms", "/cabinets", "/pages/rooms.html"}:
                    file = ROOT / "pages/rooms.html"
                elif path == "/pages/group.html" or re.fullmatch(r"/g/[^/]+", path):
                    file = ROOT / "pages/group.html"
                elif path == "/pages/room.html" or re.fullmatch(r"/r/[^/]+", path):
                    file = ROOT / "pages/room.html"
                elif re.fullmatch(r"/(?:css/(?:pages/)?[\w.-]+\.css|js/tyum.js|assets/fonts/[\w.-]+\.woff2)", path):
                    file = ROOT / path.lstrip("/")
                else:
                    self.send_error(404)
                    return
                try:
                    content = file.read_bytes()
                except OSError:
                    self.send_error(404)
                    return
                content_type = mimetypes.guess_type(file)[0] or "application/octet-stream"
                if file.suffix == ".html":
                    content_type = "text/html; charset=utf-8"

            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store" if path == "/api/schedule" else "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        threading.Thread(target=update, daemon=True).start()
        logging.info("Сайт доступен на http://127.0.0.1:%s. Проверка ВК каждые %s с.", port, schedule.interval)
        try:
            server.serve_forever()
        finally:
            stop.set()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=int, default=VK_CHECK_INTERVAL)
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args()
    if args.sync:
        schedule = Schedule()
        schedule.interval = max(VK_CHECK_INTERVAL, args.interval)
        schedule.refresh_if_due()
    else:
        try:
            serve(args.port, args.interval)
        except KeyboardInterrupt:
            logging.info("Сайт остановлен")

