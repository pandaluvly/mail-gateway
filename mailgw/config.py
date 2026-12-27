"""Cấu hình từ biến môi trường. Lỗi chỉ nêu TÊN biến, không bao giờ in giá trị.

MAILBOX_<TÊN>=<email>:<mật khẩu ứng dụng>          mỗi hộp một biến
SENDER_<TÊN>=<tên người gửi>                       không bắt buộc
SIGNATURE_<TÊN>=<chữ ký>                           không bắt buộc, "\\n" là xuống dòng
API_KEY_<TÊN>=<sha256 của key>|<quyền>|<hộp>       quyền: doc, thêm nhap (lưu nháp), gui (gửi nháp), don (đánh dấu, lưu trữ, nhãn) · hộp: * hoặc a,b
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Mapping, Optional

KEY_PREFIX = "mg_"
RIGHTS = {"doc", "nhap", "gui", "don"}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Key:
    name: str
    digest: str
    rights: frozenset[str]
    boxes: Optional[frozenset[str]]  # None = mọi hộp


@dataclass(frozen=True)
class Config:
    accounts: dict[str, dict]
    keys: tuple[Key, ...]

    def key_for(self, token: str) -> Optional[Key]:
        digest = hash_key(token)
        found = None
        for key in self.keys:
            if hmac.compare_digest(key.digest, digest):
                found = key
        return found

    def accounts_for(self, key: Key) -> dict[str, dict]:
        return {n: a for n, a in self.accounts.items() if key.boxes is None or n in key.boxes}


def hash_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def _name(var: str, prefix: str) -> str:
    name = var[len(prefix):].lower().replace("_", "-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}", name):
        raise ConfigError(f"{var}: tên không hợp lệ")
    return name


def load(env: Mapping[str, str]) -> Config:
    accounts, keys = {}, []
    for var in sorted(env):
        value = env[var].strip()
        if var.startswith("MAILBOX_"):
            address, _, password = value.partition(":")
            password = re.sub(r"\s", "", password)  # Google hiện mật khẩu ứng dụng thành 4 nhóm cách nhau
            if not re.fullmatch(r"[^@\s:]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", address) or not password or not password.isascii():
                raise ConfigError(f"{var}: cần dạng <email>:<mật khẩu ứng dụng>")
            accounts[_name(var, "MAILBOX_")] = {"email": address, "password": password}
        elif var.startswith("API_KEY_"):
            parts = [p.strip() for p in value.split("|")]
            rights = frozenset(p.strip() for p in parts[1].split(",")) if len(parts) == 3 else frozenset()
            if len(parts) != 3 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]) or "doc" not in rights or rights - RIGHTS:
                raise ConfigError(f"{var}: cần dạng <sha256>|doc,nhap,gui,don|*")
            boxes = None if parts[2] == "*" else frozenset(p.strip() for p in parts[2].split(","))
            keys.append(Key(_name(var, "API_KEY_"), parts[0], rights, boxes))
    for prefix, field, limit in (("SENDER_", "ten_gui", 80), ("SIGNATURE_", "chu_ky", 1000)):
        for var in sorted(v for v in env if v.startswith(prefix)):
            text = env[var].strip().replace("\\n", "\n")
            if _name(var, prefix) not in accounts:
                raise ConfigError(f"{var}: không có hộp này")
            if len(text) > limit or any(ord(ch) < 32 and (ch != "\n" or field == "ten_gui") for ch in text):
                raise ConfigError(f"{var}: quá {limit} ký tự hoặc có ký tự điều khiển")
            accounts[_name(var, prefix)][field] = text
    if not accounts:
        raise ConfigError("chưa có biến MAILBOX_<TÊN> nào")
    if not keys:
        raise ConfigError("chưa có biến API_KEY_<TÊN> nào")
    for key in keys:
        if key.boxes is not None and key.boxes - set(accounts):
            raise ConfigError(f"API_KEY của {key.name}: có hộp không tồn tại")
    return Config(accounts, tuple(keys))
