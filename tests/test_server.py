"""Test API qua HTTP thật trên localhost, IMAP giả."""
import base64
import contextlib
import functools
import http.client
import io
import json
import threading
import unittest
from unittest import mock

from mailgw import core, server
from mailgw.config import ConfigError, hash_key, load, new_key

from .test_core import NOW, Fake, FakeSmtp, raw

FULL, READ, ONE, SEND = new_key(), new_key(), new_key(), new_key()
ENV = {"MAILBOX_CONG_TY": "me@pandify.test:abcd efgh ijkl mnop", "MAILBOX_RIENG": "b@pandify.test:xxxx",
       "API_KEY_FULL": f"{hash_key(FULL)}|doc,nhap|*", "API_KEY_READ": f"{hash_key(READ)}|doc|*",
       "API_KEY_SEND": f"{hash_key(SEND)}|doc,nhap,gui|cong-ty",
       "API_KEY_ONE": f"{hash_key(ONE)}|doc,nhap|rieng", "PATH": "/bin"}


class Config(unittest.TestCase):
    def test_doc_bien(self):
        config = load(ENV)
        self.assertEqual(config.accounts["cong-ty"], {"email": "me@pandify.test", "password": "abcdefghijklmnop"})
        named = load({**ENV, "SENDER_CONG_TY": "Khang An", "SIGNATURE_CONG_TY": "Khang\\nOVIO"}).accounts["cong-ty"]
        self.assertEqual((named["ten_gui"], named["chu_ky"]), ("Khang An", "Khang\nOVIO"))
        self.assertEqual((config.key_for(READ).name, config.key_for("mg_sai"), config.key_for("")), ("read", None, None))
        self.assertEqual(list(config.accounts_for(config.key_for(ONE))), ["rieng"])

    def test_sai_thi_dung_va_khong_in_gia_tri(self):
        for change in ({"MAILBOX_X": "BIMAT"}, {"MAILBOX_X": "x@y.test:"}, {"API_KEY_X": "BIMAT|doc|*"},
                       {"API_KEY_X": f"{'a' * 64}|gui|*"}, {"API_KEY_X": f"{'a' * 64}|doc,xoa|*"},
                       {"API_KEY_X": f"{'a' * 64}|doc|khong-co"}, {"API_KEY_X": f"{'a' * 64}|doc|"}, {"SENDER_LA": "BIMAT"},
                       {"SENDER_RIENG": "BIMAT\r\nBcc: x@y.z"}, {"SIGNATURE_RIENG": "BIMAT" * 300}):
            with self.assertRaises(ConfigError) as caught:
                load({**ENV, **change})
            self.assertNotIn("BIMAT", str(caught.exception))
        with self.assertRaises(ConfigError):
            load({"PATH": "/bin"})


