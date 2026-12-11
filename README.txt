HÀNH TÍNH SỐ ERP V4.0 — HƯỚNG DẪN CHẠY GIẢ LẬP TRÊN RENDER (DB TRỐNG)

1. Đưa source lên GitHub:
   - Đưa app.py, requirements.txt, setup_db.py, README.txt (cùng các thư mục giao diện/tĩnh nếu có) lên repository GitHub.
   - Không đẩy file chứa mật khẩu thật lên repo.

2. Tạo Web Service trên Render.com:
   - Kết nối tới repo GitHub vừa tạo.
   - Runtime: Python.
   - Build Command: pip install -r requirements.txt
   - Start Command: gunicorn app:app --bind 0.0.0.0:$PORT

3. Biến môi trường (Environment Variables) trên Render:
   - Khi chạy giả lập DB trống: KHÔNG cần khai báo MYSQL_* (app sẽ tự khởi tạo SQLite trống tại HTS_DATA_DIR hoặc thư mục home).
   - Tùy chọn thêm:
     + HTS_DATA_DIR=/tmp/hts_data
     + HTS_HTTPS=0
     + HTS_ADMIN_PASSWORD=MatKhauManhTren12KyTu (nếu không đặt, mặc định tạm là Admin@123456 — nên đổi ngay sau khi đăng nhập).

4. Lưu ý giả lập trên Render:
   - Gói miễn phí của Render có thể reset đĩa tạm khi redeploy/restart và tự ngủ khi không có truy cập.
   - Chỉ dùng để test/demo giao diện và luồng cơ bản với DB trống.

---
GHI CHÚ BẢN GỐC CPANEL:
- Khi triển khai chính thức trên hosting cPanel có MySQL 8/MariaDB, đặt đủ biến MYSQL_HOST, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DATABASE, HTS_DATA_DIR, HTS_HTTPS=1, HTS_ADMIN_PASSWORD và chạy python setup_db.py.
- Phiếu bán hàng là phiếu nội bộ, không phải hóa đơn điện tử thuế.