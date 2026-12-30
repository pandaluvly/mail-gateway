"""Test lõi với IMAP giả, dữ liệu bịa. Chạy: python3 -m unittest discover tests"""
import base64
import concurrent.futures
import datetime as dt
import email
import email.policy
import json
import re
import smtplib
import threading
import time
import unittest
from unittest import mock

from mailgw import core as m

NOW = dt.datetime(2026, 12, 23, 9, 0, tzinfo=m.VN)
ACC = {"a": {"email": "me@pandify.test", "password": "bimatbimatbimat"}, "b": {"email": "b@pandify.test", "password": "x"}}


def raw(subject="Báo giá", body="Chào anh", sender="Lan <lan@x.test>", to="me@pandify.test", extra="", kind="plain"):
    msg = email.message.EmailMessage(policy=email.policy.SMTP)
    msg["From"], msg["To"], msg["Subject"], msg["Message-ID"] = sender, to, subject, "<goc@x.test>"
    for line in filter(None, extra.split("\n")):
        k, v = line.split(": ", 1)
        msg[k] = v
    msg.set_content(body, subtype=kind)
    return msg.as_bytes()


class Fake:
    mails, log, fail_login = {}, [], set()  # uid -> (raw, internaldate, flags)
    drafts, sent = set(), set()  # uid đang ở Thư nháp · Message-ID đã gửi
    threads, sent_uids = {}, set()  # uid → luồng (mặc định = uid) · uid ở Đã gửi
    folder = move_fails = None

    def __init__(self, *a, **k):
        self.literal = None

    def login(self, user, pw):
        if user in self.fail_login:
            raise m.imaplib.IMAP4.error("AUTH bimatbimatbimat")
        return "OK", []

    def logout(self):
        return "BYE", []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/T&AOo-t c&AOo-"',
                      b'(\\Drafts \\HasNoChildren) "/" "[Gmail]/Drafts"', b'(\\HasNoChildren \\Trash) "/" "[Gmail]/Trash"',
                      b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"']

    def select(self, folder, readonly=False):
        self.log.append(("select", folder, readonly))
        self.folder = folder
        return "OK", [b"1"]

    def append(self, folder, flags, date, data):
        self.log.append(("append", folder, flags, data))
        self.mails[b"77"] = (data, b"23-Dec-2026 01:00:00 +0000", b"\\Draft")
        self.drafts.add(b"77")
        return "OK", [b"[APPENDUID 5 77] (Success)"]

    def uid(self, verb, *args):
        self.log.append((verb, args, self.literal))
        raw_query, self.literal = self.literal or b"", None
        if verb == "MOVE":
            assert "Drafts" in self.folder and "Trash" in args[1]
            if Fake.move_fails:
                return "NO", []
            self.drafts.discard(args[0].encode())
            return "OK", []
        if verb == "STORE":
            return "OK", []
        if verb == "SEARCH":
            if args[0] == "X-GM-THRID":
                return "OK", [b" ".join(u for u in self.mails if self.threads.get(u, u) == args[1].encode())]
            if "Sent" in self.folder:
                return "OK", [b" ".join(self.sent_uids)]
            if args[0] == "X-GM-MSGID":
                return "OK", [b" ".join(u for u in self.mails if u == args[1].encode() and ("Drafts" not in self.folder or u in self.drafts))]
            if raw_query.startswith(b"rfc822msgid:"):
                return "OK", [b"9" if raw_query[12:].decode() in self.sent else b""]
            return "OK", [b" ".join(self.mails)]
        assert verb == "FETCH"
        out = []
        for uid in args[0].encode().split(b","):
            data, date, flags = self.mails[uid]
            meta = b'1 (UID %s X-GM-MSGID %s X-GM-THRID %s INTERNALDATE "%s" FLAGS (%s) RFC822.SIZE %d' % (uid, uid, self.threads.get(uid, uid), date, flags, len(data))
            out += [(meta + b" BODY[] {%d}" % len(data), data), b")"] if "BODY.PEEK[" in args[1] else [meta + b")"]
        return "OK", out


class FakeSmtp:
    fail, out, refuse, hold = None, [], {}, None

    def __init__(self, host, port, timeout):
        if self.fail == "connect":
            raise OSError("x")

    def login(self, user, pw):
        if self.fail == "login":
            raise smtplib.SMTPAuthenticationError(535, b"bimatbimatbimat")

    def sendmail(self, sender, to, data):
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.hold:
            self.hold.wait(5)
        self.out.append((sender, to, data))
        return self.refuse

    def close(self):
        pass


