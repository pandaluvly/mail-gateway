"""API nội bộ: POST /v1/<lệnh> với thân JSON là tham số, header `Authorization: Bearer mg_…`. GET /healthz không cần key.

Mọi lệnh đi bằng POST để câu tìm và nội dung mail không nằm trong URL hay log.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from . import core
from .config import Config, ConfigError, load

MAX_BODY_BYTES = 128 * 1024
MAX_CONCURRENT = 6  # Gmail cho tối đa 15 kết nối IMAP cùng lúc trên một hộp
SOCKET_TIMEOUT_S = 20

# lệnh → (tham số vị trí, {tham số: cờ có giá trị}, {tham số: cờ bật/tắt})
READ = {
    "hop": ((), {}, {"kiem": "--kiem"}),
    "moi": ((), {"hop": "--hop", "gio": "--gio", "limit": "--limit"}, {"chua_doc": "--chua-doc", "tat_ca": "--tat-ca"}),
    "tim": (("q",), {"hop": "--hop", "limit": "--limit"}, {}),
    "doc": (("hop", "id"), {}, {}),
}
DRAFT = {
    "nhap-tra-loi": (("hop", "id", "noi_dung"), {}, {"cc_het": "--cc-het"}),
    "nhap-moi": (("hop", "toi", "tieu_de", "noi_dung"), {"cc": "--cc"}, {}),
}
ROUTES = {**READ, **DRAFT}


def to_argv(cmd: str, args: Any) -> list[str]:
    positional, flags, switches = ROUTES[cmd]
    if not isinstance(args, dict):
        raise core.UsageError("thân phải là một object JSON")
    unknown = set(args) - set(positional) - set(flags) - set(switches)
    if unknown:
        raise core.UsageError(f"{cmd} chỉ nhận: {', '.join([*positional, *flags, *switches]) or '(không tham số)'}")

    def text(name: str) -> str:
        value = args[name]
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise core.UsageError(f"{name} phải là chữ hoặc số")
        return str(value)

    argv = [cmd]
    argv += [f"{flag}={text(name)}" for name, flag in flags.items() if args.get(name) not in (None, "")]
    for name, flag in switches.items():
        if args.get(name) is True:
            argv.append(flag)
        elif args.get(name) not in (None, False):
            raise core.UsageError(f"{name} phải là true hoặc false")
    for name in positional:
        if args.get(name) in (None, ""):
            raise core.UsageError(f"{cmd} cần {name}")
    if positional:
        argv += ["--", *(text(name) for name in positional)]  # nội dung có thể bắt đầu bằng dấu gạch
    return argv


def log(line: str) -> None:
    print(f"{dt.datetime.now(core.VN).isoformat(timespec='seconds')} {line}", flush=True)


def make_handler(config: Config, runner: Callable[..., tuple[int, dict]] = core.run) -> type[BaseHTTPRequestHandler]:
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    class Handler(BaseHTTPRequestHandler):
        timeout = SOCKET_TIMEOUT_S
        server_version, sys_version = "mail-gateway", ""

        def log_message(self, *args) -> None:  # dòng log mặc định có URL
            pass

        def reply(self, status: int, result: dict) -> None:
            body = core.render(result).encode("utf-8", "replace")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/healthz":
                self.reply(200, {"ok": True})
            else:
                self.reply(404, {"error": "không có đường này; các lệnh đi bằng POST /v1/<lệnh>"})

        def do_POST(self) -> None:
            scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
            key = config.key_for(token.strip()) if scheme.lower() == "bearer" else None
            if key is None:
                log("- 401")
                return self.reply(401, {"error": "thiếu hoặc sai API key"})
            cmd = self.path.removeprefix("/v1/") if self.path.startswith("/v1/") else ""
            if cmd not in ROUTES:
                return self.reply(404, {"error": "lệnh cho phép: " + ", ".join(ROUTES)})
            if cmd in DRAFT and "nhap" not in key.rights:
                log(f"{key.name} {cmd} 403")
                return self.reply(403, {"error": "key này chỉ được đọc, không được lưu nháp"})
            status, result = self.execute(cmd, key)
            log(f"{key.name} {cmd} {status} tong={result.get('tong', '-')} loi_hop={len(result.get('loi', []))}")
            self.reply(status, result)

        def execute(self, cmd: str, key) -> tuple[int, dict]:
            length = self.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()) or self.headers.get("Transfer-Encoding"):
                return 400, {"error": "cần Content-Length"}
            if int(length) > MAX_BODY_BYTES:
                return 413, {"error": "thân quá lớn"}
            try:
                argv = to_argv(cmd, json.loads(self.rfile.read(int(length)) or b"{}"))
            except core.UsageError as err:
                return 400, {"error": str(err)}
            except (ValueError, RecursionError):
                return 400, {"error": "thân không phải JSON hợp lệ"}
            if not slots.acquire(blocking=False):
                return 503, {"error": "đang có nhiều lượt đọc mail, thử lại sau vài giây"}
            try:
                return runner(argv, config.accounts_for(key))
            finally:
                slots.release()

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # traceback mặc định có thể chứa dữ liệu
        log(f"- lỗi kết nối {type(sys.exc_info()[1]).__name__}")


def main() -> int:
    try:
        config = load(os.environ)
    except ConfigError as err:
        print(f"cấu hình sai: {err}", file=sys.stderr)
        return 2
    address = (os.environ.get("API_HOST", "127.0.0.1"), int(os.environ.get("API_PORT", "8791")))
    log(f"nghe cổng {address[1]}, {len(config.accounts)} hộp, {len(config.keys)} key")
    Server(address, make_handler(config)).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
