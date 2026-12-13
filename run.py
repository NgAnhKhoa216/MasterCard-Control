"""Chạy máy chủ để phát triển/kiểm thử: python run.py  rồi mở http://127.0.0.1:8000
Người dùng chạy launcher.py (cửa sổ riêng). Chỉ nghe 127.0.0.1: phần mềm không dùng qua mạng."""
import os

from app.web import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), debug=False)