class Gui(unittest.TestCase):
    def setUp(self):
        body = raw("Báo giá", "Dòng 1\nMessage-ID: trong thân", to="lan@x.test, Hai <hai@x.test>", extra="Cc: ba@x.test\nBcc: kin@x.test")
        Fake.mails = {b"11": (raw(), b"23-Dec-2026 01:00:00 +0000", b""), b"55": (body, b"23-Dec-2026 01:00:00 +0000", b"\\Draft")}
        Fake.log, Fake.fail_login, Fake.drafts, Fake.sent, Fake.move_fails = [], set(), {b"55"}, set(), None
        FakeSmtp.fail, FakeSmtp.out, FakeSmtp.refuse, FakeSmtp.hold = None, [], {}, None
        self.sends = m.Sends()

    def gui(self, msgid="55", sends=None):
        return m.run(["gui", "a", msgid], {"a": ACC["a"]}, NOW, Fake, smtp=FakeSmtp, sends=sends or self.sends)[1]

    def test_gui_dung_nhap(self):
        r = self.gui()
        self.assertEqual((r["ket_qua"], r["bcc"]), ("da_gui", "kin@x.test"))
        (sender, to, data), = FakeSmtp.out
        self.assertEqual((sender, to), ("me@pandify.test", ["lan@x.test", "hai@x.test", "ba@x.test", "kin@x.test"]))
        got = email.message_from_bytes(data, policy=email.policy.default)
        self.assertEqual((got["Message-ID"], got["Bcc"], got["Cc"], got["Subject"]), ("<nhap-55@pandify.test>", None, "ba@x.test", "Báo giá"))
        self.assertEqual(len(got.get_all("Date")), 1)
        self.assertIn("Message-ID: trong thân", got.get_content())
        self.assertNotIn(b"kin@x.test", data)
        self.assertNotIn(b"55", Fake.drafts)

    def test_khong_gui_mail_ngoai_thu_nhap(self):
        self.assertIn("không còn", self.gui("11")["error"])
        self.assertEqual(FakeSmtp.out, [])

    def test_khong_gui_trung(self):
        Fake.move_fails = True
        self.assertIn("đừng gửi lại", self.gui()["ghi_chu"])
        for again in ("55", "055"):
            self.assertIn("error", self.gui(again))
        Fake.sent = {"nhap-55@pandify.test"}  # app khởi động lại: bộ nhớ trống, dò trong hộp
        self.assertIn("đã gửi", self.gui(sends=m.Sends())["error"])
        self.assertEqual(len(FakeSmtp.out), 1)

    def test_hai_lan_bam_cung_luc(self):
        FakeSmtp.hold = threading.Event()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(self.gui) for _ in range(4)]
            time.sleep(0.2)
            FakeSmtp.hold.set()
            results = [j.result() for j in jobs]
        self.assertEqual((len(FakeSmtp.out), sum("error" in r for r in results)), (1, 3))

    def test_chac_chan_chua_gui_thi_cho_gui_lai(self):
        for fail in ("connect", "login", smtplib.SMTPRecipientsRefused({}), smtplib.SMTPDataError(552, b"x"), smtplib.SMTPSenderRefused(550, b"x", "a")):
            FakeSmtp.fail = fail
            r = self.gui()
            self.assertIn("chưa gửi", r["error"])
            self.assertNotIn("chua_ro", r)
            self.assertNotIn("bimat", json.dumps(r))
        FakeSmtp.fail = None
        self.assertEqual((self.gui()["ket_qua"], self.sends.count), ("da_gui", 1))

    def test_dut_giua_chung_la_chua_ro(self):
        FakeSmtp.fail = smtplib.SMTPServerDisconnected("x")
        self.assertTrue(self.gui()["chua_ro"])
        FakeSmtp.fail = None
        self.assertIn("error", self.gui())
        self.assertEqual((FakeSmtp.out, b"55" in Fake.drafts), ([], True))

    def test_nguoi_nhan_khong_doc_duoc_thi_khong_gui(self):
        with mock.patch.object(m, "header", lambda msg, n: m.UNREADABLE if n == "Bcc" else str(msg.get(n) or "")):
            self.assertIn("chưa gửi", self.gui()["error"])
        self.assertEqual(FakeSmtp.out, [])

    def test_tran_moi_ngay_va_dia_chi_bi_tu_choi(self):
        self.assertIn("đã đủ 0", self.gui(sends=m.Sends(0))["error"])
        FakeSmtp.refuse = {"hai@x.test": (550, b"x")}
        self.assertIn("hai@x.test", self.gui()["canh_bao"])

    def test_nhap_kem_file_roi_gui(self):
        files = m.read_files([{"ten": "Báo giá.pdf", "du_lieu": base64.b64encode(b"%PDF\n.\n" * 99).decode()}, {"ten": "a.eml", "du_lieu": "YQ=="}])
        r = m.run(["nhap-moi", "a", "lan@x.test", "Gửi file", "Chào"], {"a": ACC["a"]}, NOW, Fake, files=files)[1]
        self.assertEqual((r["id"], r["file_kem"]), ("77", ["Báo giá.pdf", "a.eml"]))
        self.assertEqual(self.gui(r["id"])["file_kem"], ["Báo giá.pdf", "a.eml"])
        parts = list(email.message_from_bytes(FakeSmtp.out[0][2], policy=email.policy.default).iter_attachments())
        self.assertEqual((parts[0].get_filename(), parts[0].get_content(), parts[0].get_content_type()), ("Báo giá.pdf", b"%PDF\n.\n" * 99, "application/pdf"))

    def test_dut_luc_luu_nhap_la_chua_ro(self):
        for err in (OSError("x"), m.imaplib.IMAP4.abort("x")):
            with mock.patch.object(Fake, "append", side_effect=err):
                r = m.run(["nhap-moi", "a", "lan@x.test", "x", "x"], {"a": ACC["a"]}, NOW, Fake)[1]
            self.assertIn("chưa rõ nháp đã lưu chưa", r["error"])

    def test_file_kem_sai(self):
        ok = {"ten": "a.pdf", "du_lieu": "YQ=="}
        for bad in ("x", [ok] * 11, [{**ok, "ten": "../a"}], [{**ok, "ten": ".env"}], [{**ok, "du_lieu": "@@"}], [{**ok, "du_lieu": ""}],
                    [{"ten": "a"}], [{**ok, "ten": "a\r\nBcc: x@y.z"}], [{**ok, "du_lieu": 1}]):
            with self.assertRaises(m.UsageError):
                m.read_files(bad)


