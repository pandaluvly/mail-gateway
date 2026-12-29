"""Test `mgw xem` với file bịa dựng ngay trong test. Tiến trình con chạy thật; API giả."""
import base64
import contextlib
import email.message
import email.policy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from unittest import mock

from mailgw import core
from tools import file_mk, xem

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_loader = importlib.machinery.SourceFileLoader("mgw", os.path.join(ROOT, "tools", "mgw"))
mgw = importlib.util.module_from_spec(importlib.util.spec_from_loader("mgw", _loader))
_loader.exec_module(mgw)

need = lambda *tools: unittest.skipUnless(all(shutil.which(t, path=xem.PATH) for t in tools), "máy thiếu " + ", ".join(tools))  # noqa: E731
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
LONG = "Bao gia tiec cuoi nam cho cong ty Hoa Mai, gom san khau, am thanh, anh sang va nhan su phuc vu tai cho trong hai ngay cuoi thang."


def zipped(parts: dict, method=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as box:
        for name, data in parts.items():
            box.writestr(name, data)
    return out.getvalue()


def rels(*items) -> str:
    return "<Relationships>" + "".join(f'<Relationship Id="r{n}" Type="{OFFICE}/{kind}" Target="{target}"{extra}/>'
                                       for n, (kind, target, extra) in enumerate(items, 1)) + "</Relationships>"


def docx(body: str, extra=None, links=()) -> bytes:
    return zipped({"_rels/.rels": rels(("officeDocument", "word/document.xml", "")), "word/_rels/document.xml.rels": rels(*links),
                   "word/document.xml": f'<w:document xmlns:w="w"><w:body>{body}</w:body></w:document>', **(extra or {})})


def para(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def xlsx(sheets: dict, strings=(), extra=None) -> bytes:
    """sheets: tên → (thuộc tính thêm, XML các dòng)."""
    listing = "".join(f'<sheet name="{name}" sheetId="{n}" r:id="r{n}" {attrs}/>' for n, (name, (attrs, _)) in enumerate(sheets.items(), 1))
    links = [("worksheet", f"worksheets/s{n}.xml", "") for n in range(1, len(sheets) + 1)] + [("sharedStrings", "sharedStrings.xml", ""), ("styles", "styles.xml", "")]
    return zipped({
        "_rels/.rels": rels(("officeDocument", "xl/workbook.xml", "")), "xl/_rels/workbook.xml.rels": rels(*links),
        "xl/workbook.xml": f'<workbook xmlns:r="{OFFICE}"><sheets>{listing}</sheets></workbook>',
        "xl/sharedStrings.xml": "<sst>" + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>",
        "xl/styles.xml": '<styleSheet><numFmts><numFmt numFmtId="164" formatCode="dd/mm/yyyy hh:mm"/><numFmt numFmtId="166" formatCode="[h]:mm"/><numFmt numFmtId="167" formatCode="hh:mm:ss.0"/><numFmt numFmtId="165" formatCode="#,##0&quot;đ&quot;"/></numFmts>'
                         '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="165"/><xf numFmtId="166"/><xf numFmtId="46"/><xf numFmtId="167"/></cellXfs></styleSheet>',
        **{f"xl/worksheets/s{n}.xml": f"<worksheet><sheetData>{rows}</sheetData></worksheet>" for n, (_, rows) in enumerate(sheets.values(), 1)}, **(extra or {})})


def pptx() -> bytes:
    return zipped({"_rels/.rels": rels(("officeDocument", "ppt/presentation.xml", "")),
                   "ppt/_rels/presentation.xml.rels": rels(("slide", "slides/slide9.xml", ""), ("slide", "slides/slide1.xml", "")),
                   "ppt/presentation.xml": f'<p xmlns:r="{OFFICE}"><sldIdLst><sldId r:id="r2"/><sldId r:id="r1"/></sldIdLst></p>',
                   "ppt/slides/slide1.xml": '<s xmlns:a="a"><a:p><a:r><a:t>Trang mở đầu</a:t></a:r></a:p></s>',
                   "ppt/slides/slide9.xml": '<s xmlns:a="a" show="0"><a:tbl><a:tr><a:tc><a:p><a:r><a:t>Gói A</a:t></a:r></a:p></a:tc><a:tc><a:p><a:r><a:t>5 triệu</a:t></a:r></a:p></a:tc></a:tr></a:tbl></s>',
                   "ppt/slides/_rels/slide9.xml.rels": rels(("notesSlide", "../notesSlides/n1.xml", "")),
                   "ppt/notesSlides/n1.xml": '<n xmlns:a="a"><a:p><a:r><a:t>nhớ nói giá</a:t></a:r></a:p></n>'})


def png(width=40, height=30, noise=False, bits=8) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    line = b"\0" * (width // 8) if bits == 1 else os.urandom(width * 3) if noise else b"\xc0\x30\x30" * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bits, 0 if bits == 1 else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + line) * height)) + chunk(b"IEND", b""))


def pdf(pages: list, encrypt=False) -> bytes:
    """Mỗi phần tử là chữ của một trang; rỗng = trang scan (chỉ có hình vẽ)."""
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(len(pages)))
    objects = ["<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Count {len(pages)}/Kids[{kids}]>>", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for n, text in enumerate(pages):
        stream = f"BT /F1 8 Tf 20 100 Td ({text}) Tj ET" if text else "20 20 200 100 re f"
        objects += [f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 200]/Contents {5 + 2 * n} 0 R/Resources<</Font<</F1 3 0 R>>>>>>",
                    f"<</Length {len(stream)}>>stream\n{stream}\nendstream"]
    if encrypt:
        objects.append(f"<</Filter/Standard/V 1/R 2/P -4/O<{'11' * 32}>/U<{'22' * 32}>>>")
    out, at = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    table = "".join(f"{pos:010d} 00000 n \n" for pos in at)
    extra = f"/Encrypt {len(objects)} 0 R/ID[<{'33' * 16}><{'33' * 16}>]" if encrypt else ""
    return out + f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer<</Size {len(objects) + 1}/Root 1 0 R{extra}>>\nstartxref\n{len(out)}\n%%EOF".encode()


def rc4(key: bytes, data: bytes) -> bytes:
    box, j, out = list(range(256)), 0, bytearray()
    for i in range(256):
        j = (j + box[i] + key[i % len(key)]) % 256
        box[i], box[j] = box[j], box[i]
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + box[i]) % 256
        box[i], box[j] = box[j], box[i]
        out.append(byte ^ box[(box[i] + box[j]) % 256])
    return bytes(out)


def locked_pdf(text: str, password: str) -> bytes:
    """PDF một trang khoá thật (RC4 40 bit, chuẩn PDF 1.4 kiểu R2), không cần thư viện ngoài. text rỗng = trang scan."""
    pad = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")
    user, ident = (password.encode() + pad)[:32], b"\x33" * 16
    owner = rc4(hashlib.md5(user).digest()[:5], user)
    key = hashlib.md5(user + owner + struct.pack("<i", -4) + ident).digest()[:5]
    stream = rc4(hashlib.md5(key + b"\x05\0\0\0\0").digest()[:10], (f"BT /F1 8 Tf 20 100 Td ({text}) Tj ET" if text else "20 20 200 100 re f").encode())
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count 1/Kids[4 0 R]>>", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 200]/Contents 5 0 R/Resources<</Font<</F1 3 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
               b"<</Filter/Standard/V 1/R 2/P -4/O<%s>/U<%s>>>" % (owner.hex().encode(), rc4(key, pad).hex().encode())]
    out, at = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    table = "".join(f"{pos:010d} 00000 n \n" for pos in at).encode()
    return out + b"xref\n0 7\n0000000000 65535 f \n" + table + b"trailer<</Size 7/Root 1 0 R/Encrypt 6 0 R/ID[<%s><%s>]>>\nstartxref\n%d\n%%%%EOF" % (
        ident.hex().encode(), ident.hex().encode(), len(out))


