"""Rút chữ và ảnh từ MỘT file của người lạ. Chạy trong tiến trình con do xem.py gọi:
python -I rut_chu.py <đường-file> <tên-hiện> <kiểu-MIME> <thư-mục-ra>  ⇒ mỗi file đọc được in một dòng JSON.

Không đọc env, không gọi mạng, không chạy macro. In dần từng dòng để hết giờ giữa chừng vẫn giữ được phần đã xong.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import posixpath
import re
import resource
import shutil
import subprocess
import sys
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mailgw import core  # noqa: E402

CPU_SECONDS = 150
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_CHARS = 5_000_000
MAX_PAGES = 200
MAX_IMAGES = 10
SCAN_CHARS = 100  # trang PDF ít chữ hơn mức này thì xuất thêm ảnh (trang scan hay có một dòng chữ đóng dấu của máy quét)
MAX_SHEETS, MAX_ROWS, MAX_COLS = 30, 20_000, 500
MAX_XML_BYTES = 50 * 1024 * 1024  # mỗi phần XML đọc vào bộ nhớ
MAX_SHEET_BYTES = 200 * 1024 * 1024
MAX_ROW_CELLS = 16_384  # Excel tối đa bấy nhiêu cột
MAX_OFFICE_BYTES = 300 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_INNER, MAX_INNER_BYTES, MAX_DEPTH = 40, 150 * 1024 * 1024, 2
MAX_PIXELS = 100_000_000
IMAGE_SIDE, IMAGE_BYTES = 2000, 1_500_000
MIN_MEDIA_BYTES = 5000  # ảnh nhỏ hơn trong Word, PowerPoint thường là biểu tượng, gạch trang trí

VIEWABLE = {"jpg", "png", "gif", "webp"}
IMAGE_EXTS = VIEWABLE | {"jpeg", "tif", "tiff", "bmp", "heic", "heif", "avif"}
LOCKED_PDF = "PDF có mật khẩu"
UNSUPPORTED = {"rar": "file nén .rar", "7z": "file nén .7z", "gz": "file nén .gz", "msg": "mail Outlook .msg", "video": "video hoặc âm thanh"}


class Cannot(Exception):
    """Không đọc được; câu lỗi là lý do cho người dùng."""


class Missing(Exception):
    pass


def clean(text: str, limit: int = 150) -> str:
    """Tên do người ngoài đặt: bỏ ký tự điều khiển (kể cả đảo chiều chữ) trước khi in."""
    return "".join(ch if unicodedata.category(ch)[0] != "C" else "_" for ch in text)[:limit]


def safe_name(name: str) -> str:
    name = re.sub(r"[/\\:]+", "_", clean(name, 500)).lstrip(". ") or "file"
    stem, ext = os.path.splitext(name)
    return stem.encode()[:100].decode("utf-8", "ignore") + ext.encode()[:12].decode("utf-8", "ignore")


class Out:
    """Thư mục ra + kết quả của một file. `state` dùng chung cho cả cây file lồng nhau."""

    def __init__(self, folder: str, name: str, source: str, state: dict):
        self.folder, self.source, self.state = folder, source, state
        self.secret = ""
        self.base = safe_name(name.rsplit(" > ", 1)[-1])
        self.row = {"ten": name, "loai": "", "goc": source, "chu": [], "anh": [], "luu_y": []}

    def path(self, suffix: str) -> str:
        for n in range(10_000):
            path = os.path.join(self.folder, f"{self.base}{f'.{n}' if n else ''}{suffix}")
            if not os.path.lexists(path):
                return path
        raise Cannot("quá nhiều file trùng tên")

    def note(self, text: str) -> None:
        self.row["luu_y"].append(text)

    def text(self, text: str, suffix: str = ".txt") -> None:
        text = core.no_surrogates(text)
        if not text.strip():
            return
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS]
            self.note(f"đã cắt ở {MAX_CHARS // 1_000_000} triệu ký tự")
        path = self.path(suffix)
        with open(path, "x", encoding="utf-8", newline="") as fh:
            fh.write(text)
        self.row["chu"].append(path)


# ---------- chạy công cụ ngoài ----------

def tool(*argv: str, timeout: int = 60, folder: str, limit: int = 65536) -> tuple[int, str, str]:
    """(mã thoát, stdout, stderr), mỗi thứ tối đa `limit` byte."""
    if not shutil.which(argv[0]):
        raise Missing(argv[0])
    log = [os.path.join(folder, f".log{n}") for n in (1, 2)]
    try:
        with open(log[0], "wb") as out, open(log[1], "wb") as err:
            code = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=timeout, cwd=folder).returncode
        texts = []
        for path in log:
            with open(path, "rb") as fh:
                texts.append(fh.read(limit).decode("utf-8", "replace"))
        return code, texts[0], texts[1]
    except subprocess.TimeoutExpired:
        raise Cannot(f"{argv[0]} chạy quá {timeout} giây, dừng") from None
    finally:
        for path in log:
            if os.path.exists(path):
                os.unlink(path)


def soffice(source: str, target: str, ext: str, folder: str) -> list[str]:
    """LibreOffice với hồ sơ riêng trong thư mục tạm, tắt macro."""
    profile, out = os.path.join(folder, ".lo"), os.path.join(folder, ".lo-ra")
    user = os.path.join(profile, "user")
    os.makedirs(user, exist_ok=True)
    os.makedirs(out)
    with open(os.path.join(user, "registrymodifications.xcu"), "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry">'
                 '<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse">'
                 "<value>true</value></prop></item></oor:items>")
    # Tên cố định: tên gốc do người ngoài đặt.
    copy = os.path.join(folder, ".vao." + ext)
    shutil.copyfile(source, copy)
    try:
        tool("soffice", f"-env:UserInstallation=file://{profile}", "--headless", "--norestore", "--convert-to", target, "--outdir", out, copy,
             timeout=90, folder=folder)
        return [os.path.join(out, name) for name in sorted(os.listdir(out))]
    finally:
        os.unlink(copy)


# ---------- ảnh, PDF ----------

def image(source: str, out: Out, kind: str) -> None:
    folder = out.folder
    try:
        code, info, _ = tool("sips", "-g", "pixelWidth", "-g", "pixelHeight", source, folder=folder)
        size = [int(v) for v in re.findall(r"pixel(?:Width|Height): (\d+)", info)]
        if code or len(size) != 2 or not all(size):
            raise Cannot("ảnh hỏng, không mở được")
        if size[0] * size[1] > MAX_PIXELS:
            raise Cannot(f"ảnh khai {size[0]}×{size[1]} điểm ảnh, quá lớn, không mở")
        if kind in VIEWABLE and max(size) <= IMAGE_SIDE and os.path.getsize(source) <= IMAGE_BYTES:
            out.row["anh"].append(source)
            return
        small = out.path(".nho.jpg")
        code, _, _ = tool("sips", "-Z", str(min(IMAGE_SIDE, max(size))), "-s", "format", "jpeg", source, "--out", small, folder=folder)
        if code or not os.path.exists(small):
            raise Cannot("ảnh hỏng, không thu nhỏ được")
        out.row["anh"].append(small)
        if kind == "tiff":
            out.note("ảnh .tif: chỉ xuất trang đầu, nếu có nhiều trang thì mở file gốc")
    except Missing:
        if kind not in VIEWABLE:
            raise Cannot("máy này không có sips để đổi loại ảnh này") from None
        out.row["anh"].append(source)
        out.note("máy này không có sips nên chưa thu nhỏ")


def pages_label(pages: list[int]) -> str:
    """[1,2,3,7] ⇒ "1–3, 7"."""
    groups: list[list[int]] = []
    for page in pages:
        if groups and page == groups[-1][1] + 1:
            groups[-1][1] = page
        else:
            groups.append([page, page])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in groups)


def pdf(source: str, out: Out) -> None:
    folder = out.folder
    try:
        unlock = ("-upw", out.secret) if out.secret else ()
        code, info, err = tool("pdfinfo", *unlock, source, folder=folder)
        if "Incorrect password" in err:
            raise Cannot("mật khẩu đã cất không mở được PDF này" if out.secret else LOCKED_PDF)
        found = re.search(r"^Pages:\s+(\d+)", info, re.MULTILINE)
        if code or not found or not int(found.group(1)):
            raise Cannot("PDF hỏng, không mở được")
        total = int(found.group(1))
        raw = os.path.join(folder, ".pdf.txt")
        code, _, _ = tool("pdftotext", *unlock, "-layout", "-enc", "UTF-8", "-l", str(MAX_PAGES), source, raw, folder=folder)
        texts: list[str] = []
        if os.path.exists(raw):
            with open(raw, encoding="utf-8", errors="replace") as fh:
                texts = fh.read(MAX_CHARS + 1).split("\f")
            os.unlink(raw)
        count = min(total, MAX_PAGES)
        texts = (texts + [""] * count)[:count]
        if code:
            out.note("không rút được chữ (file chặn chép chữ hoặc hỏng một phần), xem bằng ảnh")
        if total > MAX_PAGES:
            out.note(f"ĐÃ CẮT: file có {total} trang, chỉ đọc {MAX_PAGES} trang đầu")
        if any(t.strip() for t in texts):
            out.text("\n".join(f"--- trang {n} ---\n{t.rstrip()}" for n, t in enumerate(texts, 1)))
        thin = [n for n, t in enumerate(texts, 1) if len(re.sub(r"\s", "", t)) < SCAN_CHARS]
        done = []
        for page in thin[:MAX_IMAGES]:
            path = out.path(f".trang-{page}")
            tool("pdftoppm", *unlock, "-f", str(page), "-l", str(page), "-scale-to", "1800", "-jpeg", "-singlefile", source, path, folder=folder)
            if os.path.exists(path + ".jpg"):
                out.row["anh"].append(path + ".jpg")
                done.append(page)
        if done:
            out.note(f"trang {pages_label(done)} ít hoặc không có chữ (có thể là scan), đã xuất ảnh")
        if len(done) < len(thin):
            left = [n for n in thin if n not in done]
            out.note(f"ĐÃ CẮT: trang {pages_label(left)} cũng ít hoặc không có chữ nhưng CHƯA xuất ảnh, cần thì mở file gốc đúng trang đó")
    except Missing:
        raise Cannot("máy này chưa có poppler để đọc PDF (cài: brew install poppler)") from None


# ---------- docx, xlsx, pptx ----------

def local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def declares(data: bytes) -> bool:
    """Có DOCTYPE hay ENTITY: Office không bao giờ ghi, chỉ có trong file cố tình. Bỏ byte 0 để thấy cả XML mã UTF-16."""
    flat = data.replace(b"\0", b"")
    return b"<!DOCTYPE" in flat or b"<!ENTITY" in flat


class Office:
    def __init__(self, box: zipfile.ZipFile):
        self.box = box
        self.names = {i.filename: i for i in box.infolist()}

    def read(self, name: str, limit: int = MAX_XML_BYTES) -> bytes:
        info = self.names.get(name)
        if info is None:
            raise Cannot("file Office hỏng, thiếu phần bên trong")
        if info.file_size > limit:
            raise Cannot("bên trong file quá lớn, không mở")
        with self.box.open(info) as fh:
            return fh.read(limit + 1)[:limit]

    def xml(self, name: str) -> ET.Element:
        data = self.read(name)
        if declares(data):
            raise Cannot("file Office có khai báo lạ, không mở")
        return ET.fromstring(data)

    def rels(self, part: str) -> list[tuple[str, str, str]]:
        """[(id, loại, đường dẫn trong file)]; bỏ link ra ngoài."""
        folder, base = posixpath.split(part)
        name = posixpath.join(folder, "_rels", base + ".rels")
        if name not in self.names:
            return []
        out = []
        for rel in self.xml(name):
            target = rel.get("Target") or ""
            if rel.get("TargetMode") != "External" and target:
                path = target[1:] if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
                out.append((rel.get("Id") or "", (rel.get("Type") or "").rsplit("/", 1)[-1], path))
        return out

    def main(self) -> str:
        return next((path for _, kind, path in self.rels("") if kind == "officeDocument" and path in self.names), "")


SKIP = {"Fallback", "del", "moveFrom", "delText", "instrText", "pPr", "rPr", "tblPr", "tcPr", "trPr", "rPh"}


def emit(node: ET.Element, out: list[str]) -> None:
    """Chữ của Word và PowerPoint (hai loại dùng cùng tên thẻ), dòng bảng thành `a | b`."""
    for child in node:
        tag = local(child.tag)
        if tag in SKIP:
            continue
        if tag == "t" and not len(child):  # SmartArt cũng có thẻ t, nhưng là vỏ bọc đoạn văn bên trong
            out.append(child.text or "")
        elif tag == "tab":
            out.append("\t")
        elif tag in ("br", "cr"):
            out.append("\n")
        elif tag == "tr":
            cells = []
            for cell in child.iter():
                if local(cell.tag) == "tc":
                    inner: list[str] = []
                    emit(cell, inner)
                    cells.append(re.sub(r"\s*\n\s*", " / ", "".join(inner).strip()))
            out.append(" | ".join(cells) + "\n")
        else:
            emit(child, out)
            if tag == "p":
                out.append("\n")


def words(node: ET.Element) -> str:
    out: list[str] = []
    emit(node, out)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def media(office: Office, out: Out) -> None:
    """Ảnh nằm trong file: báo giá, bản vẽ hay được dán dạng ảnh."""
    items = [i for i in office.names.values() if re.fullmatch(r"(word|xl|ppt)/media/[^/]+", i.filename) and i.file_size >= MIN_MEDIA_BYTES]
    shown = skipped = 0
    for info in items:
        ext = posixpath.splitext(info.filename)[1][1:].lower()
        if ext not in IMAGE_EXTS or shown >= MAX_IMAGES or info.file_size > MAX_XML_BYTES:
            skipped += 1
            continue
        path = out.path(f".anh-{shown + 1}.{ext}")
        with open(path, "xb") as fh:
            fh.write(office.read(info.filename))
        try:
            image(path, out, sniff(path, path, ""))
            shown += 1
        except Cannot:
            skipped += 1
    if shown:
        out.note(f"có {shown} ảnh nằm trong file, đã xuất")
    if skipped:
        out.note(f"còn {skipped} ảnh hoặc hình vẽ trong file CHƯA xuất")
    # Chữ trong SmartArt và hộp chữ của Excel nằm ở phần riêng.
    boxes = [words(office.xml(n)) for n in sorted(office.names) if re.fullmatch(r"(word|ppt|xl)/diagrams/data\d*\.xml|xl/drawings/drawing\d*\.xml", n)]
    if any("/diagrams/data" in n for n in office.names) and not any(boxes):
        out.note("có SmartArt trong file nhưng không rút được chữ")
    if any(boxes):
        out.text("\n\n".join(b for b in boxes if b), ".hop-chu.txt")
        out.note("chữ trong SmartArt, hộp chữ xuất ở file .hop-chu.txt")
    for pattern, label in ((r"(word|ppt|xl)/charts/chart(Ex)?\d*\.xml", "biểu đồ"), (r"(word|ppt|xl)/embeddings/.+", "file nhúng")):
        count = sum(bool(re.fullmatch(pattern, n)) for n in office.names)
        if count:
            out.note(f"có {count} {label} trong file CHƯA xuất")


def docx(office: Office, out: Out) -> None:
    main = office.main()
    parts = [words(office.xml(main))]
    labels = {"header": "đầu trang", "footer": "chân trang", "footnotes": "chú thích", "endnotes": "chú thích cuối", "comments": "nhận xét"}
    seen = set()
    for _, kind, path in office.rels(main):
        if kind in labels and path in office.names:
            text = words(office.xml(path))
            if text and (kind, text) not in seen:
                seen.add((kind, text))
                parts.append(f"--- {labels[kind]} ---\n{text}")
    out.text("\n\n".join(p for p in parts if p))
    media(office, out)


def pptx(office: Office, out: Out) -> None:
    main = office.main()
    paths = {rid: path for rid, _, path in office.rels(main)}
    order = [paths.get(next((v for k, v in node.attrib.items() if k.endswith("}id")), "")) for node in office.xml(main).iter() if local(node.tag) == "sldId"]
    parts, any_text = [], False
    for number, path in enumerate(order, 1):
        if path not in office.names:
            out.note(f"slide {number} hỏng, không đọc được")
            continue
        root = office.xml(path)
        text = words(root)
        notes = [words(office.xml(p)) for _, kind, p in office.rels(path) if kind == "notesSlide" and p in office.names]
        any_text = any_text or bool(text or any(notes))
        parts.append(f"--- slide {number}{' (ẩn)' if root.get('show') == '0' else ''} ---\n{text}" + "".join(f"\n[ghi chú] {n}" for n in notes if n))
    if any_text:
        out.text("\n\n".join(parts))
    media(office, out)


BUILTIN_DATES = {14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 47}
BUILTIN_HOURS = 46  # [h]:mm:ss


def date_styles(office: Office, path: str) -> dict[int, str]:
    """Số thứ tự kiểu ô ⇒ "ngày" (ngày, giờ trong ngày) hoặc "giờ" (tổng giờ kiểu [h]:mm, có thể quá 24)."""
    if path not in office.names:
        return {}
    root = office.xml(path)
    custom = {}
    for node in root.iter():
        if local(node.tag) == "numFmt":
            bare = re.sub(r'"[^"]*"|\\.|[_*].', "", node.get("formatCode") or "")
            code = re.sub(r"\[[^\]]*\]", "", bare)
            if re.search(r"\[(h+|m+|s+)\]", bare, re.IGNORECASE):
                custom[node.get("numFmtId")] = "giờ"
            elif re.search(r"[dmyhs]", code, re.IGNORECASE) and not re.search(r"General|[#]|(?<![sS.])0", code):
                custom[node.get("numFmtId")] = "ngày"
            else:
                custom[node.get("numFmtId")] = ""
    formats = [x for node in root if local(node.tag) == "cellXfs" for x in node]
    out = {}
    for n, x in enumerate(formats):
        fmt = x.get("numFmtId") or ""
        built_in = {**dict.fromkeys(BUILTIN_DATES, "ngày"), BUILTIN_HOURS: "giờ"}.get(int(fmt) if fmt.isdigit() else -1, "")
        if custom.get(fmt, built_in):
            out[n] = custom.get(fmt, built_in)
    return out


def number(value: str, style: str, base: dt.datetime) -> str:
    try:
        num = float(value)
        if style == "giờ":
            seconds = round(abs(num) * 86400)
            text = f"{seconds // 3600}:{seconds // 60 % 60:02d}" + (f":{seconds % 60:02d}" if seconds % 60 else "")
            return "-" + text if num < 0 else text
        if not style:
            return f"{num:.15g}" if "." in value or "E" in value.upper() else value
        when = base + dt.timedelta(seconds=round(num * 86400))
    except (ValueError, OverflowError):
        return value
    if 0 <= num < 1:
        return f"{when:%H:%M}"
    return when.isoformat(" ", "minutes") if when.time() != dt.time() else when.date().isoformat()


def column(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]{0,3}", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def cell_text(cell: ET.Element, strings: list[str], dates: dict[int, str], base: dt.datetime) -> str:
    kind, value, formula = cell.get("t"), None, None
    for child in cell:
        tag = local(child.tag)
        if tag == "v":
            value = child.text
        elif tag == "f":
            formula = child.text
        elif tag == "is":
            value = words_of_string(child)
    if value is None:
        return f"={formula}" if formula else ""  # công thức chưa tính: thà hiện công thức còn hơn ô trống
    if kind == "s":
        return strings[int(value)] if value.isdigit() and int(value) < len(strings) else "(ô hỏng)"
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    if kind in ("str", "inlineStr", "e", "d"):
        return value
    style = cell.get("s") or ""
    return number(value, dates.get(int(style), "") if style.isdigit() else "", base)


def words_of_string(node: ET.Element) -> str:
    out: list[str] = []
    emit(node, out)
    return "".join(out)


class Guarded:
    """Luồng XML của một sheet: có trần dung lượng và cũng không nhận DOCTYPE, ENTITY như Office.xml."""

    def __init__(self, raw):
        self.raw, self.left, self.tail = raw, MAX_SHEET_BYTES, b""

    def read(self, size: int = -1) -> bytes:
        data = self.raw.read(size if 0 < size <= 65536 else 65536)
        self.left -= len(data)
        if self.left < 0:
            raise Cannot("sheet bung ra quá lớn, không đọc hết")
        seen = self.tail + data
        if declares(seen):
            raise Cannot("file Office có khai báo lạ, không mở")
        self.tail = seen[-32:]
        return data


def xlsx(office: Office, out: Out) -> None:
    main = office.main()
    book, rels = office.xml(main), office.rels(main)
    paths = {rid: path for rid, _, path in rels}
    one = lambda kind: next((p for _, k, p in rels if k == kind), "")  # noqa: E731
    strings = [words_of_string(si) for si in office.xml(one("sharedStrings"))] if one("sharedStrings") in office.names else []
    dates = date_styles(office, one("styles"))
    old = any(local(n.tag) == "workbookPr" and n.get("date1904") in ("1", "true") for n in book)
    base = dt.datetime(1904, 1, 1) if old else dt.datetime(1899, 12, 30)
    sheets = [n for n in book.iter() if local(n.tag) == "sheet"]
    if len(sheets) > MAX_SHEETS:
        out.note(f"ĐÃ CẮT: file có {len(sheets)} sheet, chỉ xuất {MAX_SHEETS} sheet đầu")
    empty, budget = [], MAX_CHARS
    for sheet in sheets[:MAX_SHEETS]:
        name = clean(sheet.get("name") or "sheet", 60)
        path = paths.get(next((v for k, v in sheet.attrib.items() if k.endswith("}id")), ""))
        if path not in office.names or "worksheets/" not in path:
            out.note(f"sheet “{name}” không phải bảng (biểu đồ) hoặc hỏng, bỏ qua")
            continue
        target = out.path(f".{safe_name(name)}.csv")
        rows = used = 0
        cut = False
        with office.box.open(office.names[path]) as raw, open(target, "x", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            cells = 0
            for event, node in ET.iterparse(Guarded(raw), events=("start", "end")):
                if event == "start":
                    cells += local(node.tag) == "c"
                    if cells > MAX_ROW_CELLS:
                        raise Cannot("sheet có dòng dài bất thường, không đọc")
                    continue
                if local(node.tag) != "row":
                    continue
                cells = 0
                values: list[str] = []
                for cell in node:
                    at = column(cell.get("r") or "") if cell.get("r") else len(values)
                    if at >= MAX_COLS:
                        cut = True
                        break
                    text = cell_text(cell, strings, dates, base)
                    if text:
                        values += [""] * (at + 1 - len(values))
                        values[at] = text
                    elif not cell.get("r"):
                        values.append("")
                at_row = int(node.get("r")) if (node.get("r") or "").isdigit() else rows + 1
                node.clear()
                if not any(values):
                    continue
                budget -= sum(map(len, values))
                if at_row > MAX_ROWS or budget < 0:
                    cut = True
                    break
                for _ in range(at_row - rows - 1):  # giữ đúng số dòng như trong Excel
                    writer.writerow([])
                writer.writerow(values)
                rows, used = max(at_row, rows + 1), used + 1
        if used:
            out.row["chu"].append(target)
        else:
            os.unlink(target)
        if cut:
            out.note(f"ĐÃ CẮT: sheet “{name}” dài hoặc rộng quá mức đọc, chỉ có {rows} dòng đầu, tối đa {MAX_COLS} cột")
        elif not used:
            empty.append(name)
        if sheet.get("state") in ("hidden", "veryHidden"):
            out.note(f"sheet “{name}” đang bị ẩn trong Excel")
        if any(kind == "comments" for _, kind, _ in office.rels(path)):
            out.note(f"sheet “{name}” có ghi chú gắn vào ô, chưa xuất")
    if empty:
        out.note(f"sheet trống: {', '.join(empty)}")
    media(office, out)


# ---------- file lồng: zip, eml ----------

def inner(out: Out, name: str, data: bytes, mime: str, depth: int) -> None:
    """Đọc một file nằm trong zip hoặc eml, in thành dòng kết quả riêng."""
    label = f"{out.row['ten']} > {clean(name)}"
    state = out.state
    state["files"] += 1
    state["bytes"] += len(data)
    folder = os.path.join(out.folder, f"trong-{state['files']}")
    os.mkdir(folder)
    path = os.path.join(folder, safe_name(name))
    with open(path, "xb") as fh:
        fh.write(data)
    process(path, label, mime, folder, state, depth + 1)


def unzip(box: zipfile.ZipFile, out: Out, depth: int) -> None:
    infos = [i for i in box.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not i.filename.endswith(".DS_Store")]
    if not infos:
        raise Cannot("file zip không có file nào bên trong")
    out.text("\n".join(f"{i.file_size}\t{clean(i.filename, 300)}" for i in infos))
    locked, left = 0, []
    if depth >= MAX_DEPTH:
        out.note("file nén lồng quá sâu, chỉ liệt kê tên")
        return
    for info in infos:
        if info.flag_bits & 1:
            locked += 1
            continue
        room = MAX_INNER_BYTES - out.state["bytes"]
        if out.state["files"] >= MAX_INNER or info.file_size > room:
            left.append(clean(info.filename))
            continue
        try:
            with box.open(info) as fh:
                data = fh.read(room + 1)
            if len(data) > room:
                left.append(clean(info.filename))
                continue
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, OSError, RuntimeError, ValueError):
            out.note(f"“{clean(info.filename)}” trong zip hỏng hoặc nén kiểu lạ, không mở được")
            continue
        inner(out, info.filename, data, "", depth)
    if locked == len(infos):
        raise Cannot("zip có mật khẩu, chỉ xem được tên file bên trong")
    if locked:
        out.note(f"{locked} file trong zip có mật khẩu, không mở được")
    if left:
        out.note(f"ĐÃ CẮT: {len(left)} file trong zip chưa mở vì quá nhiều hoặc quá lớn: {', '.join(left[:10])}")


def eml(source: str, out: Out, depth: int) -> None:
    with open(source, "rb") as fh:
        msg = core.parse(fh.read())
    subject, text, masked = core.readable(msg)
    heads = [f"{label}: {core.header(msg, name)}" for name, label in (("From", "Từ"), ("To", "Tới"), ("Cc", "Cc"), ("Date", "Lúc")) if core.header(msg, name)]
    if not heads and not subject:
        raise Cannot("mail lồng hỏng, không có phần đầu mail")
    names = core.attachments(msg)
    out.text("\n".join([*heads, f"Tiêu đề: {subject}", *(["File kèm: " + ", ".join(names)] if names else []), "", text]))
    if masked:
        out.note("mail bảo mật, mã và mật khẩu đã ẩn")
    elif core.holds_secret(msg):
        out.note("mail có mã hoặc mật khẩu ở phần không in ra đây, đừng mở file gốc")
    if names and depth >= MAX_DEPTH:
        out.note("mail lồng quá sâu, file kèm bên trong chỉ liệt kê tên")
        return
    for name, part in zip(names, core.file_parts(msg)):
        data = part.get_payload(decode=True)
        if not data and part.get_content_type() == "message/rfc822":
            data = part.get_payload(0).as_bytes()
        if not data:
            out.note(f"file kèm “{clean(name)}” rỗng")
        elif out.state["files"] >= MAX_INNER or out.state["bytes"] + len(data) > MAX_INNER_BYTES:
            out.note(f"ĐÃ CẮT: chưa mở “{clean(name)}” vì quá nhiều hoặc quá lớn")
        else:
            inner(out, name, data, part.get_content_type(), depth)


# ---------- nhận loại ----------

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def sniff(path: str, name: str, mime: str) -> str:
    """Loại theo nội dung file; đuôi và MIME chỉ dùng khi nội dung là chữ trơn."""
    with open(path, "rb") as fh:
        head = fh.read(4096)
    ext = os.path.splitext(name)[1][1:].lower()
    for magic, kind in ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"), (b"II*\0", "tiff"), (b"MM\0*", "tiff"), (b"{\\rtf", "rtf"),
                        (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (OLE, "ole"), (b"Rar!", "rar"), (b"7z\xbc\xaf", "7z"), (b"\x1f\x8b", "gz"),
                        (b"ID3", "video"), (b"OggS", "video"), (b"\x1aE\xdf\xa3", "video")):
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF":
        return "webp" if head[8:12] == b"WEBP" else "video"
    if head[4:8] == b"ftyp":
        return "heic" if head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"hevc", b"avif") else "video"
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"BM") and ext == "bmp":
        return "bmp"
    if mime == "message/rfc822" or ext == "eml":
        return "eml"
    if ext in ("html", "htm") or mime == "text/html":
        return "html"
    return "text"


def ole_kind(path: str) -> str:
    with open(path, "rb") as fh:
        data = fh.read()
    has = lambda name: name.encode("utf-16-le") in data  # noqa: E731
    if has("EncryptedPackage"):
        raise Cannot("file Office có mật khẩu")
    for stream, kind in (("__substg1.0_", "msg"), ("WordDocument", "doc"), ("PowerPoint Document", "ppt"), ("Workbook", "xls"), ("Book", "xls")):
        if has(stream):
            return kind
    raise Cannot("file kiểu Office cũ nhưng không nhận ra loại, có thể đã hỏng")


def plain(source: str, out: Out, html: bool) -> None:
    with open(source, "rb") as fh:
        raw = fh.read(MAX_CHARS * 4 + 1)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", "replace")
    elif b"\0" in raw[:65536]:
        ext = os.path.splitext(out.base)[1]
        raise Cannot(f"loại file {ext or 'không có đuôi'} chưa đọc được")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as err:
            if len(raw) > MAX_CHARS * 4 and err.start >= len(raw) - 3:  # hỏng ở ký tự cuối do mình cắt ngang
                text = raw[:err.start].decode("utf-8-sig")
            else:
                text = unicodedata.normalize("NFC", raw.decode("cp1258", "replace"))  # Excel, Windows tiếng Việt cũ
                out.note("chữ không phải UTF-8, đọc theo bảng mã Windows tiếng Việt, có thể sai dấu")
    out.text(core.tidy(core.html_text(text)) if html else text)


def legacy(kind: str, source: str, out: Out) -> None:
    """Loại cũ, đọc bằng công cụ của macOS hoặc LibreOffice."""
    folder = out.folder
    fail = f"không đổi được file .{kind} (hỏng hoặc có mật khẩu)"
    try:
        if kind in ("doc", "rtf", "odt"):
            try:
                code, text, _ = tool("textutil", "-convert", "txt", "-format", kind, "-encoding", "UTF-8", "-stdout", source, folder=folder, limit=MAX_CHARS * 4)
                if code:
                    raise Cannot(fail)
            except Missing:
                found = soffice(source, "txt:Text (encoded):UTF8", kind, folder)
                if not found:
                    raise Cannot(fail) from None
                with open(found[0], encoding="utf-8", errors="replace") as fh:
                    text = fh.read(MAX_CHARS + 1)
            out.text(text.removeprefix("\ufeff"))
            out.note(f"file .{kind} chỉ xuất phần chữ; ảnh bên trong, nếu có, CHƯA xuất")
        elif kind in ("xls", "xlsb", "ods"):
            # Bộ lọc như `zg xem`: dấu phẩy, nháy kép, UTF-8; -1 ở cuối = mỗi sheet một file.
            found = soffice(source, "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,false,false,false,-1", kind, folder)
            if not found:
                raise Cannot(fail)
            if len(found) > MAX_SHEETS:
                out.note(f"ĐÃ CẮT: file có {len(found)} sheet, chỉ xuất {MAX_SHEETS} sheet đầu")
            for path in found[:MAX_SHEETS]:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    sheet = re.sub(r"^\.vao-|\.csv$", "", os.path.basename(path))
                    out.text(fh.read(MAX_CHARS + 1), f".{safe_name(sheet)}.csv")
        else:
            found = soffice(source, "pdf", kind, folder)
            if not found:
                raise Cannot(fail)
            pdf(found[0], out)
    except Missing as err:
        raise Cannot(f"máy này chưa có {err} để đọc file .{kind}") from None
    finally:
        for name in (".lo", ".lo-ra"):
            shutil.rmtree(os.path.join(folder, name), ignore_errors=True)


def zipped(source: str, out: Out, depth: int) -> str:
    """docx, xlsx, pptx, odt… đều là zip. Trả về loại."""
    with zipfile.ZipFile(source) as box:
        infos = box.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Cannot(f"file nén có {len(infos)} mục bên trong, quá nhiều, không mở")
        office = Office(box)
        main = office.main() if "_rels/.rels" in office.names else ""
        kind = {"word": "docx", "xl": "xlsx", "ppt": "pptx"}.get(main.split("/", 1)[0], "")
        if kind == "xlsx" and main.endswith(".bin"):
            kind = "xlsb"
        if not kind and "mimetype" in office.names:
            kind = {"text": "odt", "spreadsheet": "ods", "presentation": "odp"}.get(office.read("mimetype", 200).decode("ascii", "replace").rsplit(".", 1)[-1], "")
        out.row["loai"] = kind or "zip"
        if not kind:
            unzip(box, out, depth)
            return "zip"
        if sum(i.file_size for i in infos) > MAX_OFFICE_BYTES:
            raise Cannot("bên trong file bung ra quá lớn (có thể là zip bomb), không mở")
        if kind in ("docx", "xlsx", "pptx"):
            {"docx": docx, "xlsx": xlsx, "pptx": pptx}[kind](office, out)
            return kind
    legacy(kind, source, out)
    return kind


def process(path: str, name: str, mime: str, folder: str, state: dict, depth: int = 0) -> None:
    out = Out(folder, name, path, state)
    out.secret = state.get("mat_khau", "") if not depth else ""  # chỉ cho chính file kèm, không cho file bên trong nó
    row = out.row
    try:
        if not os.path.getsize(path):
            raise Cannot("file rỗng (0 byte)")
        kind = row["loai"] = sniff(path, name, mime)
        if kind == "ole":
            kind = row["loai"] = ole_kind(path)
        if kind in UNSUPPORTED:
            raise Cannot(f"{UNSUPPORTED[kind]}: chưa đọc được loại này")
        if kind == "zip":
            zipped(path, out, depth)
        elif kind == "pdf":
            pdf(path, out)
        elif kind == "eml":
            eml(path, out, depth)
        elif kind in IMAGE_EXTS:
            image(path, out, kind)
        elif kind in ("text", "html"):
            plain(path, out, kind == "html")
        else:
            legacy(kind, path, out)
        if not (row["chu"] or row["anh"]):
            raise Cannot("mở được nhưng không thấy chữ hay ảnh nào bên trong")
    except Cannot as err:
        row["loi"] = str(err)
    except (zipfile.BadZipFile, ET.ParseError, zlib.error, EOFError, NotImplementedError, RecursionError, UnicodeError, LookupError, ValueError, RuntimeError):
        row["loi"] = "file hỏng hoặc sai định dạng, không đọc được" + (" hết" if row["chu"] or row["anh"] else "")
    except MemoryError:
        row["loi"] = "file cần quá nhiều bộ nhớ, dừng"
    except OSError as err:
        row["loi"] = f"lỗi khi đọc file ({type(err).__name__})"
    ext = os.path.splitext(name)[1][1:].lower()
    known = {"jpeg": "jpg", "tif": "tiff", "heif": "heic", "docm": "docx", "dotx": "docx", "xlsm": "xlsx", "pptm": "pptx", "ppsx": "pptx", "htm": "html"}
    if ext in {"pdf", "docx", "xlsx", "pptx", "doc", "xls", "ppt", "jpg", "jpeg", "png", "zip"} and row["loai"] and known.get(ext, ext) != row["loai"]:
        out.note(f"đuôi .{ext} nhưng nội dung là {'chữ trơn' if row['loai'] == 'text' else row['loai']}")
    print(json.dumps(row, ensure_ascii=False), flush=True)


def main() -> int:
    os.umask(0o077)
    for limit, value in ((resource.RLIMIT_CPU, CPU_SECONDS), (resource.RLIMIT_FSIZE, MAX_FILE_BYTES), (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(limit, (value, value))
    sys.stdout.reconfigure(encoding="utf-8")
    path, name, mime, folder = sys.argv[1:5]
    secret = sys.stdin.readline().rstrip("\n")  # mgw đưa qua ống, không qua tham số hay env
    process(path, name, mime, folder, {"files": 0, "bytes": 0, "mat_khau": secret})
    return 0


if __name__ == "__main__":
    sys.exit(main())
