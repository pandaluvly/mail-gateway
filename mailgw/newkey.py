"""Tạo API key: key ra stdout (cất ngay vào nơi giữ bí mật), giá trị cho biến API_KEY_<TÊN> ra stderr.

python3 -m mailgw.newkey [quyền] [hộp]     mặc định: doc *
"""
import sys

from .config import hash_key, new_key

if __name__ == "__main__":
    rights = sys.argv[1] if len(sys.argv) > 1 else "doc"
    boxes = sys.argv[2] if len(sys.argv) > 2 else "*"
    key = new_key()
    print(key)
    print(f"{hash_key(key)}|{rights}|{boxes}", file=sys.stderr)
