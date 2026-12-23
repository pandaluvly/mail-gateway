"""Test lõi với IMAP giả, dữ liệu bịa. Chạy: python3 -m unittest discover tests"""
import datetime as dt
import email
import email.policy
import json
import re
import unittest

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
                      b'(\\Drafts \\HasNoChildren) "/" "[Gmail]/Drafts"']

    def select(self, folder, readonly=False):
        self.log.append(("select", folder, readonly))
        return "OK", [b"1"]

    def append(self, folder, flags, date, data):
        self.log.append(("append", folder, flags, data))
        return "OK", []

    def uid(self, verb, *args):
        self.log.append((verb, args, self.literal))
        self.literal = None
        if verb == "SEARCH":
            if args[0] == "X-GM-MSGID":
                return "OK", [b" ".join(u for u in self.mails if u == args[1].encode())]
            return "OK", [b" ".join(self.mails)]
        assert verb == "FETCH"
        out = []
        for uid in args[0].encode().split(b","):
            data, date, flags = self.mails[uid]
            meta = b'1 (UID %s X-GM-MSGID %s INTERNALDATE "%s" FLAGS (%s) RFC822.SIZE %d' % (uid, uid, date, flags, len(data))
            out += [(meta + b" BODY[] {%d}" % len(data), data), b")"] if "BODY.PEEK[]" in args[1] else [meta + b")"]
        return "OK", out


class MailDoc(unittest.TestCase):
    def setUp(self):
        Fake.mails, Fake.log, Fake.fail_login = {b"11": (raw(), b"23-Dec-2026 01:00:00 +0000", b"")}, [], set()

    def call(self, *argv, accounts=None):
        return m.run(list(argv), accounts or {"a": ACC["a"]}, NOW, Fake)[1]

    def drafts(self):
        return [email.message_from_bytes(x[3], policy=email.policy.default) for x in Fake.log if x[0] == "append"]

    def test_lenh_la_bi_tu_choi(self):
        for cmd in ("id; cat /etc/passwd", "gui a 1 x", "send", "", "moi --gi 5", "moi --gio 9999", "doc a 1) x"):
            self.assertEqual(m.run(cmd.split(), ACC, NOW, Fake)[0], 400, cmd)
        self.assertEqual(m.run(["doc", "a", "1 OR ALL"], ACC, NOW, Fake)[0], 400)
        self.assertEqual(Fake.log, [])

    def test_khong_co_duong_gui_hay_xoa(self):
        with open(m.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIsNone(re.search(r"smtplib|STORE|EXPUNGE|\.store\(|\.expunge\(|\.copy\(|MOVE", src))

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

    def test_che_mail_bao_mat(self):
        cases = [("Your verification code", "x"), ("493021 is your Foo code", "x"), ("Thông báo", "Mã xác minh của bạn: 1234"),
                 ("Reset your password", "x"), ("Đặt lại mật khẩu", "x"), ("Hi", "Mã OTP 99"), ("Hi", "Your code: 123 456"),
                 ("Hi", "veri\u200bfication code 1")]
        for subject, body in cases:
            Fake.mails = {b"11": (raw(subject, body), b"23-Dec-2026 01:00:00 +0000", b"")}
            for r in (self.call("moi")["mail"][0], self.call("doc", "a", "11")["mail"]):
                self.assertTrue(r.get("da_che"), subject)
                self.assertFalse({"trich", "noi_dung"} & set(r))
                self.assertNotIn("493021", json.dumps(r))
            self.assertIn("error", self.call("nhap-tra-loi", "a", "11", "ok"))

    def test_ma_nam_sau_nhieu_link_dai(self):
        body = "\n".join("https://e.test/" + "x" * 500 for _ in range(30)) + "\nMã xác minh của bạn: 482913"
        Fake.mails = {b"11": (raw("Thông báo tài khoản", body), b"23-Dec-2026 01:00:00 +0000", b"")}
        r = self.call("doc", "a", "11")
        self.assertTrue(r["mail"].get("da_che"))
        self.assertNotIn("482913", json.dumps(r))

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
