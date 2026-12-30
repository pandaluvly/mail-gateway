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
MAX_UPLOAD_BYTES = 21 * 1024 * 1024  # 15 MB file sau base64, chỉ cho lệnh lưu nháp
MAX_CONCURRENT = 6  # Gmail cho tối đa 15 kết nối IMAP cùng lúc trên một hộp
SOCKET_TIMEOUT_S = 20

# lệnh → (tham số vị trí, {tham số: cờ có giá trị}, {tham số: cờ bật/tắt})
READ = {
    "hop": ((), {}, {"kiem": "--kiem"}),
    "moi": ((), {"hop": "--hop", "gio": "--gio", "limit": "--limit"}, {"chua_doc": "--chua-doc", "tat_ca": "--tat-ca"}),
    "tim": (("q",), {"hop": "--hop", "limit": "--limit"}, {}),
    "doc": (("hop", "id"), {"tu_ky_tu": "--tu-ky-tu"}, {}),
    "file": (("hop", "id", "so"), {}, {}),
    "cho": (("chieu",), {"hop": "--hop", "ngay": "--ngay"}, {}),
}
DRAFT = {
    "nhap-tra-loi": (("hop", "id", "noi_dung"), {}, {"cc_het": "--cc-het"}),
    "nhap-moi": (("hop", "toi", "tieu_de", "noi_dung"), {"cc": "--cc"}, {}),
    "nhap-sua": (("hop", "id", "noi_dung"), {"tieu_de": "--tieu-de"}, {"bo_file_cu": "--bo-file-cu"}),
}
SEND = {"gui": (("hop", "id"), {}, {})}
TIDY = {"don": (("hop", "ids", "viec"), {"nhan": "--nhan"}, {})}
ROUTES = {**READ, **DRAFT, **SEND, **TIDY}
HEAVY = {*SEND, "file", "nhap-sua"}  # có thể kéo cả mail 25 MB: từng lượt một
NEEDS = {**dict.fromkeys(READ, "doc"), **dict.fromkeys(DRAFT, "nhap"), **dict.fromkeys(SEND, "gui"), **dict.fromkeys(TIDY, "don")}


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
    uploads = threading.BoundedSemaphore(1)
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
            if NEEDS[cmd] not in key.rights:
                log(f"{key.name} {cmd} 403")
                return self.reply(403, {"error": f"key này không có quyền {NEEDS[cmd]}"})
            status, result = self.execute(cmd, key)
            log(f"{key.name} {cmd} {status} tong={result.get('tong', '-')} loi_hop={len(result.get('loi', []))}")
            self.reply(status, result)

        def execute(self, cmd: str, key) -> tuple[int, dict]:
            length = self.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()) or self.headers.get("Transfer-Encoding"):
                return 400, {"error": "cần Content-Length"}
            size = int(length)
            if size > (MAX_UPLOAD_BYTES if cmd in DRAFT else MAX_BODY_BYTES):
                self.close_connection = True
                return 413, {"error": "thân quá lớn"}
            if size <= MAX_BODY_BYTES and cmd not in HEAVY:
                return self.work(cmd, key, size)
            if not uploads.acquire(blocking=False):  # mỗi lượt có file 15 MB tốn khoảng 250 MB RAM
                self.close_connection = True
                return 503, {"error": "đang có lượt đính, tải file hoặc gửi khác, lượt này chưa làm gì, thử lại sau vài giây"}
            try:
                return self.work(cmd, key, size)
            finally:
                uploads.release()

        def work(self, cmd: str, key, size: int) -> tuple[int, dict]:
            try:
                args = json.loads(self.rfile.read(size) or b"{}")
                files = core.read_files(args.pop("file_kem")) if cmd in DRAFT and isinstance(args, dict) and "file_kem" in args else []
                argv = to_argv(cmd, args)
            except core.UsageError as err:
                return 400, {"error": str(err)}
            except (ValueError, RecursionError):
                return 400, {"error": "thân không phải JSON hợp lệ"}
            if not slots.acquire(blocking=False):
                return 503, {"error": "đang có nhiều lượt đọc mail, thử lại sau vài giây"}
            try:
                return runner(argv, config.accounts_for(key), files=files)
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
        limit = os.environ.get("MAX_SENDS_PER_DAY") or "20"
        if not (limit.isascii() and limit.isdigit()):
            raise ConfigError("MAX_SENDS_PER_DAY: cần một số")
        core.SENDS.per_day = int(limit)
    except ConfigError as err:
        print(f"cấu hình sai: {err}", file=sys.stderr)
        return 2
    address = (os.environ.get("API_HOST", "127.0.0.1"), int(os.environ.get("API_PORT", "8791")))
    log(f"nghe cổng {address[1]}, {len(config.accounts)} hộp, {len(config.keys)} key")
    Server(address, make_handler(config)).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