def eml(subject="Hợp đồng", body="Nội dung mail lồng", files=()) -> bytes:
    msg = email.message.EmailMessage(policy=email.policy.SMTP)
    msg["From"], msg["To"], msg["Subject"] = "Lan <lan@x.test>", "me@pandify.test", subject
    msg.set_content(body)
    for name, data in files:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return msg.as_bytes()


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        patch = mock.patch.object(tempfile, "gettempdir", lambda: self.temp)
        patch.start()
        self.addCleanup(patch.stop)
        self.reapers = []
        self.sender = "Ngân hàng <Sao-Ke@bank.test>"
        self.secrets = {}
        keychain = mock.patch.object(file_mk, "get", lambda who: self.secrets.get(who, ""))  # không đụng keychain thật
        keychain.start()
        self.addCleanup(keychain.stop)
        real = xem.delete_later
        later = mock.patch.object(xem, "delete_later", lambda *a, **k: self.reapers.append(real(*a, **k)))
        later.start()
        self.addCleanup(later.stop)
        self.addCleanup(lambda: [(p.kill(), p.wait()) for p in self.reapers])

    def view(self, *files, so=None, mime="application/octet-stream"):
        """Chạy cả lệnh với API giả. files: (tên, dữ liệu)."""
        self.calls = []

        def call(cmd, args):
            self.calls.append((cmd, args))
            if cmd == "doc":
                return {"mail": {"file_kem": [name for name, _ in files], "tu": self.sender}}
            name, data = files[args["so"] - 1]
            if isinstance(data, str):
                return {"error": data}
            return {"hop": "a", "ten": name, "loai": mime, "co": len(data), "du_lieu": base64.b64encode(data).decode()}
        return xem.run(["a", "5", *([str(so)] if so else [])], call, lambda got, sub: mgw.save_file(got, sub, 0o600))

    def one(self, name, data, **kwargs):
        return self.view((name, data), **kwargs)["file"][0]

    def read(self, path):
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()

    def reason(self, name, data, **kwargs):
        """File không đọc được: phải có lý do, có trong `loi` và lệnh báo lỗi."""
        result = self.view((name, data), **kwargs)
        row = result["file"][0]
        self.assertEqual((row["chu"], row["anh"]), ([], []))
        self.assertIn(row["loi"], result["error"])
        self.assertTrue(result["loi"])
        return row["loi"]


