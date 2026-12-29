# SPEC 30/12/2026: mở PDF có mật khẩu (sao kê)

- **Trạng thái:** Panda duyệt thiết kế 30/12/2026.
- **Dùng:** `mgw mk them <địa chỉ người gửi>` một lần trong Terminal. Từ đó `mgw xem` tự mở PDF khoá do địa chỉ đó gửi. Xoá: `mgw mk xoa <địa chỉ>`.
- **Mật khẩu ở đâu:** keychain macOS, mục `mail-gateway-file-mk`, tài khoản là địa chỉ người gửi. Không ghi ra file, không in, không vào chat, không lên server.
- **Đường đi:** chỉ khi file báo có mật khẩu mới đọc keychain. Mật khẩu vào tiến trình con qua ống (stdin), không qua tham số hay env của tiến trình đó.
  Tiến trình con vẫn chạy trong sandbox: không mạng, không keychain.
- **Biết trước:** poppler chỉ nhận mật khẩu qua tham số `-upw`, nên trong khoảnh khắc đọc file, tiến trình khác của cùng người dùng trên máy thấy được bằng `ps`.
  Chấp nhận được trên máy một người dùng.
- **Địa chỉ người gửi giả được**, nhưng giả thì chỉ làm file của kẻ gửi được mở, mật khẩu không đi ra ngoài. Mật khẩu chỉ dùng cho chính file kèm, không dùng cho file nằm trong zip.
- **Chưa làm:** Word, Excel, zip có mật khẩu; mỗi người gửi một mật khẩu.
