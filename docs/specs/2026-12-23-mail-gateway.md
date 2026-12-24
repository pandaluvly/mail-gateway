# Spec: mail-gateway, 23/12/2026

Panda yêu cầu 23/12: làm app nhỏ trên Coolify, nối nhiều hộp mail, cho agent ở mọi repo dùng như zl-gateway. Mức 🔴 (mật khẩu hộp thư).
Thay cổng SSH `mail-doc` của hermes-panda.

**Trong phạm vi:** đọc, tìm, lưu nháp ở nhiều hộp Gmail/Workspace; key theo từng nơi dùng (quyền đọc hoặc đọc + nháp, chọn hộp); lệnh `mgw`; Hermes gọi qua HTTP.
**Ngoài phạm vi:** gửi, xoá, đổi nhãn, tải file kèm, báo mail gấp, hộp không phải Gmail, lưu mail vào database.

**Chấp nhận khi:**
- Không key, sai key ⇒ 401. Key chỉ đọc không lưu nháp được. Key giới hạn hộp không thấy hộp khác.
- Một hộp lỗi vẫn trả kết quả hộp khác và nêu hộp lỗi.
- Đọc không đánh dấu đã đọc. Mail mã xác minh, đặt lại mật khẩu vẫn đọc được, chỉ ẩn riêng mã, mật khẩu, khoá (`[mã đã ẩn]`, cờ `an_ma`); link chỉ còn tên miền. Trước 24/12/2026: che cả mail.
- Log chỉ có tên key, lệnh, mã trả về, số mail. Cấu hình sai thì app không lên và chỉ nêu tên biến.

**Rủi ro:** mật khẩu ứng dụng nằm trong biến môi trường của Coolify và mở được cả hộp thư. Cắt bằng cách xoá mật khẩu ở Google.
**Quay lui:** tắt app trên Coolify; Hermes quay về plugin bản trước.