class Loai(Base):
    def test_docx(self):
        body = (para("Kính gửi anh") + "<w:tbl><w:tr><w:tc>" + para("Loa") + "</w:tc><w:tc>" + para("5.000.000đ") + "</w:tc></w:tr></w:tbl>"
                + "<w:p><w:del><w:r><w:delText>bỏ</w:delText></w:r></w:del><w:r><w:t>giữ</w:t><w:tab/><w:t>lại</w:t></w:r></w:p>")
        row = self.one("bao gia.docx", docx(body, {"word/header1.xml": f'<w:hdr xmlns:w="w">{para("Công ty Hoa Mai")}</w:hdr>'}, [("header", "header1.xml", "")]))
        text = self.read(row["chu"][0])
        self.assertIn("Kính gửi anh\nLoa | 5.000.000đ\ngiữ\tlại", text)
        self.assertIn("Công ty Hoa Mai", text)
        self.assertNotIn("bỏ", text)
        self.assertNotIn("loi", row)

    def test_docx_chi_co_anh(self):
        row = self.one("scan.docx", docx("<w:p/>", {"word/media/image1.png": png(4000, 90, noise=True)}))
        self.assertEqual((row["chu"], len(row["anh"])), ([], 1))

    def test_xlsx(self):
        rows = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>Ngày, giờ</t></is></c></row>'
                '<row r="3"><c r="A3" s="3"><v>5000000</v></c><c r="B3" s="1"><v>46385</v></c><c r="C3" s="2"><v>46385.8125</v></c><c r="D3"><v>0.30000000000000004</v></c>'
                '<c r="E3"><f>SUM(A1:A2)</f></c><c r="F3" t="b"><v>1</v></c></row>')
        row = self.one("gia.xlsx", xlsx({"Báo giá": ("", rows), "../../x": ('state="hidden"', '<row r="1"><c r="A1"><v>7</v></c></row>'), "Trống": ("", "")}, ["Hạng mục"]))
        self.assertEqual(len(row["chu"]), 2)
        self.assertEqual(self.read(row["chu"][0]).splitlines(), ['Hạng mục,,"Ngày, giờ"', "", "5000000,2026-12-29,2026-12-29 19:30,0.3,=SUM(A1:A2),TRUE"])
        self.assertTrue(row["chu"][0].endswith("Báo giá.csv"))
        self.assertEqual(os.path.dirname(row["chu"][1]), os.path.dirname(row["goc"]))
        self.assertIn("bị ẩn", " ".join(row["luu_y"]))
        self.assertIn("sheet trống: Trống", row["luu_y"])

    def test_xlsx_tong_gio(self):
        rows = "".join(f'<c r="{c}1" s="{s}"><v>{v}</v></c>' for c, s, v in (("A", 4, 1.0625), ("B", 5, 2.5), ("C", 6, 0.5), ("D", 4, 0)))
        row = self.one("cong.xlsx", xlsx({"S": ("", f'<row r="1">{rows}</row>')}))
        self.assertEqual(self.read(row["chu"][0]).strip(), "25:30,60:00,12:00,0:00")

    def test_office_bao_phan_chua_xuat(self):
        row = self.one("a.xlsx", xlsx({"S": ("", '<row r="1"><c r="A1"><v>1</v></c></row>')}, extra={
            "xl/drawings/drawing1.xml": '<d xmlns:a="a"><a:p><a:r><a:t>ghi trong hộp</a:t></a:r></a:p></d>', "xl/charts/chart1.xml": "<c/>", "xl/charts/chartEx1.xml": "<c/>", "xl/embeddings/o.bin": "x"}))
        self.assertIn("ghi trong hộp", self.read(row["chu"][1]))
        self.assertIn("có 2 biểu đồ trong file CHƯA xuất", row["luu_y"])
        self.assertIn("có 1 file nhúng trong file CHƯA xuất", row["luu_y"])
        art = '<d:dataModel xmlns:d="d" xmlns:a="a"><d:pt><d:t><a:bodyPr/><a:p><a:r><a:t>Bước một</a:t></a:r></a:p></d:t></d:pt></d:dataModel>'
        row = self.one("a.docx", docx(para("x"), {"word/diagrams/data1.xml": art}))
        self.assertIn("Bước một", self.read(row["chu"][1]))
        row = self.one("a.docx", docx(para("x"), {"word/diagrams/data1.xml": "<d/>"}))
        self.assertIn("SmartArt", " ".join(row["luu_y"]))

    def test_xlsx_dai_bao_da_cat(self):
        row = self.one("dai.xlsx", xlsx({"S": ("", '<row r="1"><c r="A1"><v>1</v></c></row><row r="900000"><c r="A900000"><v>2</v></c></row>')}))
        self.assertEqual(self.read(row["chu"][0]).split(), ["1"])
        self.assertIn("ĐÃ CẮT", " ".join(row["luu_y"]))

    def test_pptx_dung_thu_tu(self):
        text = self.read(self.one("gt.pptx", pptx())["chu"][0])
        self.assertEqual(text, "--- slide 1 ---\nTrang mở đầu\n\n--- slide 2 (ẩn) ---\nGói A | 5 triệu\n[ghi chú] nhớ nói giá")

    def test_chu_tron(self):
        for name, data, expect in (("a.csv", "tên,giá\nLoa,5".encode("utf-8-sig"), "tên,giá\nLoa,5"), ("a.txt", "chào".encode("utf-16"), "chào"),
                                   ("hoadon.xml", "<Tien>5</Tien>".encode(), "<Tien>5</Tien>"), ("a.html", b"<style>x</style><p>Xin</p><p>nghe</p>", "Xin\nnghe")):
            self.assertEqual(self.read(self.one(name, data)["chu"][0]).replace("\n\n", "\n"), expect, name)
        old = self.one("cu.txt", "Giá c\u01b0\u0303".encode("cp1258"))
        self.assertIn("có thể sai dấu", old["luu_y"][0])

    @need("pdftotext", "pdftoppm")
    def test_pdf_chu(self):
        row = self.one("a.pdf", pdf([LONG, LONG]))
        self.assertIn("--- trang 2 ---", self.read(row["chu"][0]))
        self.assertIn("Hoa Mai", self.read(row["chu"][0]))
        self.assertEqual((row["anh"], row["luu_y"]), ([], []))

    @need("pdftotext", "pdftoppm")
    def test_pdf_scan_xuat_anh_va_bao_da_cat(self):
        row = self.one("scan.pdf", pdf([""] * 13))
        self.assertEqual((row["chu"], len(row["anh"])), ([], 10))
        with open(row["anh"][0], "rb") as fh:
            self.assertEqual(fh.read(3), b"\xff\xd8\xff")
        self.assertIn("ĐÃ CẮT: trang 11–13", " ".join(row["luu_y"]))

    @need("pdftotext", "pdftoppm")
    def test_pdf_lan_trang_scan(self):
        row = self.one("lan.pdf", pdf([LONG, "", LONG]))
        self.assertEqual((len(row["chu"]), len(row["anh"])), (1, 1))
        self.assertTrue(row["anh"][0].endswith("trang-2.jpg"))

    @need("sips")
    def test_anh(self):
        small = self.one("logo.png", png())
        self.assertEqual(small["anh"], [small["goc"]])
        big = self.one("to.png", png(3000, 1000, noise=True))
        self.assertNotEqual(big["anh"], [big["goc"]])
        size = subprocess.run(["sips", "-g", "pixelWidth", big["anh"][0]], capture_output=True, text=True).stdout
        self.assertIn("pixelWidth: 2000", size)

    def test_zip_va_file_long(self):
        inside = zipped({"sau/ghi chu.txt": "chào", "x.docx": docx(para("trong zip"))})
        result = self.view(("bo.zip", zipped({"a.txt": "một", "con.zip": inside, "__MACOSX/a": "rác"})))
        names = [row["ten"] for row in result["file"]]
        self.assertEqual(names[0], "bo.zip")
        self.assertEqual(set(names[1:]), {"bo.zip > a.txt", "bo.zip > con.zip", "bo.zip > con.zip > sau/ghi chu.txt", "bo.zip > con.zip > x.docx"})
        self.assertIn("a.txt", self.read(result["file"][0]["chu"][0]))
        self.assertIn("trong zip", "".join(self.read(p) for row in result["file"] for p in row["chu"]))

    def test_eml(self):
        result = self.view(("thu.eml", eml(files=[("a.txt", "file trong mail".encode())])))
        text = self.read(result["file"][0]["chu"][0])
        self.assertIn("Tiêu đề: Hợp đồng", text)
        self.assertIn("Nội dung mail lồng", text)
        self.assertEqual(self.read(result["file"][1]["chu"][0]), "file trong mail")
        secret = self.one("ma.eml", eml("Mã xác minh", "Mã xác minh của bạn là 482913"))
        self.assertNotIn("482913", self.read(secret["chu"][0]))
        self.assertEqual(self.one("Trả lời", eml(), mime="message/rfc822")["loai"], "eml")  # mail lồng thường không có đuôi


