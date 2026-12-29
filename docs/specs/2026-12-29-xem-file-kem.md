# Spec: `mgw xem`, đọc nội dung file kèm, 29/12/2026

Panda yêu cầu 29/12. Trước đó `mgw file` chỉ tải file về, agent trên Mac không đọc được bên trong.

**Lệnh:** `mgw xem <hộp> <id> [<số>]` (bỏ số: mọi file kèm) in đường dẫn file gốc, bản chữ, ảnh. `mgw xem --xoa` xoá ngay mọi file tạm.

**Chỗ chạy:** máy gọi. `tools/xem.py` gọi API, lưu file, chạy `tools/rut_chu.py` trong tiến trình con. Server giữ mật khẩu mail nên không mở file người lạ ở đó. Server chỉ đổi một chỗ: `file` trả được mail lồng `.eml`; mail lồng có mã, mật khẩu thì từ chối và chỉ sang `doc` (nơi đã ẩn mã).

| Loại | Ra |
|---|---|
| pdf | `.txt` có mốc trang (200 trang đầu); trang ít chữ (scan) ra ảnh, tối đa 10 trang, báo trang nào chưa xuất |
| docx, pptx | `.txt` + ảnh bên trong (tối đa 10) |
| xlsx | mỗi sheet một `.csv`, ngày ghi `YYYY-MM-DD`; tối đa 30 sheet, 20.000 dòng mỗi sheet |
| doc, rtf, odt | `.txt` qua `textutil` của macOS |
| xls, xlsb, ods | mỗi sheet một `.csv` qua LibreOffice |
| ppt, odp | PDF qua LibreOffice rồi như pdf |
| ảnh | bản nhỏ tối đa 2000 px, 1,5 MB |
| csv, txt, xml, html, json… | `.txt` UTF-8 |
| zip | danh sách `.txt`, rồi từng file bên trong (tối đa 40 file, 150 MB, lồng 2 tầng) |
| eml | `.txt` (ẩn mã như `doc`), rồi file kèm bên trong |

File có mật khẩu, hỏng, rỗng, loại chưa hỗ trợ (rar, 7z, msg, video…): báo lý do, không trả rỗng.

**Quyết định:**
- docx, xlsx, pptx đọc bằng thư viện chuẩn của Python thay vì LibreOffice hay python-docx: không có gì để chạy macro hay tải link, không phải cài thêm, test chạy được trên CI.
- Tiến trình con: env tối thiểu (không có key), tối đa 180 giây, 400 MB đĩa, 2 GB RAM. Trên macOS thêm `sandbox-exec`: cấm mạng, chỉ ghi trong thư mục tạm, không đọc được thư mục nhà, không gọi được keychain. Máy khác không có lớp này.
- Nhận loại theo nội dung file, không tin đuôi.
- File tạm ở `$TMPDIR/mgw-xem-<uid>` (0700, file 0600). Mỗi lần xem để lại một tiến trình `sh` nhỏ xoá thư mục sau 60 phút; mọi lệnh `mgw` cũng dọn thư mục quá hạn, phòng khi máy tắt giữa chừng.

**Không làm:** OCR, gửi file lên dịch vụ ngoài, mở file có mật khẩu.

**Quay lui:** revert commit. Phần server (`file` trả `.eml`) không đổi dạng kết quả.
