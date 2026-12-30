# SPEC 30/12/2026: đọc tiếp mail dài

- **Vì sao:** `doc` cắt ở 12.000 ký tự và chỉ báo `bi_cat`, không có cách đọc phần sau.
- **Làm gì:** còn chữ thì trả thêm `doc_tiep` (vị trí đọc tiếp). Gọi lại `doc` với `tu_ky_tu` = số đó để lấy phần kế. Hết thì không còn `doc_tiep`.
- **An toàn:** ẩn mã, cắt link trên cả mail rồi mới chia phần, nên mã nằm vắt qua chỗ cắt vẫn bị ẩn. Mỗi phần vẫn tối đa 12.000 ký tự.
- **Tương thích:** không gửi `tu_ky_tu` thì kết quả như cũ, thêm một trường. Client cũ không phải sửa.
- **Quay lui:** deploy lại commit trước.
