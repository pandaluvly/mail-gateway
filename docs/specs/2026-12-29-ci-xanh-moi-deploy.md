# Spec: CI xanh mới deploy, 29/12/2026

Panda yêu cầu 29/12. Trước đó push lên `main` là deploy ngay, không chờ CI.

**Cách làm:** repo chuyển sang public, `main` có ruleset "main chi nhan commit CI xanh":
- Chỉ nhận commit đã có check `verify` xanh, do GitHub Actions chạy, trên nhánh đã cập nhật theo `main`. Không ai được bỏ qua, kể cả chủ repo.
- Cấm force push và cấm xoá `main`.

Deploy vẫn theo `main` như cũ, khi `mailgw/**` hoặc `Dockerfile` đổi, nên chỉ code đã qua CI mới tới được bản đang chạy. Không có token deploy, không mở thêm cổng.

**Mọi thay đổi đi qua PR:** tạo nhánh, mở PR, chờ `verify` xanh, merge. Đẩy thẳng commit chưa có `verify` xanh bị từ chối.

**Kiểm sau deploy:** máy chủ có sẵn bộ kiểm tự báo khi deploy hỏng hay treo. Build hỏng thì bản cũ giữ nguyên.

**Kẽ hở còn lại:** PR sửa được chính file CI, nên PR đụng `.github/workflows/` phải xem kỹ trước khi merge. Người ngoài không tự merge được.

**Đã cân nhắc:** gọi API deploy từ GitHub Actions (phải mở thêm đường vào và giữ token mạnh); nhánh `deploy` riêng (thêm một nhánh và quyền ghi cho CI).

**Khi public:** CI của PR từ người ngoài phải được duyệt mới chạy; CI không có secret; bật quét secret, chặn đẩy secret và báo lỗi bảo mật riêng tư.

**Quay lui:** tắt ruleset ở Settings → Rules → Rulesets. Push thẳng lên `main` lại deploy ngay như trước.
