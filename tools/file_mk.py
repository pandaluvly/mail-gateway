"""Mật khẩu mở file kèm (sao kê…), cất trong keychain macOS theo địa chỉ người gửi. Không ghi ra file, không in ra màn hình.

Spec: docs/specs/2026-12-30-file-co-mat-khau.md.
"""
from __future__ import annotations

import email.utils
import getpass
import re
import subprocess
import sys
from typing import Optional

from mailgw import core

SERVICE = "mail-gateway-file-mk"
NOT_FOUND = 44  # mã của `security` khi không có mục đó
_ADDRESS_RE = re.compile(r"[a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9][a-z0-9.-]{0,190}")


def address(value: str) -> str:
    """Địa chỉ mail đã kiểm chữ: nó đi vào lệnh keychain và vào câu gợi ý lệnh cho người dùng. Sai dạng ⇒ rỗng."""
    found = value.strip().casefold()
    return found if _ADDRESS_RE.fullmatch(found) else ""


def sender(header: str) -> str:
    return address(email.utils.parseaddr(header)[1])


def _security(*argv: str, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["security", *argv], input=stdin, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise core.GateError("lệnh này cần keychain của macOS") from None
    except subprocess.TimeoutExpired:
        raise core.GateError("keychain không trả lời, mở khoá máy rồi chạy lại") from None


def _refused(done: subprocess.CompletedProcess) -> None:
    """Keychain khoá hay từ chối thì nói ra, đừng coi như chưa cất mật khẩu."""
    if done.returncode not in (0, NOT_FOUND):
        raise core.GateError(f"keychain không cho dùng mục {SERVICE} (mã {done.returncode}), mở khoá máy rồi chạy lại")


def get(who: str) -> str:
    """Mật khẩu đã cất, hoặc rỗng."""
    if not address(who) or sys.platform != "darwin":
        return ""
    done = _security("find-generic-password", "-s", SERVICE, "-a", who, "-w")
    _refused(done)
    return done.stdout.rstrip("\n") if done.returncode == 0 else ""


def put(who: str, secret: str) -> None:
    if not 1 <= len(secret) <= 128 or not all(32 <= ord(ch) < 127 for ch in secret):
        raise core.UsageError("mật khẩu phải dài 1–128 ký tự, không dấu")
    # Đưa qua stdin dạng hex: không lộ trong danh sách tiến trình, không phải lo dấu nháy. `security -i` luôn thoát 0 ⇒ đọc lại để kiểm.
    _security("-i", stdin=f"add-generic-password -U -s {SERVICE} -a {who} -X {secret.encode().hex()}\n")
    if get(who) != secret:
        raise core.GateError("chưa cất được vào keychain")


def remove(who: str) -> bool:
    done = _security("delete-generic-password", "-s", SERVICE, "-a", who)
    _refused(done)
    return done.returncode == 0


def run(argv: list[str]) -> dict:
    piped = argv[2:] == ["--stdin"]
    if len(argv) not in (2, 3) or argv[0] not in ("them", "xoa") or (len(argv) == 3 and not (piped and argv[0] == "them")):
        raise core.UsageError("mgw mk cần: them <địa chỉ người gửi> [--stdin], hoặc xoa <địa chỉ người gửi>")
    who = address(argv[1])
    if not who:
        raise core.UsageError("địa chỉ người gửi không hợp lệ, ví dụ sao-ke@nganhang.test")
    if argv[0] == "xoa":
        return {"ket_qua": f"đã xoá mật khẩu file của {who}" if remove(who) else f"không có mật khẩu nào của {who}"}
    if piped:
        secret = sys.stdin.readline().rstrip("\r\n")
    elif not sys.stdin.isatty():
        raise core.UsageError("chạy lệnh này trong Terminal để gõ mật khẩu, đừng dán mật khẩu vào chat")
    else:
        secret = getpass.getpass(f"Mật khẩu mở file của {who} (gõ không hiện chữ): ")
        if secret != getpass.getpass("Gõ lại: "):
            raise core.UsageError("hai lần gõ không giống nhau, chưa cất gì")
    put(who, secret)
    return {"ket_qua": f"đã cất mật khẩu file của {who} vào keychain. File PDF từ địa chỉ này sẽ tự mở khi chạy mgw xem"}