class MailDoc(unittest.TestCase):
    def setUp(self):
        Fake.drafts, Fake.sent, Fake.threads, Fake.sent_uids, Fake.move_fails = set(), set(), {}, set(), None
        Fake.mails, Fake.log, Fake.fail_login = {b"11": (raw(), b"23-Dec-2026 01:00:00 +0000", b"")}, [], set()

    def call(self, *argv, accounts=None):
        return m.run(list(argv), accounts or {"a": ACC["a"]}, NOW, Fake)[1]

    def drafts(self):
        return [email.message_from_bytes(x[3], policy=email.policy.default) for x in Fake.log if x[0] == "append"]

    def test_file_kem_cua_mail_nhan(self):
        msg = email.message_from_bytes(raw(), policy=email.policy.SMTP)
        msg.add_attachment(b"%PDF\r\n\x00", maintype="application", subtype="pdf", filename="Hợp đồng.pdf")
        Fake.mails = {b"11": (msg.as_bytes(), b"23-Dec-2026 01:00:00 +0000", b"")}
        self.assertEqual(self.call("moi")["mail"][0]["file_kem"], ["Hợp đồng.pdf"])
        r = self.call("file", "a", "11", "1")
        self.assertEqual((r["ten"], r["loai"], base64.b64decode(r["du_lieu"])), ("Hợp đồng.pdf", "application/pdf", b"%PDF\r\n\x00"))
        self.assertIn("có 1 file", self.call("file", "a", "11", "2")["error"])

    def test_file_la_mail_long(self):
        def outer(inner):
            msg = email.message_from_bytes(raw(), policy=email.policy.SMTP)
            msg.add_attachment(email.message_from_bytes(inner, policy=email.policy.SMTP), filename="thu.eml")
            Fake.mails = {b"11": (msg.as_bytes(), b"23-Dec-2026 01:00:00 +0000", b"")}
            return self.call("file", "a", "11", "1")
        r = outer(raw("Hợp đồng", "Nội dung lồng"))
        self.assertEqual((r["ten"], r["loai"]), ("thu.eml", "message/rfc822"))
        self.assertIn("Nội dung lồng", m.parse(base64.b64decode(r["du_lieu"])).get_content())
        r = outer(raw("Mã xác minh", "Mã xác minh của bạn là 482913"))  # nơi ẩn mã là lệnh doc, file không được thành đường vòng
        self.assertIn("lệnh doc", r["error"])
        self.assertNotIn("482913", json.dumps(r))
        two = email.message_from_bytes(raw("Chào", "Xem bằng trình duyệt"), policy=email.policy.SMTP)  # mã chỉ nằm ở phần HTML
        two.add_alternative("<p>Mã xác minh của bạn là <b>482913</b></p>", subtype="html")
        self.assertIn("lệnh doc", outer(two.as_bytes())["error"])
        split = email.message_from_bytes(raw("Your Netflix code", "Xem bằng trình duyệt"), policy=email.policy.SMTP)  # nhãn ở tiêu đề, số ở HTML
        split.add_alternative("<b>482913</b>", subtype="html")
        self.assertIn("lệnh doc", outer(split.as_bytes())["error"])

    def test_ten_va_chu_ky(self):
        acc = {"a": {**ACC["a"], "ten_gui": "Khang An, OVIO", "chu_ky": "Khang\nOVIO"}}
        self.call("nhap-moi", "a", "lan@x.test", "Chào", "Thân bài", accounts=acc)
        self.call("nhap-tra-loi", "a", "11", "Dạ được", accounts=acc)
        new, reply = self.drafts()
        self.assertEqual((new["From"].addresses[0].display_name, new["From"].addresses[0].addr_spec), ("Khang An, OVIO", "me@pandify.test"))
        self.assertEqual(new.get_content().replace("\r", "").strip(), "Thân bài\n\nKhang\nOVIO")
        self.assertRegex(reply.get_content().replace("\r", ""), r"^Dạ được\n\nKhang\nOVIO\n\nVào .* viết:\n> Chào anh")

    def test_sua_nhap_giu_nguoi_nhan_file_trich_dan(self):
        acc = {"a": {**ACC["a"], "chu_ky": "Khang"}}
        m.run(["nhap-tra-loi", "a", "11", "Bản một"], acc, NOW, Fake, files=[("a.pdf", b"PDF")])
        r = self.call("nhap-sua", "a", "77", "Bản hai", accounts=acc)
        self.assertEqual((r["thay_cho"], r["file_kem"], r["toi"], r["co_trich"]), ("77", ["a.pdf"], "lan@x.test", True))
        old, new = self.drafts()
        self.assertEqual((new["In-Reply-To"], new["References"], new["Subject"]), (old["In-Reply-To"], old["References"], old["Subject"]))
        text = new.get_body(("plain",)).get_content().replace("\r", "")
        self.assertRegex(text, r"^Bản hai\n\nKhang\n\nVào .* viết:\n> Chào anh")
        self.assertNotIn("Bản một", text)
        self.assertEqual([x[0] for x in Fake.log if x[0] in ("append", "MOVE")], ["append", "append", "MOVE"])

    def test_sua_nhap_loi_thi_giu_ban_cu(self):
        self.assertIn("không còn trong Thư nháp", self.call("nhap-sua", "a", "11", "x")["error"])
        Fake.mails[b"55"], Fake.drafts = (raw(body="<b>x</b>", kind="html"), b"23-Dec-2026 01:00:00 +0000", b"\\Draft"), {b"55"}
        self.assertIn("soạn trong Gmail", self.call("nhap-sua", "a", "55", "x")["error"])
        Fake.mails[b"55"] = (raw(), b"23-Dec-2026 01:00:00 +0000", b"\\Draft")
        with mock.patch.object(Fake, "append", side_effect=OSError("x")):
            self.assertIn("error", self.call("nhap-sua", "a", "55", "x"))
        self.assertIn(b"55", Fake.drafts)

    def test_don(self):
        self.assertEqual(self.call("don", "a", "11,12", "luu-tru")["so_mail"], 1)
        self.assertEqual(self.call("don", "a", "11", "them-nhan", "--nhan", 'Khách "A" & Bé')["nhan"], 'Khách "A" & Bé')
        stores = [x[1] for x in Fake.log if x[0] == "STORE"]
        self.assertEqual(stores, [("11", "-X-GM-LABELS", "(\\Inbox)"), ("11", "+X-GM-LABELS", '("Kh&AOE-ch \\"A\\" &- B&AOk-")')])
        Fake.log.clear()
        for bad in (["xoa"], ["them-nhan"], ["da-doc", "--nhan", "x"], *(["them-nhan", "--nhan", n] for n in ("\\Trash", "[Gmail]/Trash", "Spam", "inbox/a", "a\nb"))):
            self.assertIn("error", self.call("don", "a", "11", *bad))
        self.assertIn("error", self.call("don", "a", ",".join(str(i) for i in range(1, 60)), "da-doc"))
        self.assertEqual(Fake.log, [])

    def test_cho_minh_tra_loi(self):
        day = b"%d-Dec-2026 01:00:00 +0000"
        Fake.mails = {b"1": (raw("Hỏi giá"), day % 22, b""), b"2": (raw("Đã trả lời"), day % 20, b""),
                      b"3": (raw(sender="me@pandify.test", to="lan@x.test"), day % 21, b""), b"4": (raw("Tin", extra="List-Unsubscribe: <x>"), day % 22, b""),
                      b"5": (raw(sender="no-reply@x.test"), day % 22, b""), b"6": (raw("Có nháp"), day % 21, b""),
                      b"7": (raw(sender="me@pandify.test"), day % 22, b"\\Draft"), b"8": (raw(sender="B <b@pandify.test>"), day % 22, b"")}
        Fake.threads = {b"3": b"2", b"7": b"6"}
        r = self.call("cho", "toi", "--hop", "a", accounts=ACC)
        self.assertEqual({x["id"] for x in r["mail"]}, {"1", "6"})

    def test_cho_hop_nhieu_mail_tu_dong_khong_day_mail_that_ra_ngoai(self):
        date = b"22-Dec-2026 01:00:00 +0000"
        ads = {str(i).encode(): (raw(sender="no-reply@x.test"), date, b"") for i in range(2, 2 + m.MAX_THREADS * 2 + 20)}
        Fake.mails = {b"1": (raw("Hỏi giá"), date, b""), **ads}
        r = self.call("cho", "toi", "--hop", "a", accounts=ACC)
        self.assertEqual(([x["id"] for x in r["mail"]], r.get("bi_cat")), (["1"], None))
        Fake.mails = {str(i).encode(): (raw("Hỏi giá"), date, b"") for i in range(1, m.MAX_THREADS + 2)}
        self.assertTrue(self.call("cho", "toi", "--hop", "a", accounts=ACC)["bi_cat"])

    def test_mail_may_gui(self):
        for sender, subject, auto in (("VCBDigibank@info.bank.test", "Biên lai", True), ("mbebanking@bank.test", "Thong bao giao dich thanh cong", True),
                                      ("support@san.test", "Daily Confirmation", True), ("support@vps.test", "Invoice #97706: Created", True),
                                      ("support@vps.test", "Re: máy chủ của anh", False), ("Ngọc <ngoc@vnpay.test>", "[VNPAY] Thông tin tích hợp", False),
                                      ("Lan <lan@gmail.test>", "Biên lai chuyển khoản tiền cọc", False), ("info@ncc.test", "Báo giá", False), ("billing@ncc.test", "Re: Invoice #12", False)):
            self.assertEqual(m.is_auto(m.parse(raw(subject, sender=sender))), auto, (sender, subject))

    def test_mail_gui_hang_loat(self):
        for extra, auto in (("Feedback-ID: 1.ap:AmazonSES\nX-SES-Outgoing: 1", True), ("X-SG-EID: x", True), ("X-SES-Outgoing: 1\nReply-To: hello@quy.test", True),
                            ("X-SES-Outgoing: 1\nIn-Reply-To: <a@b.test>", False), ("X-SES-Outgoing: 1\nReply-To: khach@gmail.test", False), ("", False)):
            self.assertEqual(m.is_auto(m.parse(raw("Thông báo lịch nghỉ", sender="Quỹ <hello@quy.test>", extra=extra))), auto, extra)
        self.assertTrue(m.is_auto(m.parse(raw("[QC] Hoàn tiền", sender="cardinfo@bank.test"))))

    def test_cho_dut_mang_giua_chung_thi_bao_loi(self):
        for err in (OSError("x"), m.imaplib.IMAP4.abort("x")):
            with mock.patch.object(m.Box, "answered_state", side_effect=err):
                self.assertIn("error", self.call("cho", "toi"))
        with mock.patch.object(m, "is_auto", side_effect=ValueError):
            self.assertEqual(self.call("cho", "toi")["tong"], 0)
        self.assertTrue(self.call("moi", accounts={**ACC, "c": {"email": "lan@x.test", "password": "x"}})["mail"][0]["cua_minh"])

    def test_cho_ho_tra_loi(self):
        day, me = b"%d-Dec-2026 01:00:00 +0000", {"sender": "me@pandify.test", "to": "lan@x.test"}
        Fake.mails = {b"1": (raw("Báo giá tiệc", **me), day % 18, b""), b"2": (raw("Đề xuất", **me), day % 17, b""), b"3": (raw("Re"), day % 18, b""),
                      b"4": (raw("Chào", "Cảm ơn chị", **me), day % 18, b""), b"5": (raw("Báo giá", sender="me@pandify.test", to="b@pandify.test"), day % 18, b""),
                      b"6": (raw("Chào", "Cảm ơn\n\nVào 10:00 01/12/2026, Lan viết:\n> Giá sao anh?", **me), day % 18, b""),
                      b"7": (raw("Hợp đồng", **me), day % 17, b""), b"8": (raw("Hợp đồng", "Nhắc lại", **me), day % 22, b"")}
        Fake.threads, Fake.sent_uids = {b"3": b"2", b"8": b"7"}, {b"1", b"2", b"4", b"5", b"6", b"7"}
        r = self.call("cho", "ho", "--hop", "a", "--ngay", "3", accounts=ACC)
        self.assertEqual([(x["id"], x["toi"]) for x in r["mail"]], [("1", "lan@x.test")])

    def test_lenh_la_bi_tu_choi(self):
        for cmd in ("id; cat /etc/passwd", "gui a 1 x", "send", "", "moi --gi 5", "moi --gio 9999", "doc a 1) x"):
            self.assertEqual(m.run(cmd.split(), ACC, NOW, Fake)[0], 400, cmd)
        self.assertEqual(m.run(["doc", "a", "1 OR ALL"], ACC, NOW, Fake)[0], 400)
        self.assertEqual(Fake.log, [])

    def test_khong_co_duong_gui_hay_xoa(self):
        with open(m.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"EXPUNGE|Deleted|\.expunge\(|\.copy\(|send_message", src))
        self.assertEqual((src.count('"MOVE"'), src.count(".sendmail("), src.count('"STORE"')), (1, 1, 1))

    def test_moi(self):
        Fake.mails[b"9"] = (raw("Cũ"), b"20-Dec-2026 01:00:00 +0000", b"\\Seen")
        r = self.call("moi")
        self.assertEqual((r["tong"], r["mail"][0]["id"], r["mail"][0]["luc"], r["mail"][0]["chua_doc"]),
                         (1, "11", "2026-12-23 08:00", True))
        self.assertTrue(all(x[2] for x in Fake.log if x[0] == "select"))
        self.assertTrue(all("PEEK" in x[1][1] for x in Fake.log if x[0] == "FETCH" and "BODY" in x[1][1]))

    def test_mot_hop_loi_van_bao(self):
        Fake.fail_login = {"b@pandify.test"}
        r = self.call("moi", accounts=ACC)
        self.assertEqual((r["tong"], len(r["loi"])), (1, 1))
        r = self.call("moi", "--hop", "b", accounts=ACC)
        self.assertIn("error", r)
        self.assertNotIn("bimat", json.dumps(r))

    def test_hop_kiem(self):
        Fake.fail_login = {"b@pandify.test"}
        r = self.call("hop", "--kiem", accounts=ACC)
        self.assertEqual(r["hop"][0]["ket_noi"], "ok")
        self.assertIn("từ chối", r["hop"][1]["ket_noi"])
        self.assertNotIn("bimat", json.dumps(r))
        self.assertNotIn("password", json.dumps(self.call("hop", accounts=ACC)))

    def test_tim_tieng_viet_la_literal(self):
        self.call("tim", 'báo giá" OR ALL')
        self.assertIn('báo giá" OR ALL'.encode(), [x[2] for x in Fake.log if x[0] == "SEARCH"])

    def test_mail_bao_mat_doc_duoc_nhung_an_ma(self):
        cases = [("Your verification code", "Chào anh. Code is 493021.", "493021"), ("493021 is your Foo code", "Chào anh", "493021"),
                 ("Thông báo", "Chào anh. Mã xác minh của bạn: 1234", "1234"), ("Hi", "Chào anh. Your code: 123 456", "123 456"),
                 ("Hi", "Chào anh. G-839201 is your verification code", "839201"), ("Mã OTP", "Chào anh\n4\n\n8\n\n2\n\n9\n\n1\n\n3", "4\n\n8"),
                 ("Mã OTP", "Chào anh. Mã 482913 đang có hiệu lực", "482913"), ("Hi", "Chào anh. veri\u200bfication code 77\u200b1234", "771234"),
                 ("Mật khẩu mới", "Chào anh. Mật khẩu: Kh!oqua#", "oqua"), ("Temporary password", "Chào anh. Your password is ab!c$9x", "c$9x"),
                 ("App password", "Chào anh. abcd efgh ijkl mnop", "efgh"), ("Backup codes", "Chào anh. ABCD-EFGH backup code", "EFGH"),
                 ("New API key", "Chào anh. sk-live_ab12cd34ef", "ab12cd"), ("Your login code", "Chào anh. Use X7K2P9", "X7K2P9")]
        for subject, body, code in cases:
            Fake.mails, Fake.log = {b"11": (raw(subject, body), b"23-Dec-2026 01:00:00 +0000", b"")}, []
            snippet, full = self.call("moi")["mail"][0], self.call("doc", "a", "11")["mail"]
            self.assertTrue(snippet["an_ma"] and full["an_ma"], body)
            self.assertIn("Chào anh", snippet["trich"])
            self.assertIn("Chào anh", full["noi_dung"])
            self.assertIn(m.MASK, json.dumps(full, ensure_ascii=False))
            self.call("nhap-tra-loi", "a", "11", "ok")
            draft = self.drafts()[0]
            for out in (json.dumps(snippet, ensure_ascii=False), full["tieu_de"] + full["noi_dung"], str(draft["Subject"]) + draft.get_content()):
                self.assertNotIn(code, out, body)

    def test_an_het_moi_nhom_cua_ma(self):
        for code in ("123 456", "123-456", "1 2 3 4", "1\n\n2\n\n3\n\n4", "482913", "12345-67890", "1234 5678 9012", "abcd efgh ijkl mnop",
                     "ABCD-EFGH", "X7K2 P9QM", "X7K2-P9QM", "G-482913", "sk-live_ab12cd34ef"):
            for lead in ("Your code: ", "Your code is ", "Mã OTP của bạn là ", "App password: ", "Mã xác minh:\n", "Your backup codes\n"):
                if code == "X7K2 P9QM" and lead.startswith("Your backup"):
                    continue
                out = m.mask_codes(f"Chào anh.\n{lead}{code}\nCảm ơn.")
                rest = out.replace(m.MASK, "").replace(lead, "")
                self.assertEqual(re.sub(r"\s+", " ", rest).strip(), "Chào anh. Cảm ơn.", (lead, code))

    def test_mail_doc_khong_lam_treo(self):
        n = 200_000
        for text in ("code is " + "a" * n, "code: " + "a" * n, "code is " * (n // 8), "mã " * (n // 3), "1 " * n, "a-" * n, "A1-" * n + "@",
                     "abcd " * (n // 5), "A1B2 " * (n // 5), "code:" + " " * n, "-----BEGIN " * (n // 11), "[link " * (n // 6)):
            start = time.perf_counter()
            m.mask_codes(text)
            self.assertLess(time.perf_counter() - start, 3, text[:20])

    def test_mail_bao_mat_giu_so_tien_ngay_va_link(self):
        body = "Không đưa OTP cho ai. Số tiền 1.250.000đ, phí 5000 VND, lúc 21:52:46 ngày 23/12/2026. Xem https://a1b2c3.test/reset?t=99887766"
        out = m.mask_codes(m.strip_urls(body))
        for keep in ("1.250.000đ", "5000 VND", "21:52:46", "23/12/2026", "[link a1b2c3.test]", "Không đưa OTP cho ai"):
            self.assertIn(keep, out)
        self.assertNotIn("99887766", out)

    def test_ma_nam_sau_nhieu_link_dai(self):
        body = "\n".join("https://e.test/" + "x" * 500 for _ in range(30)) + "\nMã xác minh của bạn: 482913"
        Fake.mails = {b"11": (raw("Thông báo tài khoản", body), b"23-Dec-2026 01:00:00 +0000", b"")}
        r = self.call("doc", "a", "11")
        self.assertTrue(r["mail"].get("an_ma"))
        self.assertNotIn("482913", json.dumps(r))

    def test_doc_mail_dai_theo_tung_phan(self):
        body = "\n".join(f"dòng {n} của mail dài" for n in range(1500))
        Fake.mails = {b"11": (raw(body=body), b"23-Dec-2026 01:00:00 +0000", b"")}
        parts, start = [], []
        while True:
            mail = self.call("doc", "a", "11", *start)["mail"]
            parts.append(mail["noi_dung"])
            self.assertEqual("doc_tiep" in mail, bool(mail.get("bi_cat")))
            if "doc_tiep" not in mail:
                break
            start = ["--tu-ky-tu", str(mail["doc_tiep"])]
        self.assertGreater(len(parts), 2)
        self.assertEqual("".join(parts), body)
        self.assertEqual(self.call("doc", "a", "11", "--tu-ky-tu", "999999")["mail"]["noi_dung"], "")
        for bad in ("0", "-5", "1e3", "x"):
            self.assertEqual(m.run(["doc", "a", "11", "--tu-ky-tu", bad], ACC, NOW, Fake)[0], 400, bad)

    def test_ma_nam_vat_qua_cho_cat_van_bi_an(self):
        head = ("Mã xác minh của bạn. " + "chữ " * m.MAX_DOC_CHARS)[:m.MAX_DOC_CHARS - 4]
        Fake.mails = {b"11": (raw(subject="Mã xác minh", body=head + " 482913 " + "y" * 50), b"23-Dec-2026 01:00:00 +0000", b"")}
        first = self.call("doc", "a", "11")["mail"]
        rest = self.call("doc", "a", "11", "--tu-ky-tu", str(first["doc_tiep"]))["mail"]
        both = first["noi_dung"] + rest["noi_dung"]
        self.assertIn(m.MASK, both)
        for piece in ("4829", "2913", "482", "913"):
            self.assertNotIn(piece, both)

    def test_khong_che_nham(self):
        for subject, body in [("PR #12", "Please review your code changes"), ("Báo giá", "Tổng 163.000đ ngày 24/12/2026"),
                              ("Hợp đồng 2026", "Mã hợp đồng 12345")]:
            self.assertFalse(m.is_secret(subject, body), subject)

    def test_doc_html_va_link(self):
        html = '<style>x{}</style><p>Chào <b>anh</b></p><a href="https://e.test/r?t=BIMAT">bấm</a> https://u:p@e.test/r/BIMAT?t=1'
        Fake.mails = {b"11": (raw(body=html, kind="html"), b"23-Dec-2026 01:00:00 +0000", b"")}
        text = self.call("doc", "a", "11")["mail"]["noi_dung"]
        self.assertIn("Chào anh", text)
        self.assertIn("[link e.test]", text)
        self.assertNotIn("BIMAT", text)
        self.assertNotIn("x{}", text)

    def test_nhap_tra_loi(self):
        Fake.mails = {b"11": (raw(to="me@pandify.test, c@x.test", extra="References: <r0@x.test>\nReply-To: khac@y.test"),
                              b"23-Dec-2026 01:00:00 +0000", b"")}
        r = self.call("nhap-tra-loi", "--cc-het", "--", "a", "11", "- Dạ được ạ\nHẹn T6")
        self.assertEqual((r["toi"], r["cc"]), ("khac@y.test", "c@x.test"))
        self.assertIn("canh_bao", r)
        d = self.drafts()[0]
        self.assertEqual((d["Subject"], d["In-Reply-To"], d["References"], d["From"]),
                         ("Re: Báo giá", "<goc@x.test>", "<r0@x.test> <goc@x.test>", "me@pandify.test"))
        body = d.get_content().replace("\r\n", "\n")
        self.assertTrue(body.startswith("- Dạ được ạ\nHẹn T6"))
        self.assertIn("> Chào anh", body)
        self.assertEqual([x[1:3] for x in Fake.log if x[0] == "append"], [('"[Gmail]/Drafts"', "(\\Draft)")])

    def test_nhap_moi(self):
        self.assertIn("error", self.call("nhap-moi", "a", "khong-phai-mail", "T", "N"))
        self.assertIn("error", self.call("nhap-moi", "a", "x@y.test", "T\nBcc: z@z.test", "N"))
        self.assertEqual(self.drafts(), [])
        self.assertEqual(self.call("nhap-moi", "a", "x@y.test", "Chào", "Nội dung")["ket_qua"], "da_luu_nhap")
        self.assertEqual(self.drafts()[0]["To"], "x@y.test")

    def test_cat_ket_qua_van_la_json(self):
        out = m.render({"tong": 99, "mail": [{"x": "á" * 1000} for _ in range(99)]})
        self.assertLessEqual(len(out), m.MAX_OUTPUT_CHARS)
        self.assertTrue(json.loads(out)["bi_cat"])


if __name__ == "__main__":
    unittest.main()