class LoaiCu(Base):
    @need("textutil")
    def test_doc_rtf_odt(self):
        source = os.path.join(self.temp, "g.txt")
        with open(source, "w", encoding="utf-8") as fh:
            fh.write("Chào anh Khang")
        for kind in ("doc", "rtf", "odt"):
            target = os.path.join(self.temp, "g." + kind)
            subprocess.run(["textutil", "-convert", kind, "-inputencoding", "UTF-8", "-encoding", "UTF-8", "-output", target, source], check=True)
            with open(target, "rb") as fh:
                row = self.one("g." + kind, fh.read())
            self.assertEqual((row["loai"], self.read(row["chu"][0]).strip()), (kind, "Chào anh Khang"))
    def sheets(self, kind):
        table = lambda name, value: f'<table:table table:name="{name}"><table:table-row><table:table-cell office:value-type="string"><text:p>{value}</text:p></table:table-cell></table:table-row></table:table>'  # noqa: E731
        ns = " ".join(f'xmlns:{n}="urn:oasis:names:tc:opendocument:xmlns:{n}:1.0"' for n in ("office", "table", "text"))
        with open(os.path.join(self.temp, "h.fods"), "w", encoding="utf-8") as fh:
            fh.write(f'<?xml version="1.0"?><office:document {ns} office:mimetype="application/vnd.oasis.opendocument.spreadsheet"><office:body>'
                     f'<office:spreadsheet>{table("Một", "bảy")}{table("Hai", "tám")}</office:spreadsheet></office:body></office:document>')
        subprocess.run(["soffice", f"-env:UserInstallation=file://{self.temp}/lo", "--headless", "--convert-to", kind, "--outdir", self.temp,
                        os.path.join(self.temp, "h.fods")], check=True, capture_output=True)
        with open(os.path.join(self.temp, "h." + kind), "rb") as fh:
            row = self.one("h." + kind, fh.read())
        self.assertEqual((row["loai"], sorted(self.read(p).strip() for p in row["chu"])), (kind, ["bảy", "tám"]), row)

    @need("soffice")
    def test_xls(self):
        self.sheets("xls")

    @need("soffice")
    def test_ods(self):
        self.sheets("ods")

    @need("soffice", "pdftotext")
    def test_ppt(self):
        ns = " ".join(f'xmlns:{n}="urn:oasis:names:tc:opendocument:xmlns:{v}:1.0"' for n, v in
                      (("office", "office"), ("draw", "drawing"), ("text", "text"), ("svg", "svg-compatible")))
        with open(os.path.join(self.temp, "p.fodp"), "w", encoding="utf-8") as fh:
            fh.write(f'<?xml version="1.0"?><office:document {ns} office:mimetype="application/vnd.oasis.opendocument.presentation"><office:body><office:presentation>'
                     '<draw:page><draw:frame svg:width="15cm" svg:height="3cm" svg:x="1cm" svg:y="1cm"><draw:text-box><text:p>Goi thau san khau</text:p>'
                     "</draw:text-box></draw:frame></draw:page></office:presentation></office:body></office:document>")
        subprocess.run(["soffice", f"-env:UserInstallation=file://{self.temp}/lo", "--headless", "--convert-to", "ppt", "--outdir", self.temp,
                        os.path.join(self.temp, "p.fodp")], check=True, capture_output=True)
        with open(os.path.join(self.temp, "p.ppt"), "rb") as fh:
            row = self.one("p.ppt", fh.read())
        self.assertEqual(row["loai"], "ppt")
        self.assertIn("Goi thau san khau", self.read(row["chu"][0]))


