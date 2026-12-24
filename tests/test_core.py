"""Test lõi với IMAP giả, dữ liệu bịa. Chạy: python3 -m unittest discover tests"""
import datetime as dt
import email
import email.policy
import json
import re
import time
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