class Api(unittest.TestCase):
    def setUp(self):
        Fake.mails, Fake.log, Fake.fail_login = {b"11": (raw(), b"23-Dec-2026 01:00:00 +0000", b"")}, [], set()
        self.out = io.StringIO()
        redirect = contextlib.redirect_stdout(self.out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        Fake.drafts, Fake.sent, Fake.move_fails = set(), set(), None
        FakeSmtp.fail, FakeSmtp.out, FakeSmtp.refuse, FakeSmtp.hold = None, [], {}, None
        self.start(functools.partial(core.run, now=NOW, factory=Fake, smtp=FakeSmtp, sends=core.Sends()))

    def start(self, runner):
        self.srv = server.Server(("127.0.0.1", 0), server.make_handler(load(ENV), runner))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, cmd, args=None, key=FULL, method="POST", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=5)
        auth = {"Authorization": f"Bearer {key}"} if key else {}
        conn.request(method, cmd if cmd.startswith("/") else f"/v1/{cmd}", body if body is not None else json.dumps(args or {}),
                     {**auth, **(headers or {})})
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_can_key(self):
        for key in (None, "", "mg_sai", hash_key(FULL)):
            self.assertEqual(self.call("moi", key=key)[0], 401)
        self.assertEqual(Fake.log, [])
        self.assertEqual(self.call("/healthz", key=None, method="GET"), (200, {"ok": True}))

    def test_doc_va_loi_tham_so(self):
        self.assertEqual(self.call("moi", {"gio": 24, "chua_doc": True})[1]["tong"], 2)
        self.assertEqual(self.call("doc", {"hop": "cong-ty", "id": "11"})[1]["mail"]["noi_dung"], "Chào anh")
        self.assertEqual(self.call("doc", {"hop": "cong-ty", "id": "11", "tu_ky_tu": 5})[1]["mail"]["noi_dung"], "anh")
        self.assertEqual(self.call("doc", {"hop": "cong-ty", "id": "11", "tu_ky_tu": -1})[0], 400)
        for cmd, args in (("moi", {"la": 1}), ("moi", {"chua_doc": "co"}), ("moi", {"gio": [1]}), ("tim", {}), ("moi", [1]),
                          ("doc", {"hop": "cong-ty", "id": "1 OR ALL"})):
            self.assertEqual(self.call(cmd, args)[0], 400, (cmd, args))
        self.assertEqual(self.call("moi", body="{")[0], 400)
        self.assertEqual(self.call("moi", body="x" * (server.MAX_BODY_BYTES + 1))[0], 413)
        for path in ("xoa", "/v1/", "/moi", "/v1/../healthz"):
            self.assertEqual(self.call(path)[0], 404, path)

    def test_mail_bang_ma_la_khong_lam_hong_danh_sach(self):
        def odd(charset, body, subject=b"La"):
            return (b"From: x@x.test\r\nSubject: " + subject + b"\r\nContent-Type: text/plain; charset=\"" + charset + b"\"\r\n\r\n" + body,
                    b"23-Dec-2026 01:00:00 +0000", b"")
        Fake.mails.update({b"12": odd(b"unicode_escape", b"a\\ud800b"), b"13": odd(b"utf-7", b"a+2AA-b"), b"14": odd(b"undefined", b"chu"),
                           b"15": odd(b"utf-8", b"x", b"=?unicode_escape?q?=5Cud800?= \xff"), b"16": odd(b"khong-co", b"y"),
                           b"17": odd(b"hex", b"zz"), b"18": odd(b"a\x00b", b"z")})
        for cmd, args in (("moi", {}), ("tim", {"q": "x"})):
            status, result = self.call(cmd, args)
            self.assertEqual((status, result["tong"], len(result["mail"]), result.get("loi")), (200, 16, 16, None))
        for uid in Fake.mails:
            self.assertEqual(self.call("doc", {"hop": "rieng", "id": uid.decode()})[0], 200, uid)

    def test_mail_hong_ngay_luc_phan_tich(self):
        for n, param in enumerate((b"name*=undefined''x", b"name*=utf-16''%41", b"charset*=undefined''x")):
            Fake.mails[b"%d" % (20 + n)] = (b"From: x@x.test\r\nSubject: La\r\nContent-Type: text/plain; " + param + b"\r\n\r\nchu",
                                            b"23-Dec-2026 01:00:00 +0000", b"")
        for cmd, args in (("moi", {"hop": "rieng"}), ("tim", {"q": "x", "hop": "rieng"})):
            status, result = self.call(cmd, args)
            self.assertEqual((status, len(result["mail"]), result.get("loi")), (200, 4, None))
            self.assertIn("Báo giá", [r["tieu_de"] for r in result["mail"]])
        self.assertIn("error", self.call("doc", {"hop": "rieng", "id": "21"})[1])

    def test_mot_mail_hong_chi_mat_chinh_no(self):
        Fake.mails[b"12"] = Fake.mails[b"11"]
        real, calls = core.summary, []

        def flaky(box, meta, msg):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("BIMAT")
            return real(box, meta, msg)
        with mock.patch.object(core, "summary", flaky):
            result = self.call("moi", {"hop": "rieng"})[1]
        self.assertEqual([bool(r.get("hong")) for r in result["mail"]], [True, False])
        self.assertNotIn("BIMAT", json.dumps(result))

    def test_quyen_theo_key(self):
        draft = {"hop": "cong-ty", "toi": "x@y.test", "tieu_de": "Chào", "noi_dung": "- Dạ"}
        self.assertEqual(self.call("nhap-moi", draft, key=READ)[0], 403)
        self.assertEqual(self.call("nhap-sua", {"hop": "cong-ty", "id": "11", "noi_dung": "x"}, key=READ)[0], 403)
        self.assertEqual(self.call("don", {"hop": "cong-ty", "ids": "11", "viec": "da-doc"}, key=SEND)[0], 403)
        self.assertEqual(self.call("cho", {"chieu": "toi"}, key=READ)[0], 200)
        self.assertEqual(self.call("file", {"hop": "cong-ty", "id": "11", "so": 1}, key=READ)[0], 502)
        self.assertEqual(self.call("nhap-moi", draft, key=ONE)[0], 400)
        self.assertEqual(self.call("doc", {"hop": "me@pandify.test", "id": "11"}, key=ONE)[0], 400)
        self.assertEqual(self.call("moi", key=ONE)[1]["da_xem_hop"], ["rieng"])
        self.assertEqual([h["ten"] for h in self.call("hop", key=ONE)[1]["hop"]], ["rieng"])
        self.assertFalse([x for x in Fake.log if x[0] == "append"])
        self.assertEqual(self.call("nhap-moi", draft)[1]["ket_qua"], "da_luu_nhap")

    def test_gui_can_quyen_rieng_va_chi_nhan_nhap(self):
        file = {"ten": "BIMAT.pdf", "du_lieu": base64.b64encode(b"x" * 300_000).decode()}
        draft = self.call("nhap-moi", {"hop": "cong-ty", "toi": "bimat@y.test", "tieu_de": "BIMAT", "noi_dung": "BIMAT", "file_kem": [file]}, key=SEND)[1]
        self.assertEqual(draft["file_kem"], ["BIMAT.pdf"])
        target = {"hop": "cong-ty", "id": draft["id"]}
        for key in (READ, ONE, FULL):
            self.assertEqual(self.call("gui", target, key=key)[0], 403)
        self.assertEqual(self.call("gui", {**target, "toi": "x@y.test"}, key=SEND)[0], 400)
        self.assertEqual(self.call("gui", {"hop": "rieng", "id": draft["id"]}, key=SEND)[0], 400)
        self.assertEqual(FakeSmtp.out, [])
        self.assertEqual(self.call("gui", target, key=SEND)[1]["ket_qua"], "da_gui")
        self.assertEqual(self.call("gui", target, key=SEND)[0], 502)
        self.assertEqual(len(FakeSmtp.out), 1)
        self.assertNotIn("bimat", self.out.getvalue().lower())

    def test_file_kem_chi_o_lenh_nhap(self):
        self.assertEqual(self.call("moi", {"file_kem": []})[0], 400)
        self.assertEqual(self.call("nhap-moi", {"hop": "cong-ty", "toi": "a@y.test", "tieu_de": "x", "noi_dung": "x", "file_kem": "x"})[0], 400)
        status = self.call("nhap-moi", body="", headers={"Content-Length": str(server.MAX_UPLOAD_BYTES + 1)})[0]
        self.assertEqual(status, 413)

    def test_log_khong_co_noi_dung(self):
        self.call("tim", {"q": "BIMAT"})
        self.call("tim", {"q": "x"}, key="mg_BIMAT")
        self.assertIn("full tim 200 tong=2", self.out.getvalue())
        self.assertNotIn("BIMAT", self.out.getvalue())

    def test_qua_tai_tra_503(self):
        gate, started = threading.Event(), threading.Semaphore(0)

        def slow(argv, accounts, files):
            started.release()
            gate.wait(5)
            return 200, {"tong": 0}
        self.start(slow)
        threads = [threading.Thread(target=self.call, args=("moi",)) for _ in range(server.MAX_CONCURRENT)]
        for t in threads:
            t.start()
        for _ in threads:
            self.assertTrue(started.acquire(timeout=5))
        self.assertEqual(self.call("moi")[0], 503)
        gate.set()
        for t in threads:
            t.join()
        self.assertEqual(self.call("moi")[0], 200)


class Main(unittest.TestCase):
    def test_cau_hinh_sai_thi_khong_chay(self):
        err = io.StringIO()
        with mock.patch.dict("os.environ", {"MAILBOX_X": "BIMAT"}, clear=True), contextlib.redirect_stderr(err):
            self.assertEqual(server.main(), 2)
        self.assertIn("MAILBOX_X", err.getvalue())
        self.assertNotIn("BIMAT", err.getvalue())


if __name__ == "__main__":
    unittest.main()