class CaLoi(Base):
    def test_ly_do(self):
        locked = bytearray(zipped({"a.txt": "x"}))
        locked[6] |= 1
        locked[locked.index(b"PK\x01\x02") + 8] |= 1
        broken = docx(para("x"))
        result = self.one("khoa.zip", bytes(locked))
        self.assertIn("có mật khẩu", result["loi"])
        self.assertIn("a.txt", self.read(result["chu"][0]))
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600
        for name, data, expect in (("rong.pdf", b"", "rỗng"), ("k.docx", ole + "EncryptedPackage".encode("utf-16-le"), "có mật khẩu"), ("la.xls", ole, "hỏng"),
                                   ("h.docx", broken[:len(broken) // 2], "hỏng"), ("h.docx", docx("<w:p>"), "hỏng"), ("x.rar", b"Rar!\x1a\x07\0", "chưa đọc được"),
                                   ("x.7z", b"7z\xbc\xaf\x27\x1c", "chưa đọc được"), ("x.exe", b"MZ\0\0\0", ".exe"), ("trong.docx", docx("<w:p/>"), "không thấy chữ"),
                                   ("m.msg", ole + "__substg1.0_".encode("utf-16-le"), "Outlook"), ("v.mp4", b"\0\0\0\x18ftypisom", "video"),
                                   ("trang.txt", b"  \n ", "không thấy chữ"), ("rong.zip", zipped({}), "không có file nào")):
            self.assertIn(expect, self.reason(name, data), name)

    @need("pdfinfo")
    def test_pdf_khoa_va_hong(self):
        self.assertIn("mật khẩu", self.reason("k.pdf", pdf([LONG], encrypt=True)))
        self.assertIn("hỏng", self.reason("h.pdf", b"%PDF-1.4\nrac"))

    @need("sips")
    def test_anh_hong_va_anh_bom(self):
        self.assertIn("hỏng", self.reason("h.png", b"\x89PNG\r\n\x1a\nrac"))
        self.assertIn("quá lớn", self.reason("bom.png", png(12000, 12000, bits=1)))

    def test_zip_bomb(self):
        zeros = b"\0" * (60 * 1024 * 1024)
        big = zipped({"_rels/.rels": rels(("officeDocument", "word/document.xml", "")), "word/document.xml": zeros})
        self.assertIn("quá lớn", self.reason("bom.docx", big))
        result = self.view(("bom.zip", zipped({f"{n}.txt": zeros for n in range(4)})))
        self.assertIn("ĐÃ CẮT: 2 file", " ".join(result["file"][0]["luu_y"]))
        many = self.view(("nhieu.zip", zipped({f"{n}.txt": "x" for n in range(60)})))
        self.assertIn("ĐÃ CẮT: 20 file", " ".join(many["file"][0]["luu_y"]))
        self.assertEqual(len(many["file"]), 41)
        self.assertIn("quá nhiều", self.reason("muc.zip", zipped({str(n): "" for n in range(5001)}, zipfile.ZIP_STORED)))

    def test_xml_mo_rong_thuc_the(self):
        evil = '<!DOCTYPE w [<!ENTITY a SYSTEM "file:///etc/passwd">]><w:document xmlns:w="w"><w:p><w:t>&a;</w:t></w:p></w:document>'
        self.assertIn("khai báo lạ", self.reason("e.docx", docx("", {"word/document.xml": evil})))
        self.assertIn("khai báo lạ", self.reason("e.docx", docx("", {"word/document.xml": evil.encode("utf-16")})))
        sheet = '<!DOCTYPE w [<!ENTITY a "x">]><worksheet><sheetData><row r="1"><c r="A1"><v>1</v></c></row></sheetData></worksheet>'
        self.assertIn("khai báo lạ", self.one("e.xlsx", xlsx({"S": ("", "")}, extra={"xl/worksheets/s1.xml": sheet}))["loi"])
        long = '<row r="1">' + "<c/>" * 20_000 + "</row>"
        self.assertIn("dài bất thường", self.one("d.xlsx", xlsx({"S": ("", long)}))["loi"])

    def test_ten_file_khong_thoat_ra_ngoai(self):
        result = self.view(("../../../xau.txt", b"mot"), ("z.zip", zipped({"../../../../xau2.txt": "hai", "/etc/xau3.txt": "ba", "..": "bon"})), ("\x1b[31m\u202egnp.txt", b"nam"))
        inside = os.path.join(xem.root(), "")
        for row in result["file"]:
            for path in [row["goc"], *row["chu"]]:
                self.assertTrue(os.path.realpath(path).startswith(inside), path)
            self.assertTrue(row["ten"].isprintable(), row["ten"])
        self.assertEqual(len(result["file"]), 6)
        self.assertEqual(os.listdir(self.temp), [os.path.basename(xem.root())])

    def test_duoi_gia(self):
        self.assertIn("đuôi .pdf nhưng nội dung là docx", self.one("a.pdf", docx(para("x")))["luu_y"])

    def test_mot_file_loi_khong_lam_mat_file_khac(self):
        result = self.view(("a.txt", b"mot"), ("b.pdf", "file quá 15 MB"), ("c.rar", b"Rar!"))
        self.assertNotIn("error", result)
        self.assertEqual([r["so"] for r in result["file"]], [1, 3])
        self.assertEqual(len(result["loi"]), 2)
        self.assertIn("quá 15 MB", result["loi"][0])


    def test_gateway_ban_thi_thu_lai(self):
        replies = [{"error": "đang có lượt khác, thử lại sau vài giây"}, {"ten": "a.txt", "loai": "x/y", "du_lieu": base64.b64encode(b"chao").decode()}]
        with mock.patch.object(xem.time, "sleep") as sleep:
            result = xem.run(["a", "5", "1"], lambda cmd, args: replies.pop(0), lambda got, sub: mgw.save_file(got, sub, 0o600))
        self.assertIn(mock.call(3), sleep.mock_calls)
        self.assertNotIn("error", result)


class CoMatKhau(Base):
    @need("pdfinfo", "pdftotext", "pdftoppm")
    def test_mo_bang_mat_khau_da_cat(self):
        self.secrets = {"sao-ke@bank.test": "Mk 'la\"$1"}
        row = self.one("sk.pdf", locked_pdf(LONG, "Mk 'la\"$1"))
        self.assertNotIn("loi", row)
        self.assertIn("Bao gia tiec cuoi nam", self.read(row["chu"][0]))
        scan = self.one("sk.pdf", locked_pdf("", "Mk 'la\"$1"), so=1)
        self.assertEqual(len(scan["anh"]), 1)

    @need("pdfinfo")
    def test_chua_cat_thi_chi_cach_khong_lo_mat_khau(self):
        loi = self.reason("sk.pdf", locked_pdf(LONG, "BIMAT99"))
        self.assertIn("mgw mk them sao-ke@bank.test", loi)
        self.assertIn("Terminal", loi)
        self.secrets = {"sao-ke@bank.test": "SAI-BIMAT"}
        result = self.view(("sk.pdf", locked_pdf(LONG, "BIMAT99")))
        self.assertIn("mật khẩu đã cất không mở được", result["error"])
        self.assertNotIn("BIMAT", json.dumps(result))

    @need("pdfinfo")
    def test_nguoi_gui_la_khong_chen_duoc_lenh(self):
        for bad in ("x <a@b.test;rm -rf ~>", "`id`@b.test", "-U@b.test", "", "a@b.test\nxoa"):
            self.sender = bad
            self.assertNotIn("mgw mk", self.reason("sk.pdf", locked_pdf(LONG, "x")), bad)

    @need("pdfinfo", "pdftotext")
    def test_mat_khau_khong_dua_cho_file_ben_trong(self):
        self.secrets = {"sao-ke@bank.test": "mk1"}
        files = self.view(("a.zip", zipped({"sk.pdf": locked_pdf(LONG, "mk1")})))["file"]
        self.assertFalse(any("Bao gia" in self.read(p) for r in files for p in r["chu"]))   # chỉ có danh sách tên file trong zip
        self.assertTrue(any("PDF có mật khẩu" in str(r.get("loi")) for r in files))

    def test_file_thuong_khong_hoi_keychain(self):
        with mock.patch.object(file_mk, "get", side_effect=AssertionError):
            self.one("a.txt", b"chao", so=1)
        self.assertEqual([c for c, _ in self.calls], ["file"])


class LenhMk(unittest.TestCase):
    def setUp(self):
        self.store, self.seen = {}, []

        def security(*argv, stdin=None):
            self.seen.append((argv, stdin))
            who = argv[argv.index("-a") + 1] if "-a" in argv else ""
            if argv[0] == "-i":
                words = stdin.split()
                self.store[words[words.index("-a") + 1]] = bytes.fromhex(words[words.index("-X") + 1]).decode()
            elif argv[0].startswith("delete"):
                return mock.Mock(returncode=0 if self.store.pop(who, None) else 44, stdout="")
            return mock.Mock(returncode=0 if who in self.store or argv[0] == "-i" else 44, stdout=self.store.get(who, "") + "\n")
        for patch in (mock.patch.object(file_mk, "_security", security), mock.patch.object(file_mk.sys, "platform", "darwin")):
            patch.start()
            self.addCleanup(patch.stop)

    def run_mk(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mgw.main(["mk", *argv])
        return code, out.getvalue() + err.getvalue()

    def test_cat_doc_xoa(self):
        code, text = self.run_mk("them", "Sao-Ke@Bank.test", "--stdin", stdin="a b'\"$x\n")
        self.assertEqual((code, self.store), (0, {"sao-ke@bank.test": "a b'\"$x"}))
        self.assertNotIn("$x", text)
        self.assertFalse(any("$x" in str(seen) for seen in self.seen))
        self.assertEqual(file_mk.get("sao-ke@bank.test"), "a b'\"$x")
        self.assertEqual(self.run_mk("xoa", "sao-ke@bank.test")[0], 0)
        self.assertEqual(self.store, {})

    def test_keychain_khoa_thi_noi_ra(self):
        with mock.patch.object(file_mk, "_security", lambda *a, **k: mock.Mock(returncode=36, stdout="")):
            code, text = self.run_mk("xoa", "a@b.test")
            self.assertEqual(code, 1)
            self.assertIn("mã 36", text)
            with self.assertRaises(core.GateError):
                file_mk.get("a@b.test")

    def test_dau_vao_sai(self):
        for argv, stdin in ((("them", "a@b.test"), "x\n"), (("them", "khong-phai-mail", "--stdin"), "x\n"), (("them", "a@b.test", "--stdin"), "\n"),
                            (("them", "a@b.test", "--stdin"), "mật\n"), (("them", "a@b.test", "matkhau"), ""), (("xoa", "a@b.test", "--stdin"), ""), ((), "")):
            code, text = self.run_mk(*argv, stdin=stdin)
            self.assertEqual(code, 2, argv)
        self.assertEqual(self.store, {})


class TienTrinhCon(Base):
    def child(self, code, **kwargs):
        folder = xem.new_folder()
        path, script = os.path.join(folder, "a.txt"), os.path.join(self.temp, "con.py")
        with open(path, "w") as fh:
            fh.write("x")
        with open(script, "w") as fh:
            fh.write("import json,os,sys,time\npath,name,mime,folder=sys.argv[1:]\n" + code)
        with mock.patch.object(xem, "HERE", self.temp):
            return folder, path, xem.extract(path, "a.txt", "", folder, child=script, **kwargs)

    ROW = "print(json.dumps({'ten':'%s','loai':'x','goc':%s,'chu':[%s],'anh':[],'luu_y':[]}),flush=True)\n"

    def test_qua_gio_giu_phan_da_xong(self):
        code = "open(folder+'/b.txt','w').close()\n" + self.ROW % ("b", "folder+'/b.txt'", "folder+'/b.txt'") + "time.sleep(60)"
        start = time.monotonic()
        _, path, rows = self.child(code, timeout=2)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual([r["ten"] for r in rows], ["b", "a.txt"])
        self.assertIn("quá 2 giây", rows[1]["loi"])

    def test_day_dia_va_chet_giua_chung(self):
        rows = self.child("open(folder+'/to','wb').write(b'0'*3_000_000)\ntime.sleep(60)", max_disk=1_000_000)[2]
        self.assertIn("bung ra quá", rows[0]["loi"])
        rows = self.child("x=b'1'*300_000_000\ntime.sleep(60)", max_memory=100_000)[2]
        self.assertIn("bộ nhớ", rows[0]["loi"])
        self.assertIn("dừng giữa chừng", self.child("os._exit(9)")[2][0]["loi"])

    def test_env_khong_co_key_va_khong_tin_duong_dan(self):
        code = "open(folder+'/env.txt','w').write(repr(dict(os.environ)))\nos.symlink('/etc/hosts',folder+'/link')\n" \
            + self.ROW % ("a", "path", "folder+'/env.txt','/etc/hosts',folder+'/link',folder+'/../../x',5")
        with mock.patch.dict(os.environ, {"MG_API_KEY": "BIMAT", "GITHUB_TOKEN": "BIMAT"}):
            folder, _, rows = self.child(code)
        self.assertEqual(rows[0]["chu"], [folder + "/env.txt"])
        self.assertNotIn("BIMAT", self.read(folder + "/env.txt"))

    @unittest.skipUnless(sys.platform == "darwin", "sandbox-exec chỉ có trên macOS")
    def test_sandbox(self):
        home = os.path.expanduser("~")
        code = f"""
import socket,subprocess
out={{}}
def thu(ten,f):
    try: f(); out[ten]='LOT'
    except OSError as e: out[ten]=type(e).__name__
s=socket.socket(); s.settimeout(3)
thu('mang',lambda:s.connect(('127.0.0.1',{self.port()})))
thu('ghi',lambda:open({os.path.join(self.temp, 'ngoai.txt')!r},'w'))
thu('nha',lambda:open({os.path.join(ROOT, 'README.md')!r}).read())
thu('liet_ke',lambda:os.listdir({home!r}))
u=socket.socket(socket.AF_UNIX)
thu('ong',lambda:u.connect({self.unix()!r}))
thu('dns',lambda:socket.getaddrinfo('example.com',80))
out['khoa']=subprocess.run(['security','find-generic-password','-s','mail-gateway-api'],capture_output=True).returncode
json.dump(out,open(folder+'/kq.json','w'))
""" + self.ROW % ("a", "path", "")
        folder = self.child(code)[0]
        got = json.loads(self.read(folder + "/kq.json"))
        self.assertNotEqual(got.pop("khoa"), 0)
        self.assertNotIn("LOT", got.values(), got)
        self.assertEqual(len(got), 6)

    def unix(self):
        import socket
        path = os.path.join(self.temp, "s")
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen()
        self.addCleanup(server.close)
        return path

    def port(self):
        import socket
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        return server.getsockname()[1]


class ThuMucTam(Base):
    def test_quyen_va_xoa(self):
        result = self.view(("a.zip", zipped({"b.txt": "x"})))
        for base, dirs, names in os.walk(xem.root()):
            self.assertEqual(stat.S_IMODE(os.stat(base).st_mode), 0o700)
            for name in names:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(base, name)).st_mode), 0o600, name)
            self.assertNotIn(".tmp", dirs)
        self.assertEqual(len(self.reapers), 1)
        folder = os.path.dirname(os.path.dirname(result["file"][0]["goc"]))
        self.assertEqual(xem.purge(), 0)
        os.utime(folder, (time.time() - 3700,) * 2)
        self.assertEqual(xem.purge(), 1)
        self.view(("a.txt", b"x"))
        self.assertIn("1 thư mục", xem.run(["--xoa"], None, None)["ket_qua"])
        self.assertEqual(os.listdir(xem.root()), [])

    def test_tu_xoa_khi_toi_gio(self):
        folder = xem.new_folder()
        xem.delete_later(folder, after=1, step=1)
        self.assertTrue(os.path.isdir(folder))
        self.reapers[0].wait(10)
        self.assertFalse(os.path.exists(folder))

    def test_thu_muc_bi_dung_san(self):
        os.symlink("/etc", xem.root())
        with self.assertRaises(core.GateError):
            xem.new_folder()
        self.assertEqual(xem.purge(-1), 0)


