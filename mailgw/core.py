"""Lõi đọc mail, lưu nháp, dọn hộp qua IMAP, gửi một nháp có sẵn qua SMTP. KHÔNG gửi được nội dung chưa nằm trong Thư nháp.

Đọc bằng EXAMINE + BODY.PEEK (không đánh dấu đã đọc). Ghi: APPEND vào thư mục Nháp; gửi hoặc sửa xong chuyển đúng nháp đó vào Thùng rác; lệnh `don` đổi cờ đã đọc và nhãn. Không xoá mail.
Dùng phần mở rộng IMAP của Gmail (X-GM-RAW, X-GM-MSGID) nên chỉ nối hộp Gmail/Google Workspace. Chỉ dùng thư viện chuẩn.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import datetime as dt
import email
import email.headerregistry
import email.policy
import email.utils
import html.parser
import imaplib
import json
import mimetypes
import re
import smtplib
import threading
import time
import unicodedata
from email.message import EmailMessage
from typing import Any, Callable, Optional

VN = dt.timezone(dt.timedelta(hours=7))
MAX_PARALLEL_BOXES = 8
MAX_BODY_CHARS = 10000
MAX_DOC_CHARS = 12000
MAX_QUOTE_CHARS = 20000
MAX_OUTPUT_CHARS = 30000
MAX_FETCH_BYTES = 25 * 1024 * 1024
SNIPPET_BYTES = 30000
SNIPPET_CHARS = 200
IMAP_TIMEOUT_S = 15
UPLOAD_TIMEOUT_S = 120  # tính cho CẢ lượt đẩy dữ liệu; 14 MB lên Gmail mất khoảng 45 giây (đo 28/12)
MAX_FILES = 10
MAX_FILES_BYTES = 15 * 1024 * 1024  # Gmail nhận tối đa 25 MB sau khi mã hoá base64
MAX_RECIPIENTS = 20
MAX_TIDY = 50
MAX_THREADS = 40
MAX_WAIT_SCAN = 300  # số mail `cho` đọc phần đầu để lọc, mỗi hộp
UNREADABLE = "(không đọc được)"
MASK = "[mã đã ẩn]"

# So trên chữ đã bỏ dấu + chữ thường.
_SECRET_RE = re.compile(
    r"\botp\b|one.?time (pass|code|pin)|(verification|security|confirmation|login|log.?in|sign.?in|access|authentication|2fa|"
    r"two.factor|recovery|backup) (code|pin|link)|ma (xac (minh|nhan|thuc)|bao mat|dang nhap|khoi phuc)|magic link|"
    r"(reset|change|forgot|recover|set)( your| the| my)?( \S+)? password|password (reset|recovery)|"
    r"(dat lai|khoi phuc|quen|doi|cap lai) mat khau|mat khau (ung dung|moi|tam thoi|cua ban la)|app password|temporary password|"
    r"verify (your|this) (\S+ )?(email|account|identity|device)|"
    r"xac (minh|nhan|thuc) (email|tai khoan|dang nhap)|new sign.?in|api key|secret key|private key")
# Mẫu chung chung ("your code") chỉ tính khi có dãy 4–8 số, kẻo mail về mã nguồn bị che nhầm.
_WEAK_RE = re.compile(r"\b(your|use|enter|the) (\S+ ){0,3}(code|pin)\b|\b(code|pin|ma) (is|la)\b|\bma (so )?cua (ban|anh|quy khach)\b")
_DIGITS_RE = re.compile(r"(?<![\d.,/-])\d{3}[ -]?\d{3}(?![\d.,/-])|(?<![\d.,/-])\d{4,8}(?![\d.,/-])")
# Chỉ dùng trong mail đã khớp is_secret: ẩn riêng mã, mật khẩu, khoá; chữ còn lại giữ nguyên.
_NOT_MONEY = r"(?!\d|[.,/-]\d|\s?(?:đồng|đ|₫|vnđ|vnd|usd)(?!\w))"
_CODE_RES = [
    re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*-----|\Z)", re.DOTALL),
    re.compile(r"(?<![\w-])[a-z]{4}(?:[ \u00a0][a-z]{4}){3}(?![\w-])"),  # mật khẩu ứng dụng Google
    re.compile(r"(?<![\w@./-])(?=[\w-]*\d)(?=[\w-]*[^\W\d])[\w-]{5,}(?![\w@-]|\.\w)"),  # chữ lẫn số: G-123456, sk-ab12…
    re.compile(r"(?<![\w-])[A-Z]{4,}(?:-[A-Z]{4,})+(?![\w-])"),  # mã khôi phục ABCD-EFGH
    re.compile(r"(?<![\w-])\w{24,}(?![\w-])"),
    re.compile(r"(?<!\d)(?<!\d[.,/:-])(?:\d(?:[\s-]{1,3}\d){3,7}|\d{2,6}(?:[ -]\d{2,6}){1,3}|\d{4,8})" + _NOT_MONEY, re.IGNORECASE),
]
# Giá trị đứng sau nhãn: nuốt cả dãy nhóm (123 456 · abcd efgh ijkl mnop · 1 2 3 4), kẻo chỉ ẩn nhóm đầu.
_VALUE = (r"((?-i:[a-z]{4}(?:[ \u00a0][a-z]{4}){3})(?!\w)|\w(?:[\s-]{1,3}\w){3,11}(?!\w)|\d{2,8}(?:[ -]\d{2,8}){1,7}(?!\w)|"
          r"(?-i:[A-Z0-9]{3,8}(?: [A-Z0-9]{3,8}){1,7})(?!\w)|\S+)")
_AFTER_LABEL_RE = re.compile(
    r"((?:password|passcode|passphrase|secret|api key|token|\b(?:code|pin|otp)|mật khẩu|mã)\b[^\n:]{0,40}:\s*)" + _VALUE, re.IGNORECASE)
_AFTER_IS_RE = re.compile(r"((?:password|passcode|code|pin|otp|mật khẩu|mã)\b[^\n:.]{0,40}?\s(?:is|là)\s+)"
                          r"(?=\S{0,200}[\d!#$%^&*+=~]|(?-i:[a-z]{4}(?:[ \u00a0][a-z]{4}){3})(?!\w)|\w(?:[\s-]{1,3}\w){3}(?!\w))" + _VALUE, re.IGNORECASE)
_URL_RE = re.compile(r"\b(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_INTERNALDATE_RE = re.compile(rb'INTERNALDATE "([^"]+)"')
_MSGID_RE = re.compile(rb"X-GM-MSGID (\d+)")
_THRID_RE = re.compile(rb"X-GM-THRID (\d+)")
_AUTO_SENDER_RE = re.compile(r"(no|not|do.?not|never)[._-]?reply|noreply|mailer-daemon|postmaster|bounce|notif|newsletter|news@|alerts?@|updates?[@-]|"
                             r"automated|digest|calendar-|receipts?@|invoice\+|failed-payments|e?banking|digibank|@(info|news|mailer|smailer\d*)\.")
# Ngân hàng, sàn, nhà cung cấp gửi máy mà không gắn header: nhận qua đầu tiêu đề (đã bỏ dấu), đo trên mail thật 28/12.
# Không thêm "biên lai", "hoá đơn": khách thật gửi biên lai chuyển khoản cũng đặt tiêu đề như vậy.
_AUTO_SUBJECT_RE = re.compile(r"(thong bao (giao dich|thong tin giao dich|tiep nhan|bien dong)|daily confirmation|invoice #\d+: |\[qc\]|sao ke the )")
# Dịch vụ gửi hàng loạt (Amazon SES, SendGrid…) đóng dấu các header này; người gõ mail trong Gmail, Outlook thì không có.
_BULK_HEADERS = ("Feedback-ID", "X-SES-Outgoing", "X-SG-EID")
_WAITING_RE = re.compile(r"\?|bao gia|de xuat|hop dong|phu luc|proposal|quot(e|ation)|contract|invoice|xac nhan giup|cho (em|anh|minh) (biet|xin)|phan hoi")
_QUOTE_RE = re.compile(r"\n\nVào \d\d:\d\d \d\d/\d\d/\d{4}, [^\n]* viết:\n(?:>|$)")
_UID_RE = re.compile(rb"\bUID (\d+)")
_FLAGS_RE = re.compile(rb"FLAGS \(([^)]*)\)")
_APPENDUID_RE = re.compile(rb"APPENDUID \d+ (\d+)")
_SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)")
_LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')


class UsageError(Exception):
    pass


class GateError(Exception):
    pass


class Unsure(Exception):
    """Có thể đã gửi. Người gọi không được tự gửi lại."""


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str):
        raise UsageError("tham số không hợp lệ")


# ---------- tham số ----------

def _positive(limit: int):
    def parse(value: str) -> int:
        if not re.fullmatch(r"[0-9]{1,6}", value) or not 1 <= int(value) <= limit:
            raise UsageError(f"cần số từ 1 tới {limit}")
        return int(value)
    return parse


def _line(limit: int):
    def parse(value: str) -> str:
        value = value.strip()
        if not value or len(value) > limit or any(unicodedata.category(ch) in ("Cc", "Zl", "Zp") for ch in value):
            raise UsageError(f"cần 1–{limit} ký tự, một dòng")
        return value
    return parse


def _body(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value or len(value) > MAX_BODY_CHARS or any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise UsageError(f"nội dung phải 1–{MAX_BODY_CHARS} ký tự")
    return value


def _msgid(value: str) -> str:
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise UsageError("id mail phải là số, lấy từ lệnh moi hoặc tim")
    return str(int(value))  # một mail một cách viết: "007" và "7" không được thành hai lượt gửi


def _msgids(value: str) -> list[str]:
    ids = list(dict.fromkeys(_msgid(v.strip()) for v in value.split(",")))
    if len(ids) > MAX_TIDY:
        raise UsageError(f"tối đa {MAX_TIDY} mail mỗi lần")
    return ids


def _choice(*allowed: str):
    def parse(value: str) -> str:
        if value not in allowed:
            raise UsageError("cần một trong: " + ", ".join(allowed))
        return value
    return parse


def _label(value: str) -> str:
    value = _line(100)(value)
    # Nhãn hệ thống (\\Trash, \\Spam, [Gmail]/…, INBOX) là đường xoá hoặc giấu mail.
    if value.startswith(("\\", "[")) or value.casefold().split("/")[0] in ("inbox", "trash", "spam", "bin", "sent", "drafts", "all mail"):
        raise UsageError("không dùng được tên nhãn này")
    return value


def _addresses(value: str) -> str:
    value = _line(500)(value)
    parsed = email.utils.getaddresses([value])
    if not parsed or len(parsed) > 10 or any(not re.fullmatch(r"[^@\s,;<>\"]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", a) for _, a in parsed):
        raise UsageError("địa chỉ mail không hợp lệ")
    return ", ".join(a for _, a in parsed)


def read_files(value: Any) -> list[tuple[str, bytes]]:
    """`file_kem` của API: [{"ten": "bao-gia.pdf", "du_lieu": "<base64>"}]."""
    if not isinstance(value, list) or len(value) > MAX_FILES:
        raise UsageError(f"file_kem phải là danh sách tối đa {MAX_FILES} file")
    out, total = [], 0
    for item in value:
        if not isinstance(item, dict) or set(item) != {"ten", "du_lieu"} or not all(isinstance(v, str) for v in item.values()):
            raise UsageError("mỗi file_kem cần đúng ten và du_lieu (base64)")
        name = _line(150)(item["ten"])
        if re.search(r"[/\\]", name) or name.startswith("."):
            raise UsageError("tên file kèm không hợp lệ")
        try:
            data = base64.b64decode(item["du_lieu"], validate=True)
        except ValueError:
            raise UsageError("du_lieu của file kèm không phải base64") from None
        total += len(data)
        if not data or total > MAX_FILES_BYTES:
            raise UsageError(f"file kèm rỗng hoặc tổng quá {MAX_FILES_BYTES // 1024 // 1024} MB")
        out.append((name, data))
    return out


def build_parser() -> _Parser:
    parser = _Parser(prog="mgw", add_help=False)
    sub = parser.add_subparsers(dest="cmd", parser_class=_Parser)
    sub.required = True
    hop = sub.add_parser("hop", add_help=False)
    hop.add_argument("--kiem", action="store_true")

    moi = sub.add_parser("moi", add_help=False)
    moi.add_argument("--hop", type=_line(40))
    moi.add_argument("--gio", type=_positive(24 * 14), default=24)
    moi.add_argument("--chua-doc", action="store_true")
    moi.add_argument("--tat-ca", action="store_true")
    moi.add_argument("--limit", type=_positive(40), default=20)

    tim = sub.add_parser("tim", add_help=False)
    tim.add_argument("q", type=_line(200))
    tim.add_argument("--hop", type=_line(40))
    tim.add_argument("--limit", type=_positive(30), default=10)

    doc = sub.add_parser("doc", add_help=False)
    doc.add_argument("hop", type=_line(40))
    doc.add_argument("id", type=_msgid)
    doc.add_argument("--tu-ky-tu", type=_positive(999999), default=0)

    tra_loi = sub.add_parser("nhap-tra-loi", add_help=False)
    tra_loi.add_argument("hop", type=_line(40))
    tra_loi.add_argument("id", type=_msgid)
    tra_loi.add_argument("noi_dung", type=_body)
    tra_loi.add_argument("--cc-het", action="store_true")

    nhap = sub.add_parser("nhap-moi", add_help=False)
    nhap.add_argument("hop", type=_line(40))
    nhap.add_argument("toi", type=_addresses)
    nhap.add_argument("tieu_de", type=_line(200))
    nhap.add_argument("noi_dung", type=_body)
    nhap.add_argument("--cc", type=_addresses)

    sua = sub.add_parser("nhap-sua", add_help=False)
    sua.add_argument("hop", type=_line(40))
    sua.add_argument("id", type=_msgid)
    sua.add_argument("noi_dung", type=_body)
    sua.add_argument("--tieu-de", type=_line(200))
    sua.add_argument("--bo-file-cu", action="store_true")

    file = sub.add_parser("file", add_help=False)
    file.add_argument("hop", type=_line(40))
    file.add_argument("id", type=_msgid)
    file.add_argument("so", type=_positive(20))

    cho = sub.add_parser("cho", add_help=False)
    cho.add_argument("chieu", type=_choice("toi", "ho"))
    cho.add_argument("--hop", type=_line(40))
    cho.add_argument("--ngay", type=_positive(30), default=3)

    don = sub.add_parser("don", add_help=False)
    don.add_argument("hop", type=_line(40))
    don.add_argument("ids", type=_msgids)
    don.add_argument("viec", type=_choice(*TIDY))
    don.add_argument("--nhan", type=_label)

    gui = sub.add_parser("gui", add_help=False)
    gui.add_argument("hop", type=_line(40))
    gui.add_argument("id", type=_msgid)
    return parser


# ---------- chữ ----------

def fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.replace("đ", "d").replace("Đ", "d"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf").casefold()
    return re.sub(r"\s+", " ", text)


def is_secret(subject: str, text: str) -> bool:
    # Kiểm TOÀN BỘ chữ, sau khi rút link: đoạn in ra luôn nằm trong đoạn đã kiểm (review 23/12).
    whole = fold(strip_urls(subject + "\n" + text))
    return bool(_SECRET_RE.search(whole) or (_WEAK_RE.search(whole) and _DIGITS_RE.search(whole)))


def mask_codes(text: str) -> str:
    """Ẩn mã trong mail bảo mật. Gọi trên TOÀN BỘ chữ trước khi cắt, sau strip_urls."""
    text = unicodedata.normalize("NFC", text)
    for pattern in (_AFTER_LABEL_RE, _AFTER_IS_RE):
        text = pattern.sub(lambda m: m.group(1) + (m.group(2) if m.group(2).startswith("[link") else MASK), text)
    for pattern in _CODE_RES:
        # Không đụng vào trong [link …] và [mã đã ẩn].
        text = "".join(part if i % 2 else pattern.sub(MASK, part) for i, part in enumerate(re.split(r"(\[(?:link [^\]\n]{0,80}|mã đã ẩn)\])", text)))
    return text


def readable(msg: EmailMessage) -> tuple[str, str, bool]:
    """(tiêu đề, nội dung, có ẩn mã): chữ được phép đưa ra ngoài. Mọi lệnh trả chữ của mail phải đi qua đây."""
    subject, text = tidy(header(msg, "Subject")), body_text(msg)
    secret = is_secret(subject, text)
    subject, text = strip_urls(subject), strip_urls(text)
    return (mask_codes(subject), mask_codes(text), True) if secret else (subject, text, False)


def holds_secret(msg: EmailMessage) -> bool:
    """Mail có mã, mật khẩu ở BẤT KỲ phần chữ nào: cả phần HTML mà `doc` không in, phần có tên file, mail lồng tầng sâu hơn.
    Ghép hết lại rồi mới kiểm: nhãn có thể nằm ở tiêu đề còn dãy số nằm ở phần khác."""
    pieces = []
    for part in msg.walk():
        pieces.append(tidy(header(part, "Subject")))
        if part.get_content_maintype() == "text":
            raw = part.get_payload(decode=True) or b""
            try:
                text = raw.decode(part.get_content_charset() or "utf-8", "replace")
            except (LookupError, ValueError):
                text = raw.decode("utf-8", "replace")
            text = no_surrogates(text)
            pieces.append(tidy(html_text(text)) if part.get_content_type() == "text/html" else tidy(text))
    return is_secret("", "\n".join(pieces))


def strip_urls(text: str) -> str:
    def host(match: re.Match) -> str:
        rest = re.sub(r"^https?://", "", match.group(0), flags=re.IGNORECASE)
        name = re.split(r"[/?#\\]", rest, maxsplit=1)[0].rsplit("@", 1)[-1]
        return f"[link {name[:80]}]"
    return _URL_RE.sub(host, text)


class _Text(html.parser.HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}
    SKIP = {"script", "style", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_text(value: str) -> str:
    parser = _Text()
    parser.feed(value)
    parser.close()
    return "".join(parser.out)


def parse(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)


def no_surrogates(text: str) -> str:
    """Bảng mã lạ (unicode_escape, utf-7) sinh surrogate lẻ, không ghi ra UTF-8 được."""
    return text.encode("utf-8", "replace").decode("utf-8")


def tidy(text: str) -> str:
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or unicodedata.category(ch) not in ("Cc", "Cf"))
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    return re.sub(r" ?\n ?(?:\n ?)+", "\n\n", text).strip()


def body_text(msg: EmailMessage) -> str:
    plain, rich = [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment" or part.get_filename():
            continue
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        raw = part.get_payload(decode=True) or b""
        try:
            value = raw.decode(part.get_content_charset() or "utf-8", "replace")
        except (LookupError, ValueError):
            value = raw.decode("utf-8", "replace")
        (plain if kind == "text/plain" else rich).append(no_surrogates(value))
    text = tidy("\n".join(plain))
    return text or tidy("\n".join(html_text(v) for v in rich))


def header(msg: EmailMessage, name: str) -> str:
    try:
        return no_surrogates(re.sub(r"\s+", " ", str(msg.get(name) or "")).strip())
    except Exception:  # header hỏng của người gửi không được làm sập cả danh sách
        return UNREADABLE


def attachments(msg: EmailMessage) -> list[str]:
    return [no_surrogates(str(part.get_filename()))[:120] for part in msg.walk() if part.get_filename()][:20]


# ---------- IMAP ----------

class Box:
    def __init__(self, name: str, account: dict, factory: Callable[..., Any]):
        self.name, self.address = name, account["email"]
        self.sender, self.signature = account.get("ten_gui") or "", account.get("chu_ky") or ""
        self.conn = factory("imap.gmail.com", 993, timeout=IMAP_TIMEOUT_S)
        try:
            self.conn.login(account["email"], account["password"])
        except imaplib.IMAP4.error:
            self.close()
            raise GateError(f"hộp {name}: Google từ chối đăng nhập (mật khẩu ứng dụng đã bị xoá?)") from None

    def close(self) -> None:
        try:
            self.conn.logout()
        except Exception:
            pass

    def _ok(self, result):
        status, data = result
        if status != "OK":
            raise GateError(f"hộp {self.name}: Gmail báo lỗi khi đọc")
        return data

    def folder(self, flag: bytes) -> str:
        for line in self._ok(self.conn.list()):
            match = _LIST_RE.match(line) if isinstance(line, bytes) else None
            if match and flag.lower() in match.group("flags").lower().split():
                return match.group("name").decode("ascii")  # giữ nguyên nháy như máy chủ trả
        raise GateError(f"hộp {self.name}: không thấy thư mục {flag.decode()} qua IMAP")

    def open(self, folder: str) -> None:
        self._ok(self.conn.select(folder, readonly=True))

    def search(self, raw: str, since: Optional[dt.date] = None) -> list[bytes]:
        criteria = ["CHARSET", "UTF-8"]
        if since:
            months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
            criteria += ["SINCE", f"{since.day}-{months[since.month - 1]}-{since.year}"]
        self.conn.literal = raw.encode("utf-8")
        data = self._ok(self.conn.uid("SEARCH", *criteria, "X-GM-RAW"))
        return (data[0] or b"").split() if data else []

    def by_msgid(self, msgid: str, flag: bytes = b"\\All") -> bytes:
        self.open(self.folder(flag))
        data = self._ok(self.conn.uid("SEARCH", "X-GM-MSGID", msgid))
        uids = (data[0] or b"").split() if data else []
        if not uids:
            raise GateError("không thấy mail này (đã xoá hoặc sai id/hộp)" if flag == b"\\All" else
                            "nháp này không còn trong Thư nháp (đã gửi, đã xoá, hoặc anh vừa sửa trong Gmail); chưa gửi gì")
        return uids[0]

    def fetch(self, uids: list[bytes], body: str) -> list[tuple[bytes, bytes]]:
        """(dòng thông tin, mail thô). Chưa phân tích ở đây: mail méo có thể ném lỗi ngay lúc phân tích."""
        if not uids:
            return []
        data = self._ok(self.conn.uid("FETCH", b",".join(uids).decode(), f"(UID X-GM-MSGID X-GM-THRID INTERNALDATE FLAGS {body})"))
        out = []
        for i, item in enumerate(data):
            if isinstance(item, tuple):
                tail = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
                out.append((item[0] + b" " + tail, item[1]))
        return out

    def answered_state(self, thread: str) -> tuple[Optional[str], str]:
        """(id, địa chỉ gửi) của mail mới nhất trong luồng, không tính nháp. Cần đang mở thư mục Tất cả thư."""
        uids = (self._ok(self.conn.uid("SEARCH", "X-GM-THRID", thread))[0] or b"").split()
        rows = self.fetch(sorted(uids, key=int)[-6:], "BODY.PEEK[HEADER.FIELDS (FROM)]")
        for meta, raw in sorted(rows, key=lambda r: _when(r[0]) or dt.datetime.min.replace(tzinfo=VN), reverse=True):
            flags, msgid = _FLAGS_RE.search(meta), _MSGID_RE.search(meta)
            if flags and b"\\Draft" in flags.group(1) or not msgid:
                continue
            sender = _addrs(parse(raw), "From")
            return msgid.group(1).decode(), sender[0].casefold() if sender else ""
        return None, ""

    def store(self, uids: list[bytes], change: str, value: str) -> None:
        self._ok(self.conn.uid("STORE", b",".join(uids).decode(), change, value))

    def full(self, msgid: str) -> tuple[bytes, EmailMessage]:
        meta, raw = self.raw(self.by_msgid(msgid))
        try:
            return meta, parse(raw)
        except Exception:
            raise GateError("mail này hỏng định dạng, anh mở Gmail xem") from None

    def raw(self, uid: bytes) -> tuple[bytes, bytes]:
        size = _SIZE_RE.search(b" ".join(x for x in self._ok(self.conn.uid("FETCH", uid.decode(), "(RFC822.SIZE)"))
                                         if isinstance(x, bytes)))
        if size and int(size.group(1)) > MAX_FETCH_BYTES:
            raise GateError("mail quá lớn, anh mở Gmail xem")
        rows = self.fetch([uid], "BODY.PEEK[]")
        if not rows:
            raise GateError("không tải được mail này")
        return rows[0]

    def save_draft(self, msg: EmailMessage) -> Optional[str]:
        """Trả id nháp, hoặc None khi đã lưu mà không tra được id."""
        folder = self.folder(b"\\Drafts")
        if getattr(self.conn, "sock", None):
            self.conn.sock.settimeout(UPLOAD_TIMEOUT_S)
        try:
            data = self._ok(self.conn.append(folder, "(\\Draft)", imaplib.Time2Internaldate(time.time()),
                                             msg.as_bytes(policy=email.policy.SMTP)))
        except (OSError, imaplib.IMAP4.abort) as err:
            raise GateError(f"đứt kết nối lúc lưu ({type(err).__name__}), chưa rõ nháp đã lưu chưa; kiểm Thư nháp trước khi lưu lại") from None
        try:
            uid = _APPENDUID_RE.search(b" ".join(x for x in data if isinstance(x, bytes)))
            self.open(folder)
            found = _MSGID_RE.search(b" ".join(
                x for x in self._ok(self.conn.uid("FETCH", uid.group(1).decode(), "(X-GM-MSGID)")) if isinstance(x, bytes)))
            return found.group(1).decode()
        except Exception:  # nháp đã nằm trong Gmail: không báo lỗi kẻo người gọi lưu thêm bản nữa
            return None

    def trash_draft(self, uid: bytes) -> None:
        """Chỉ gọi sau khi nháp đã gửi. Thùng rác Gmail giữ 30 ngày."""
        trash = self.folder(b"\\Trash")
        self._ok(self.conn.select(self.folder(b"\\Drafts")))
        self._ok(self.conn.uid("MOVE", uid.decode(), trash))


def _when(meta: bytes) -> Optional[dt.datetime]:
    match = _INTERNALDATE_RE.search(meta)
    try:
        return dt.datetime.strptime(match.group(1).decode().strip(), "%d-%b-%Y %H:%M:%S %z").astimezone(VN) if match else None
    except ValueError:
        return None


def rows_of(box: Box, fetched: list[tuple[bytes, bytes]]) -> list[dict]:
    """Một mail hỏng chỉ mất chính nó, không mất cả danh sách."""
    out = []
    for meta, raw in fetched:
        try:
            out.append(summary(box, meta, parse(raw)))
        except Exception as err:
            when, msgid = _when(meta), _MSGID_RE.search(meta)
            out.append({"hop": box.name, "id": msgid.group(1).decode() if msgid else None,
                        "luc": when.strftime("%Y-%m-%d %H:%M") if when else None, "tu": "(không đọc được)", "chua_doc": False,
                        "tieu_de": f"(mail hỏng, anh mở Gmail xem: {type(err).__name__})", "hong": True})
    return out


def is_auto(msg: EmailMessage) -> bool:
    """Mail máy gửi: bản tin, thông báo, biên lai. Dựa vào header, địa chỉ và đầu tiêu đề, không đọc nội dung."""
    if any(msg.get(n) for n in ("List-Unsubscribe", "List-Id")):
        return True
    if header(msg, "Auto-Submitted").casefold() not in ("", "no") or header(msg, "Precedence").casefold() in ("bulk", "list", "junk"):
        return True
    if any(msg.get(n) for n in _BULK_HEADERS) and not msg.get("In-Reply-To"):
        # Trả lời từ tổng đài, và form liên hệ trên web (Reply-To là khách, khác tên miền người gửi) cũng đi qua các dịch vụ này: giữ lại.
        domain = lambda name: {a.casefold().rpartition("@")[2] for a in _addrs(msg, name)}
        if domain("Reply-To") <= domain("From"):
            return True
    return bool(_AUTO_SUBJECT_RE.match(fold(header(msg, "Subject")))) or any(_AUTO_SENDER_RE.search(a.casefold()) for a in _addrs(msg, "From"))


def summary(box: Box, meta: bytes, msg: EmailMessage) -> dict:
    when, msgid, flags = _when(meta), _MSGID_RE.search(meta), _FLAGS_RE.search(meta)
    subject, text, masked = readable(msg)
    row = {"hop": box.name, "id": msgid.group(1).decode() if msgid else None,
           "luc": when.strftime("%Y-%m-%d %H:%M") if when else None,
           "tu": header(msg, "From")[:150], "chua_doc": b"\\Seen" not in (flags.group(1) if flags else b"")}
    if masked:
        row["an_ma"] = True
    if is_auto(msg):
        row["tu_dong"] = True
    if attachments(msg):
        row["file_kem"] = attachments(msg)
    return {**row, "tieu_de": subject[:200], "trich": re.sub(r"\s+", " ", text)[:SNIPPET_CHARS]}


# ---------- lệnh ----------

def _try_box(name: str, account: dict, factory, work: Callable[[Box], Any]) -> tuple[Any, Optional[str]]:
    """(kết quả, None) hoặc (None, câu báo lỗi)."""
    try:
        box = Box(name, account, factory)
        try:
            return work(box), None
        finally:
            box.close()
    except GateError as err:
        return None, str(err)
    except (OSError, imaplib.IMAP4.error) as err:
        return None, f"hộp {name}: không nối được Gmail ({type(err).__name__})"
    except Exception as err:  # mail lạ ở một hộp không được làm mất kết quả các hộp khác
        return None, f"hộp {name}: lỗi xử lý mail ({type(err).__name__})"


def _try_all(names: list[str], accounts: dict, factory, work) -> list[tuple[Any, Optional[str]]]:
    if not names:
        return []
    with concurrent.futures.ThreadPoolExecutor(min(len(names), MAX_PARALLEL_BOXES)) as pool:
        return list(pool.map(lambda n: _try_box(n, accounts[n], factory, work), names))


def _each(accounts: dict, args, factory, work: Callable[[Box], tuple[int, list[dict]]]) -> dict:
    """Xem các hộp song song. Một hộp lỗi không làm mất kết quả hộp khác, nhưng luôn báo ra ở `loi`."""
    names = [_known(accounts, args.hop)] if args.hop else list(accounts)
    rows, errors, total = [], [], 0
    for found, error in _try_all(names, accounts, factory, work):
        if error:
            errors.append(error)
        else:
            total += found[0]
            rows += found[1]
    if errors and len(errors) == len(names):
        raise GateError("; ".join(errors))
    own = [a["email"].casefold() for a in accounts.values()]
    for row in rows:
        if any(re.search(r"(?:^|<)" + re.escape(address) + r">?$", row["tu"].casefold()) for address in own):
            row["cua_minh"] = True
    rows.sort(key=lambda r: r["luc"] or "", reverse=True)
    result = {"tong": total, "tra_ve": len(rows), "da_xem_hop": names, "mail": rows}
    if errors:
        result["loi"] = errors
    return result


def _known(accounts: dict, name: str) -> str:
    if name in accounts:
        return name
    for key, acc in accounts.items():
        if acc["email"].casefold() == name.casefold():
            return key
    raise UsageError("không có hộp này; các hộp: " + ", ".join(accounts))


def cmd_hop(accounts, args, now, factory) -> dict:
    rows = [{"ten": k, "email": v["email"], **({"ten_gui": v["ten_gui"]} if v.get("ten_gui") else {})} for k, v in accounts.items()]
    if args.kiem:  # đăng nhập thử từng hộp
        for row, (_, error) in zip(rows, _try_all(list(accounts), accounts, factory, lambda box: box.folder(b"\\Drafts"))):
            row["ket_noi"] = error or "ok"
    return {"tong": len(rows), "hop": rows}


def cmd_moi(accounts, args, now, factory) -> dict:
    start = now - dt.timedelta(hours=args.gio)
    raw = "in:inbox" + (" is:unread" if args.chua_doc else "")
    if not args.tat_ca:
        raw += " -category:promotions -category:social"

    def work(box: Box):
        box.open("INBOX")
        # SINCE tính theo ngày của máy chủ ⇒ lùi thêm một ngày rồi lọc đúng giờ bằng INTERNALDATE.
        uids = box.search(raw, (start - dt.timedelta(days=1)).date())
        dates = {}
        if uids:
            for item in box._ok(box.conn.uid("FETCH", b",".join(uids).decode(), "(UID INTERNALDATE)")):
                line = item if isinstance(item, bytes) else b""
                uid, when = _UID_RE.search(line), _when(line)
                if uid and when and when >= start:
                    dates[uid.group(1)] = when
        newest = sorted(dates, key=dates.get, reverse=True)
        return len(newest), rows_of(box, box.fetch(newest[:args.limit], f"BODY.PEEK[]<0.{SNIPPET_BYTES}>"))
    return {"tu_luc": start.astimezone(VN).strftime("%Y-%m-%d %H:%M"), **_each(accounts, args, factory, work)}


def cmd_tim(accounts, args, now, factory) -> dict:
    def work(box: Box):
        box.open(box.folder(b"\\All"))
        uids = sorted(box.search(args.q), key=int, reverse=True)
        return len(uids), rows_of(box, box.fetch(uids[:args.limit], f"BODY.PEEK[]<0.{SNIPPET_BYTES}>"))
    return _each(accounts, args, factory, work)


def _with_box(accounts, args, factory, work):
    name = _known(accounts, args.hop)
    box = Box(name, accounts[name], factory)
    try:
        return work(box)
    finally:
        box.close()


def cmd_doc(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        meta, msg = box.full(args.id)
        row = summary(box, meta, msg)
        row.pop("trich")
        text = readable(msg)[1]  # ẩn mã trên CẢ mail rồi mới cắt: mã nằm vắt qua chỗ cắt vẫn bị ẩn
        end = args.tu_ky_tu + MAX_DOC_CHARS
        row.update({"toi": header(msg, "To")[:500], "cc": header(msg, "Cc")[:500], "file_kem": attachments(msg),
                    "noi_dung": text[args.tu_ky_tu:end]})
        if len(text) > end:
            row.update(bi_cat=True, doc_tiep=end)
        return {"mail": row}
    return _with_box(accounts, args, factory, work)


def _draft(box: Box, to: str, cc: str, subject: str, body: str, files: list[tuple[str, bytes]]) -> EmailMessage:
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = email.headerregistry.Address(box.sender, addr_spec=box.address) if box.sender else box.address
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = email.utils.format_datetime(dt.datetime.now(VN))
    msg["Message-ID"] = email.utils.make_msgid(domain=box.address.rsplit("@", 1)[-1])
    msg.set_content(body + "\n")
    for name, data in files:
        kind, packed = mimetypes.guess_type(name)
        kind = "application/octet-stream" if packed or not kind else kind  # a.tar.gz là file nén, không phải tar
        main, sub = kind.split("/", 1) if not kind.startswith(("message/", "multipart/")) else ("application", "octet-stream")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    return msg


def signed(box: Box, body: str) -> str:
    return f"{body}\n\n{box.signature}" if box.signature and not body.rstrip().endswith(box.signature) else body


def _saved(box: Box, msg: EmailMessage, draft_id: Optional[str]) -> dict:
    return {"ket_qua": "da_luu_nhap", "hop": box.name, "id": draft_id, "toi": str(msg["To"]), "cc": str(msg["Cc"] or ""),
            "tieu_de": str(msg["Subject"]), "file_kem": attachments(msg),
            "ghi_chu": "Mới lưu nháp ở Thư nháp, CHƯA gửi. Chỉ gửi khi anh đã xem và bảo gửi."}


def _addrs(msg: EmailMessage, *names: str) -> list[str]:
    values = [header(msg, n) for n in names]
    return list(dict.fromkeys(a for _, a in email.utils.getaddresses([v for v in values if v]) if "@" in a))


def cmd_nhap_tra_loi(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        meta, orig = box.full(args.id)
        subject, text = header(orig, "Subject"), body_text(orig)
        if is_secret(subject, text):  # không chép mã vào nháp
            subject, text, _ = readable(orig)
        me = box.address.casefold()
        sender = _addrs(orig, "From")
        mine = any(a.casefold() == me for a in sender)
        to = _addrs(orig, "To") if mine else (_addrs(orig, "Reply-To") or sender)
        to = [a for a in to if a.casefold() != me] or to
        if not to:
            raise GateError("mail gốc không có địa chỉ để trả lời")
        taken = {a.casefold() for a in to} | {me}
        cc = [a for a in _addrs(orig, "To", "Cc") if a.casefold() not in taken] if args.cc_het else []
        when = _when(meta)
        quote = "\n".join("> " + line for line in text[:MAX_QUOTE_CHARS].splitlines())
        body = signed(box, args.noi_dung)
        if when:
            body += f"\n\nVào {when:%H:%M %d/%m/%Y}, {header(orig, 'From')} viết:\n{quote}"
        title = subject if re.match(r"(?i)re\s*:", subject) else f"Re: {subject}"
        msg = _draft(box, ", ".join(to), ", ".join(cc), title.strip(), body, args.files)
        orig_id = header(orig, "Message-ID")
        if re.fullmatch(r"<[^<>\s]+>", orig_id):
            refs = re.findall(r"<[^<>\s]+>", header(orig, "References"))[-20:]
            msg["In-Reply-To"] = orig_id
            msg["References"] = " ".join([*refs, orig_id])
        result = _saved(box, msg, box.save_draft(msg))
        result["tieu_de"] = strip_urls(result["tieu_de"])
        reply_to = {a.casefold() for a in _addrs(orig, "Reply-To")}
        if not mine and reply_to and reply_to != {a.casefold() for a in sender}:
            result["canh_bao"] = "Địa chỉ nhận trả lời khác địa chỉ người gửi, nhắc anh kiểm trước khi gửi."
        return result
    return _with_box(accounts, args, factory, work)


def cmd_nhap_moi(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        msg = _draft(box, args.toi, args.cc or "", args.tieu_de, signed(box, args.noi_dung), args.files)
        return _saved(box, msg, box.save_draft(msg))
    return _with_box(accounts, args, factory, work)


def file_parts(msg: EmailMessage) -> list[EmailMessage]:
    """Cùng thứ tự với attachments()."""
    return [part for part in msg.walk() if part.get_filename()][:20]


def cmd_file(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        _, msg = box.full(args.id)
        parts = file_parts(msg)
        if args.so > len(parts):
            raise GateError(f"mail này có {len(parts)} file kèm")
        part = parts[args.so - 1]
        data = part.get_payload(decode=True)
        if part.get_content_type() == "message/rfc822" and part.is_multipart():
            nested = part.get_payload(0)
            if holds_secret(nested):  # file trả nguyên văn, không được thành đường vòng qua chỗ ẩn mã
                raise GateError("mail lồng này có mã hoặc mật khẩu nên không tải, đọc bằng lệnh doc")
            data = nested.as_bytes()
        if not data:
            raise GateError("file kèm này rỗng, anh mở Gmail xem")
        if len(data) > MAX_FILES_BYTES:
            raise GateError(f"file quá {MAX_FILES_BYTES // 1024 // 1024} MB, anh mở Gmail tải")
        return {"hop": box.name, "id": args.id, "so": args.so, "ten": attachments(msg)[args.so - 1], "loai": part.get_content_type(),
                "co": len(data), "du_lieu": base64.b64encode(data).decode("ascii")}
    return _with_box(accounts, args, factory, work)


def cmd_cho(accounts, args, now, factory) -> dict:
    """chieu=toi: mail người thật gửi mình mà mình chưa trả lời. chieu=ho: mail mình gửi, quá `ngay` ngày họ chưa trả lời."""
    mine = {a["email"].casefold() for a in accounts.values()}

    def work(box: Box):
        if args.chieu == "toi":
            box.open("INBOX")
            uids = box.search(f"newer_than:{args.ngay}d -category:promotions -category:social")
        else:
            box.open(box.folder(b"\\Sent"))
            uids = box.search(f"older_than:{args.ngay}d newer_than:{args.ngay + 14}d")
        latest = {}
        for meta, raw in box.fetch(sorted(uids, key=int)[-MAX_WAIT_SCAN:], f"BODY.PEEK[]<0.{SNIPPET_BYTES}>"):
            thread, flags = _THRID_RE.search(meta), _FLAGS_RE.search(meta)
            if thread and not (flags and b"\\Draft" in flags.group(1)) and (thread.group(1) not in latest or (_when(meta) or now) >= (_when(latest[thread.group(1)][0]) or now)):
                latest[thread.group(1)] = (meta, raw)
        box.open(box.folder(b"\\All"))
        rows = []
        # Lọc mail tự động trước rồi mới giới hạn: hộp nhiều quảng cáo không được đẩy mail người thật ra ngoài.
        real = [(thread, row) for thread, (meta, raw) in latest.items() if (row := wanted(box, meta, raw)) is not None]
        cut[box.name] = len(uids) > MAX_WAIT_SCAN or len(real) > MAX_THREADS
        for thread, row in real[-MAX_THREADS:]:
            last_id, last_sender = box.answered_state(thread.decode())  # lỗi mạng phải thoát ra: im lặng ở đây là báo "không có mail"
            if (last_sender in mine) == (args.chieu == "ho") and (args.chieu == "toi" or row["id"] == last_id):
                rows.append(row)  # ho mà id khác: mình vừa viết tiếp trong luồng, chưa tới hạn
        return len(rows), rows

    def wanted(box: Box, meta: bytes, raw: bytes) -> Optional[dict]:
        """Hàng kết quả, hoặc None nếu mail này không thuộc diện chờ. Mail méo chỉ mất chính nó."""
        try:
            msg = parse(raw)
            sender = {a.casefold() for a in _addrs(msg, "From")}
            others = [a for a in _addrs(msg, "To", "Cc") if a.casefold() not in mine]
            if args.chieu == "toi":
                return None if is_auto(msg) or sender & mine or not sender else summary(box, meta, msg)
            if not others or all(_AUTO_SENDER_RE.search(a.casefold()) for a in others):
                return None
            if not (attachments(msg) or _WAITING_RE.search(fold(strip_urls(header(msg, "Subject") + "\n" + own_text(msg))))):
                return None
            return {**summary(box, meta, msg), "toi": ", ".join(others)[:300]}
        except Exception:
            return None

    cut: dict[str, bool] = {}
    result = {"chieu": args.chieu, "ngay": args.ngay, **_each(accounts, args, factory, work)}
    if any(cut.values()):
        result["bi_cat"] = True
    return result


def own_text(msg: EmailMessage) -> str:
    """Phần mình viết, bỏ trích dẫn: câu hỏi của họ không tính là mình đang chờ."""
    text = re.split(r"\n\s*(?:On .{5,200}wrote:|Vào .{5,200}(?:viết|đã viết):)", body_text(msg), maxsplit=1, flags=re.DOTALL)[0]
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


def cmd_nhap_sua(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        uid = box.by_msgid(args.id, b"\\Drafts")
        _, raw = box.raw(uid)
        try:
            old = parse(raw)
            plain = [p for p in old.walk() if p.get_content_type() == "text/plain" and not p.get_filename()]
            if any(p.get_content_type() == "text/html" and not p.get_filename() for p in old.walk()) or len(plain) != 1:
                raise UsageError("nháp này soạn trong Gmail (có định dạng), anh sửa trong Gmail giúp em")
            files = [] if args.bo_file_cu else [(no_surrogates(str(p.get_filename())), p.get_payload(decode=True)) for p in file_parts(old)]
            text = plain[0].get_content().replace("\r\n", "\n").rstrip("\n")
            heads = {n: header(old, n) for n in ("To", "Cc", "Bcc", "Subject", "In-Reply-To", "References")}
        except UsageError:
            raise
        except Exception:
            raise GateError("nháp hỏng định dạng, chưa sửa; anh mở Gmail xem") from None
        if UNREADABLE in heads.values() or any(not data for _, data in files):
            raise GateError("nháp có phần không đọc được, chưa sửa; anh mở Gmail xem")
        files += args.files
        if len(files) > MAX_FILES or sum(len(d) for _, d in files) > MAX_FILES_BYTES:
            raise UsageError(f"quá {MAX_FILES} file hoặc quá {MAX_FILES_BYTES // 1024 // 1024} MB")
        quote = _QUOTE_RE.search(text)
        msg = _draft(box, heads["To"], heads["Cc"], args.tieu_de or heads["Subject"],
                     signed(box, args.noi_dung) + (text[quote.start():] if quote else ""), files)
        for name in ("Bcc", "In-Reply-To", "References"):
            if heads[name]:
                msg[name] = heads[name]
        result = _saved(box, msg, box.save_draft(msg))
        result["tieu_de"] = strip_urls(result["tieu_de"])
        result["thay_cho"] = args.id
        result["co_trich"] = bool(quote)
        try:
            box.trash_draft(uid)
        except Exception:
            result["canh_bao"] = "Đã lưu bản mới nhưng bản nháp cũ còn trong Thư nháp, anh xoá giúp."
        return result
    return _with_box(accounts, args, factory, work)


def utf7_label(name: str) -> str:
    """Tên nhãn theo modified UTF-7 của IMAP, đặt trong nháy."""
    out, run = [], ""
    for ch in name + "\0":
        if 32 <= ord(ch) < 127 or ch == "\0":
            if run:
                out.append("&" + base64.b64encode(run.encode("utf-16-be")).decode().rstrip("=").replace("/", ",") + "-")
                run = ""
            out.append("&-" if ch == "&" else "" if ch == "\0" else ch)
        else:
            run += ch
    return '"' + "".join(out).replace("\\", "\\\\").replace('"', '\\"') + '"'


# việc → (lệnh STORE, giá trị; None = nhãn trong --nhan)
TIDY = {"da-doc": ("+FLAGS.SILENT", "(\\Seen)"), "chua-doc": ("-FLAGS.SILENT", "(\\Seen)"),
        "luu-tru": ("-X-GM-LABELS", "(\\Inbox)"), "hop-den": ("+X-GM-LABELS", "(\\Inbox)"),
        "them-nhan": ("+X-GM-LABELS", None), "bo-nhan": ("-X-GM-LABELS", None)}


def cmd_don(accounts, args, now, factory) -> dict:
    change, value = TIDY[args.viec]
    if (value is None) != bool(args.nhan):
        raise UsageError("them-nhan và bo-nhan cần nhan; việc khác thì không")

    def work(box: Box) -> dict:
        box._ok(box.conn.select(box.folder(b"\\All")))
        found, missing = [], []
        for msgid in args.ids:
            uids = (box._ok(box.conn.uid("SEARCH", "X-GM-MSGID", msgid))[0] or b"").split()
            found += uids[:1]
            missing += [] if uids else [msgid]
        if found:
            box.store(found, change, value or f"({utf7_label(args.nhan)})")
        result = {"ket_qua": "da_don", "hop": box.name, "viec": args.viec, "so_mail": len(found)}
        if args.nhan:
            result["nhan"] = args.nhan
        if missing:
            result["canh_bao"] = "không thấy các mail: " + ", ".join(missing)
        return result
    return _with_box(accounts, args, factory, work)


class Sends:
    """Chặn gửi trùng và đếm số mail trong ngày. Mất khi restart; gửi trùng sau restart do Message-ID chặn (cmd_gui)."""

    def __init__(self, per_day: int = 20):
        self.per_day, self.lock = per_day, threading.Lock()
        self.day, self.count, self.taken = None, 0, set()

    def take(self, key: tuple[str, str], day: dt.date) -> None:
        with self.lock:
            if self.day != day:
                self.day, self.count = day, 0
            if key in self.taken:
                raise GateError("nháp này đã gửi hoặc đang gửi; xem mục Đã gửi, không gửi lại")
            if self.count >= self.per_day:
                raise GateError(f"đã đủ {self.per_day} mail gửi trong hôm nay, chưa gửi mail này")
            self.taken.add(key)
            self.count += 1

    def release(self, key: tuple[str, str]) -> None:
        """Chắc chắn chưa gửi."""
        with self.lock:
            self.taken.discard(key)
            self.count = max(0, self.count - 1)


SENDS = Sends()
_DROP_HEADERS_RE = re.compile(rb"^(?:Message-ID|Bcc|Date):.*\r?\n(?:[ \t].*\r?\n)*", re.IGNORECASE | re.MULTILINE)


def outgoing(raw: bytes, message_id: str, now: dt.datetime) -> bytes:
    """Mail gửi đi = nháp nguyên byte, chỉ thay Message-ID, Date và bỏ Bcc."""
    head, gap, body = raw.partition(b"\r\n\r\n")
    if not gap:
        raise GateError("nháp hỏng định dạng, chưa gửi; anh mở Gmail xem")
    head = _DROP_HEADERS_RE.sub(b"", head + b"\r\n")
    top = f"Message-ID: {message_id}\r\nDate: {email.utils.format_datetime(now)}\r\n".encode("ascii")
    return top + head + b"\r\n" + body


def _smtp_send(factory, account: dict, to: list[str], data: bytes) -> list[str]:
    """Trả các địa chỉ bị từ chối. GateError = chắc chắn chưa gửi; Unsure = có thể đã gửi."""
    try:
        smtp = factory("smtp.gmail.com", 465, timeout=UPLOAD_TIMEOUT_S)
    except (OSError, smtplib.SMTPException) as err:
        raise GateError(f"không nối được máy chủ gửi của Gmail ({type(err).__name__}), chưa gửi") from None
    try:
        try:
            smtp.login(account["email"], account["password"])
        except (OSError, smtplib.SMTPException) as err:
            raise GateError(f"Gmail từ chối đăng nhập để gửi ({type(err).__name__}), chưa gửi") from None
        try:
            return list(smtp.sendmail(account["email"], to, data))
        except smtplib.SMTPRecipientsRefused:
            raise GateError("Gmail từ chối mọi địa chỉ nhận, chưa gửi") from None
        except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as err:
            raise GateError(f"Gmail từ chối mail này (mã {err.smtp_code}), chưa gửi") from None
        except (OSError, smtplib.SMTPException) as err:
            raise Unsure(f"đứt kết nối lúc gửi ({type(err).__name__}), CHƯA RÕ đã gửi chưa; anh xem mục Đã gửi, đừng gửi lại") from None
    finally:
        try:
            smtp.close()
        except Exception:
            pass


def cmd_gui(accounts, args, now, factory) -> dict:
    def work(box: Box) -> dict:
        message_id = f"<nhap-{args.id}@{box.address.rsplit('@', 1)[-1]}>"
        box.open(box.folder(b"\\All"))
        if box.search(f"rfc822msgid:{message_id[1:-1]}"):
            raise GateError("nháp này đã gửi rồi, xem mục Đã gửi")
        uid = box.by_msgid(args.id, b"\\Drafts")
        _, raw = box.raw(uid)
        try:
            msg = parse(raw)
            to = _addrs(msg, "To", "Cc", "Bcc")
            if any(header(msg, n) == UNREADABLE for n in ("To", "Cc", "Bcc")):
                raise ValueError  # bỏ sót người nhận mà không ai biết
        except Exception:
            raise GateError("nháp hỏng định dạng, chưa gửi; anh mở Gmail xem") from None
        if not to:
            raise GateError("nháp chưa có người nhận, chưa gửi")
        if len(to) > MAX_RECIPIENTS:
            raise GateError(f"nháp có hơn {MAX_RECIPIENTS} người nhận, anh gửi trong Gmail")
        data = outgoing(raw, message_id, now)
        result = {"ket_qua": "da_gui", "hop": box.name, "toi": header(msg, "To"), "cc": header(msg, "Cc"),
                  "tieu_de": strip_urls(header(msg, "Subject")), "file_kem": attachments(msg)}
        bcc = _addrs(msg, "Bcc")
        if bcc:
            result["bcc"] = ", ".join(bcc)
        refused = _smtp_send(args.smtp, accounts[box.name], to, data)  # sau dòng này không được ném lỗi: mail đã đi
        if refused:
            result["canh_bao"] = "Gmail từ chối các địa chỉ này, họ KHÔNG nhận được: " + ", ".join(refused)
        try:
            box.trash_draft(uid)
        except Exception:
            result["ghi_chu"] = "Đã gửi, nhưng bản nháp còn trong Thư nháp; anh xoá giúp, đừng gửi lại."
        return result

    key = (_known(accounts, args.hop), args.id)
    args.sends.take(key, now.astimezone(VN).date())
    try:
        return _with_box(accounts, args, factory, work)
    except Unsure:
        raise
    except Exception:  # mọi lỗi khác đều xảy ra trước khi Gmail nhận mail
        args.sends.release(key)
        raise


COMMANDS = {"hop": cmd_hop, "moi": cmd_moi, "tim": cmd_tim, "doc": cmd_doc, "nhap-tra-loi": cmd_nhap_tra_loi,
            "nhap-moi": cmd_nhap_moi, "nhap-sua": cmd_nhap_sua, "gui": cmd_gui, "file": cmd_file, "cho": cmd_cho, "don": cmd_don}


def run(argv: list[str], accounts: dict[str, dict], now: Optional[dt.datetime] = None,
        factory: Callable[..., Any] = imaplib.IMAP4_SSL, files: Optional[list[tuple[str, bytes]]] = None,
        smtp: Callable[..., Any] = smtplib.SMTP_SSL, sends: Sends = SENDS) -> tuple[int, dict]:
    """Trả (mã HTTP, kết quả). Không bao giờ ném lỗi, không bao giờ để lộ nội dung mail trong câu báo lỗi."""
    now = now or dt.datetime.now(VN)
    try:
        if not argv or argv[0] not in COMMANDS:
            raise UsageError("lệnh cho phép: " + ", ".join(COMMANDS))
        args = build_parser().parse_args(argv)
        args.files, args.smtp, args.sends = files or [], smtp, sends
        return 200, COMMANDS[argv[0]](accounts, args, now, factory)
    except UsageError as err:
        return 400, {"error": str(err)}
    except Unsure as err:
        return 502, {"error": str(err), "chua_ro": True}
    except GateError as err:
        return 502, {"error": str(err)}
    except (OSError, imaplib.IMAP4.error) as err:
        return 502, {"error": f"không nối được Gmail ({type(err).__name__})"}
    except Exception as err:
        return 500, {"error": f"lỗi xử lý mail ({type(err).__name__})"}


def render(result: dict) -> str:
    items = result.get("mail")
    while isinstance(items, list) and items and len(json.dumps(result, ensure_ascii=False)) > MAX_OUTPUT_CHARS:
        items.pop()
        result.update({"bi_cat": True, "tra_ve": len(items)})
    return json.dumps(result, ensure_ascii=False)
