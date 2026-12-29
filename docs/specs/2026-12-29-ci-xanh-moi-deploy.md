# Spec: CI xanh mới deploy, 29/12/2026

Panda yêu cầu 29/12. Trước đó push lên `main` là deploy ngay, không chờ CI.

**Cách làm:** repo chuyển sang public, `main` có ruleset "main chi nhan commit CI xanh":
- Chỉ nhận commit đã có check `verify` xanh, do GitHub Actions chạy, trên nhánh đã cập nhật theo `main`. Không ai được bỏ qua, kể cả chủ repo.
- Cấm force push và cấm xoá `main`.

Deploy vẫn theo `main` như cũ, nên chỉ code đã qua CI mới tới được bản đang chạy. Không có token deploy, không mở thêm cổng.

**Mọi thay đổi đi qua PR:** tạo nhánh, mở PR, chờ `verify` xanh, merge. Đẩy thẳng lên `main` bị từ chối.

**Kiểm sau deploy:** máy chủ có sẵn bộ kiểm 5 phút một lần, deploy hỏng hay treo thì báo Uptime Kuma. Build hỏng thì bản cũ giữ nguyên.

**Đã cân nhắc:** gọi API deploy từ GitHub Actions (API không mở ra internet, phải mở thêm đường vào và giữ token mạnh); nhánh `deploy` riêng (thêm một nhánh và quyền ghi cho CI).

**Khi public:** CI của PR từ người ngoài phải được duyệt mới chạy; CI không có secret; bật quét secret, chặn đẩy secret và báo lỗi bảo mật riêng tư.

**Quay lui:** tắt ruleset ở Settings → Rules → Rulesets. Push thẳng lên `main` lại deploy ngay như trước.