class Lenh(Base):
    def run_mgw(self, argv, reply):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mgw, "call", reply), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mgw.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_in_ra(self):
        data = {"hop": "a", "ten": "a.txt", "loai": "text/plain", "du_lieu": base64.b64encode(b"chao").decode()}
        code, out, err = self.run_mgw(["xem", "a", "5", "1"], lambda cmd, args: dict(data))
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(out, r"1\. a\.txt \(text, 1 KB\)\n   gốc: /.*a\.txt\n   chữ: /.*a\.txt\.txt\n")
        self.assertIn("không phải lệnh", out)
        code, out, _ = self.run_mgw(["xem", "a", "5", "1", "--json"], lambda cmd, args: dict(data))
        self.assertEqual(json.loads(out)["file"][0]["loai"], "text")

    def test_loi(self):
        bad = {"hop": "a", "ten": "a.rar", "loai": "x/y", "du_lieu": base64.b64encode(b"Rar!").decode()}
        code, out, err = self.run_mgw(["xem", "a", "5", "1"], lambda cmd, args: dict(bad))
        self.assertEqual(code, 1)
        self.assertIn("KHÔNG ĐỌC ĐƯỢC", out)
        self.assertIn("LỖI", err)
        self.assertEqual(self.run_mgw(["xem", "a"], None)[0], 2)
        self.assertEqual(self.run_mgw(["xem", "a", "x"], None)[0], 2)
        self.assertEqual(self.run_mgw(["xem", "a", "5"], lambda c, a: {"mail": {"file_kem": []}})[0], 1)

    def test_file_giu_nguyen(self):
        data = {"hop": "a", "id": "5", "so": 1, "ten": "a.txt", "loai": "text/plain", "co": 4, "du_lieu": base64.b64encode(b"chao").decode()}
        code, out, _ = self.run_mgw(["file", "a", "5", "1", "--ra", self.temp], lambda cmd, args: dict(data))
        self.assertEqual(code, 0)
        self.assertIn(f"luu_o: {self.temp}/a.txt", out)


if __name__ == "__main__":
    unittest.main()
