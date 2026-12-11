import re
import socket
import ipaddress
import sqlite3
import pymysql
import json
from datetime import timezone, timedelta

import secrets
import uuid
import io
import os
from pathlib import Path
from datetime import datetime
from functools import wraps

from flask import (
    Flask, request, redirect, url_for,
    render_template_string, send_from_directory,
    session, abort, flash, send_file
)
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image, ImageOps
from waitress import serve
import qrcode
import openpyxl

BASE = Path(os.environ.get("HTS_DATA_DIR", str(Path.home() / "hts_private"))).resolve()
BASE.mkdir(parents=True, exist_ok=True)
DATA = BASE / "database"
UPLOAD = BASE / "uploads"
BACKUP = BASE / "backup"

for folder in [DATA, UPLOAD, BACKUP]:
    folder.mkdir(exist_ok=True)

DB = DATA / "repair_shop.db"
KEY = DATA / "secret.key"

if not KEY.exists():
    KEY.write_text(secrets.token_hex(32))

app = Flask(__name__)
app.secret_key = KEY.read_text()
try: KEY.chmod(0o600)
except OSError: pass
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024
app.config["MAX_FORM_MEMORY_SIZE"] = 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("HTS_HTTPS", "0") == "1"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

STATUS = [
    "Mới tiếp nhận", "Đang kiểm tra",
    "Chờ báo giá", "Chờ khách xác nhận",
    "Chờ linh kiện", "Đang sửa chữa",
    "Đã sửa xong", "Đã bàn giao",
    "Không sửa được"
]

CONDITIONS = [
    "Ngoại quan bình thường", "Vỏ trầy xước",
    "Vỏ móp méo", "Vỏ nứt bể",
    "Thiếu ốc vít", "Hư bản lề",
    "Máy đã qua sửa chữa", "Máy vào nước",
    "Màn hình trầy xước", "Màn hình nứt vỡ",
    "Bàn phím mất phím", "Chui sạc máy lỗi", "Không kiểm tra được"
]

FAULTS = [
    "Không lên nguồn", "Không lên hình",
    "Không nhận sạc", "Pin chai",
    "Tự tắt nguồn", "Máy quá nóng",
    "Treo logo", "Máy chạy chậm",
    "Lỗi Windows", "Màn hình xanh",
    "Màn hình sọc", "Màn hình nhấp nháy",
    "Lỗi RAM", "Lỗi SSD/HDD",
    "Lỗi bàn phím", "Lỗi touchpad",
    "Lỗi Wi-Fi", "Lỗi âm thanh",
    "Lỗi USB", "Lỗi VGA",
    "Vệ sinh máy", "Thay keo tản nhiệt",
    "Cài Windows", "Cài phần mềm",
    "Nâng cấp máy", "Cứu dữ liệu"
]

DEVICES = ['Laptop Dell', 'Laptop HP', 'Laptop Asus', 'Laptop Acer', 'Laptop Lenovo', 'Laptop MSI', 'Laptop Samsung', 'Laptop LG', 'Laptop Gigabyte', 'Microsoft Surface', 'MacBook Air', 'MacBook Pro', 'Máy tính bàn PC', 'Máy All in One', 'Máy chủ Server', 'Máy in Canon', 'Máy in HP', 'Máy in Brother', 'Máy in Epson', 'Màn hình LCD', 'Mainboard', 'Card VGA', 'Nguồn PSU', 'Thiết bị khác']
ACCESSORIES = ['Không có', 'Túi chống sốc', 'Sạc', 'Đầu chuột', 'Chuột', 'Balo', 'Túi']

FIELDS = [
    ("customer", "Tên khách hàng"),
    ("phone", "Số điện thoại"),
    ("device", "Tên máy"),
    ("model", "Model"),
    ("serial", "Serial / Service Tag"),
    ("config", "Cấu hình máy"),
    ("issue", "Lỗi khác"),
    ("accessories", "Phụ kiện nhận kèm"),
    ("due", "Ngày hẹn trả"),
    ("estimate", "Chi phí dự kiến"),
    ("deposit", "Tiền đặt cọc"),
    ("total", "Thành tiền"),
    ("warranty", "Bảo hành")
]

DB_ERRORS = (pymysql.IntegrityError, sqlite3.IntegrityError)

def use_mysql():
    return bool(os.environ.get("MYSQL_HOST") or os.environ.get("MYSQL_USER") or os.environ.get("MYSQL_DATABASE"))

class Connection:
    def __init__(self):
        self.is_mysql = use_mysql()
        if self.is_mysql:
            self.raw = pymysql.connect(
                host=os.environ.get('MYSQL_HOST', 'localhost'),
                user=os.environ['MYSQL_USER'],
                password=os.environ['MYSQL_PASSWORD'],
                database=os.environ['MYSQL_DATABASE'],
                charset='utf8mb4',
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=False
            )
        else:
            self.raw = sqlite3.connect(str(DB), check_same_thread=False)
            self.raw.row_factory = sqlite3.Row

    def execute(self, sql, args=()):
        cur = self.raw.cursor()
        s = sql.replace(' WHERE key=', ' WHERE `key`=')
        s = re.sub(r'\s+FOR UPDATE\b', '', s, flags=re.IGNORECASE)
        if self.is_mysql:
            s = s.replace('INSERT OR IGNORE', 'INSERT IGNORE')
            s = s.replace("printf('SC%06d',id)", "CONCAT('SC',LPAD(id,GREATEST(6,LENGTH(id)),'0'))")
            s = s.replace('MAX(6,LENGTH(id))', 'GREATEST(6,LENGTH(id))')
            cur.execute(s.replace('?', '%s'), tuple(args))
        else:
            s = s.replace('INSERT IGNORE', 'INSERT OR IGNORE')
            s = s.replace("CONCAT('SC',LPAD(id,GREATEST(6,LENGTH(id)),'0'))", "printf('SC%06d',id)")
            s = s.replace('GREATEST(6,LENGTH(id))', 'MAX(6,LENGTH(id))')
            s = re.sub(r'BIGINT\s+PRIMARY\s+KEY\s+AUTO_INCREMENT', 'INTEGER PRIMARY KEY AUTOINCREMENT', s, flags=re.IGNORECASE)
            s = re.sub(r'\bTINYINT\b', 'INTEGER', s, flags=re.IGNORECASE)
            s = s.replace('%s', '?')
            cur.execute(s, tuple(args))
        return cur

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    def executescript(self, sql):
        for stmt in sql.split(';'):
            part = stmt.strip()
            if part:
                suffix = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" if (self.is_mysql and part.upper().startswith("CREATE TABLE")) else ""
                self.execute(part + suffix)

def db():
    return Connection()

def query(sql, args=()):
    conn = db()
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()

def execute(sql, args=()):
    conn = db()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()

def init():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS settings (
        `key` VARCHAR(100) PRIMARY KEY,
        value TEXT
    );

    CREATE TABLE IF NOT EXISTS staff (
        id BIGINT PRIMARY KEY AUTO_INCREMENT,
        name VARCHAR(190) UNIQUE NOT NULL
    );

    CREATE TABLE IF NOT EXISTS jobs (
        id BIGINT PRIMARY KEY AUTO_INCREMENT,
        token VARCHAR(100) UNIQUE,
        created TEXT,
        customer TEXT,
        phone TEXT,
        device TEXT,
        model TEXT,
        serial TEXT,
        config TEXT,
        accessories TEXT,
        conditions TEXT,
        faults TEXT,
        condition_note TEXT,
        issue TEXT,
        technician TEXT,
        status TEXT,
        diagnosis TEXT,
        solution TEXT,
        due TEXT,
        estimate BIGINT DEFAULT 0,
        deposit BIGINT DEFAULT 0,
        total BIGINT DEFAULT 0,
        warranty TEXT,
        deleted BIGINT DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS photos (
        id BIGINT PRIMARY KEY AUTO_INCREMENT,
        job_id BIGINT,
        filename TEXT
    );
    """)

    admin_pass = os.environ.get("HTS_ADMIN_PASSWORD") or "Admin@123456"
    defaults = {
        "shop": "HÀNH TÍNH SỐ",
        "tax": "",
        "address": "",
        "phone": "",
        "hotline": "",
        "logo": "",
        "public_url": "",
        "password": generate_password_hash(admin_pass)
    }

    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings VALUES (?,?)",
            (key, value)
        )

    conn.execute(
        "INSERT OR IGNORE INTO staff(name) VALUES (?)",
        ("Kỹ thuật viên 01",)
    )
    conn.commit()
    conn.close()

def settings():
    return {
        r["key"]: r["value"]
        for r in query("SELECT * FROM settings")
    }

def format_phone(value):
    raw = str(value or "")
    digits = raw.replace(".", "").replace(" ", "").replace("-", "")
    if len(digits) == 10 and digits.isascii() and digits.isdigit() and digits.startswith("0"):
        return digits[:4] + "." + digits[4:7] + "." + digits[7:]
    return raw

def money(value):
    return f"{int(value or 0):,}".replace(",", ".") + " đ"

def code(job):
    return f"SC{job['id']:06d}"

def get_job(jid):
    rows = query(
        "SELECT * FROM jobs WHERE id=?", (jid,)
    )
    if not rows:
        abort(404)
    return rows[0]

def csrf():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(24)
    return session["csrf"]

@app.before_request
def protect_post():
    if request.method == "POST":
        token = request.form.get("csrf", "")
        if not secrets.compare_digest(token, csrf()):
            abort(403)

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped

@app.before_request
def enforce_roles():
    user = session.get('user')
    if user and user != 'admin' and not query('SELECT id FROM accounts WHERE username=? AND active=1', (user,)):
        session.clear()
        return redirect('/login')
    if request.endpoint in {'staff', 'update_staff', 'setting_page', 'backup', 'export', 'delete', 'restore', 'trash', 'delete_photo', 'accounts', 'receive_stock', 'new_product', 'void_sale', 'edit_product', 'report'} and not session.get('admin'):
        abort(403)

CSS = """
.pagination{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:16px}.page-links{display:flex;gap:6px;flex-wrap:wrap}.page-links [aria-current=page]{cursor:default}
*{box-sizing:border-box}
body{margin:0;background:#f1f5f9;color:#172033;
font:15px "Segoe UI", Arial, sans-serif}
h2{font-size:22px;font-weight:600}
h3{font-size:16px;font-weight:600}
header{background:#142d4e;color:white;padding:18px}
header h2{margin:0 0 14px}
nav{display:flex;gap:8px;flex-wrap:wrap}
nav a{color:white;padding:8px;text-decoration:none}
nav a.receive{background:#dc2626;border-radius:7px;font-weight:bold}
.important,.checks .important{color:#dc2626;font-size:16px;font-weight:bold}
textarea[name=issue]{color:inherit;font:inherit;font-weight:normal}
main{max-width:1450px;margin:auto;padding:20px}
.card{background:white;border:1px solid #dce3ec;
border-radius:12px;padding:20px;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);
gap:15px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);
gap:12px}
.stat{background:white;padding:20px;border-radius:12px}
.stat b{display:block;font-size:28px;margin-top:10px}
.full{grid-column:1/-1}
label{display:block;font-weight:600;margin-bottom:7px}
input,select,textarea{width:100%;padding:11px;
border:1px solid #cbd5e1;border-radius:7px;
font:inherit;background:white}
textarea{min-height:75px;resize:vertical}
input[type=checkbox]{width:auto}
.checks{display:grid;grid-template-columns:repeat(3,1fr);
gap:8px}
.checks label{font-weight:normal;background:#f8fafc;
padding:9px;border-radius:6px}
button,.btn{display:inline-block;background:#2563eb;
color:white;border:0;padding:10px 14px;border-radius:7px;
text-decoration:none;cursor:pointer;font-family:inherit;font-size:14px;font-weight:600}
.gray{background:#64748b}.red{background:#dc2626}
.green{background:#15803d}
.actions{display:flex;gap:7px;flex-wrap:wrap;margin:12px 0}
table{width:100%;border-collapse:collapse;min-width:850px}
th,td{text-align:left;padding:12px;
border-bottom:1px solid #e2e8f0;vertical-align:top}
th{background:#f8fafc}
.scroll{overflow:auto}
.quick-status{min-width:170px;font-weight:600;background:#e0edff;color:#1648a0;border-color:#c3d8fa;cursor:pointer}
.quick-status.st-1,.quick-status.st-2,.quick-status.st-3,.quick-status.st-4,.quick-status.st-5{background:#fff3cd;color:#854d0e;border-color:#f2d48a}
.quick-status.st-6,.quick-status.st-7{background:#dcfce7;color:#166534;border-color:#86efac}
.quick-status.st-8{background:#fee2e2;color:#991b1b;border-color:#fca5a5}
.pill{background:#e0edff;color:#1648a0;
padding:6px 9px;border-radius:12px;display:inline-block}
.job-images{display:flex;flex-wrap:wrap;gap:5px;min-width:110px;max-width:180px}
.job-thumb img{width:50px;height:50px;object-fit:cover;border:1px solid #cbd5e1;border-radius:5px}
#hover-photo{position:fixed;z-index:1000;right:20px;top:15vh;pointer-events:none;background:white;padding:8px;box-shadow:0 8px 32px #0005;border-radius:10px}
#hover-photo img{display:block;max-width:min(440px,45vw);max-height:65vh;object-fit:contain}
#photo-view{border:0;border-radius:12px;padding:12px;max-width:96vw;max-height:96vh}
#photo-view::backdrop{background:#000b}
#photo-view img{display:block;max-width:88vw;max-height:80vh;object-fit:contain;margin-top:8px}
.upload-head{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;color:#243b59;font-size:14px}
.upload-zone{display:flex;align-items:center;justify-content:center;gap:8px;border:2px dashed #c5d1e0;border-radius:12px;background:#f5f8fb;padding:12px;color:#243b59;cursor:pointer;text-align:center;font-size:14px;font-weight:normal}
.upload-zone:hover,.upload-zone:focus{border-color:#2563eb;background:#eaf2ff}
.upload-zone svg{width:17px;height:17px;fill:#2563eb;flex-shrink:0}
.upload-tools{display:flex;justify-content:center;gap:8px;margin-top:6px}
.upload-tools button{background:transparent;color:#2563eb;padding:4px;font-size:13px}
.pending-images{display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.pending-images img{width:100px;height:85px;object-fit:cover;border-radius:6px}
.pending-images button{display:block;margin-top:4px}
.photos{display:flex;flex-wrap:wrap;gap:12px}
.photos img{width:150px;height:120px;object-fit:cover;
border-radius:8px}
.msg{background:#dcfce7;padding:12px;margin-bottom:12px}
small{color:#64748b}
@media(max-width:700px){
main{padding:10px}.grid{grid-template-columns:1fr}
.stats,.checks{grid-template-columns:repeat(2,1fr)}
.full{grid-column:auto}.card{padding:14px}
}
@media print{
header,.no-print{display:none!important}
body{background:white}main{padding:0}
.card{border:0;box-shadow:none;padding:0}
}
"""

BASE_HTML = """
<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport"
content="width=device-width,initial-scale=1">
<title>{{ title }} - {{ shop.shop }}</title>
<style>""" + CSS + """</style>
</head>
<body>
{% if session.get('user') and not public %}
<header>
<h2>{{ shop.shop }} | COMPUTER SERVICE</h2>
<nav>
<a href="/dashboard">Tổng quan</a><a href="/">Sửa chữa</a><a href="/inventory">Kho</a><a href="/sales">Bán hàng</a><a href="/sales/history">Phiếu bán</a>{% if session.get("admin") %}<a href="/accounts">Tài khoản</a><a href="/report">Báo cáo</a>{% endif %}
<a class="receive" href="/new">+ Tiếp nhận máy</a>
{% if session.get("admin") %}<a href="/staff">Nhân viên</a>
<a href="/lan">Chia sẻ Web</a>
<a href="/settings">Cài đặt</a>
<a href="/trash">Thùng rác</a>
<a href="/export">Xuất Excel</a>
<a href="/backup">Sao lưu</a>
{% endif %}<a href="/logout">Đăng xuất</a>
</nav>
</header>
{% endif %}
<main>
{% for msg in get_flashed_messages() %}
<div class="msg">{{ msg }}</div>
{% endfor %}
<!-- CONTENT -->
</main>
</body>
</html>
"""

def page(content, title="", **kwargs):
    shop = settings()
    shop.pop("password", None)
    return render_template_string(
        BASE_HTML.replace("<!-- CONTENT -->", content),
        title=title, shop=shop,
        money=money, code=code, csrf=csrf, format_phone=format_phone,
        **kwargs
    )

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        account = query('SELECT * FROM accounts WHERE username=? AND active=1', (username,))
        hashed = settings().get('password', '') if username == 'admin' else (account[0]['password'] if account else '')
        if hashed and check_password_hash(hashed, password):
            session.clear()
            session['user'] = username
            session['admin'] = username == 'admin'
            session.permanent = True
            return redirect('/dashboard')
        flash("Sai tài khoản hoặc mật khẩu")

    return page("""
    <div class="card" style="max-width:400px;margin:50px auto">
    <h2>Đăng nhập quản lý</h2>
    <form method="post">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <label>Tài khoản</label>
    <input name="username" value="admin" required>
    <br><br>
    <label>Mật khẩu</label>
    <input name="password" type="password" required>
    <br><br>
    <button>Đăng nhập</button>
    </form></div>
    """, "Đăng nhập")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
@login_required
def index():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")

    sql = "SELECT * FROM jobs WHERE deleted=0"
    args = []

    if q:
        sql += """ AND (
        customer LIKE ? OR phone LIKE ?
        OR device LIKE ? OR model LIKE ?
        OR serial LIKE ?
        OR printf('SC%06d',id) LIKE ?)"""
        args += ["%" + q + "%"] * 6

    if status:
        sql += " AND status=?"
        args.append(status)

    per_page = 5
    total_filtered = query("SELECT COUNT(*) AS n FROM (" + sql + ") AS filtered", args)[0]["n"]
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    current_page = min(total_pages, max(1, request.args.get("page", 1, type=int)))
    offset = (current_page - 1) * per_page
    jobs = query(sql + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [per_page, offset])
    photo_map = {}
    for photo in query("SELECT * FROM photos ORDER BY id"):
        photo_map.setdefault(photo["job_id"], []).append(photo)
    all_jobs = query(
        "SELECT * FROM jobs WHERE deleted=0"
    )

    stats = [
        len(all_jobs),
        sum(j["status"] not in [
            "Đã bàn giao", "Đã sửa xong",
            "Không sửa được"
        ] for j in all_jobs),
        sum(j["status"] == "Đã sửa xong"
            for j in all_jobs),
        sum(j["total"] or 0 for j in all_jobs
            if j["status"] == "Đã bàn giao")
    ]

    return page("""
    <h2>Tổng quan sửa chữa</h2>
    <div class="stats">
    {% for label,value in zip(labels,stats) %}
    <div class="stat">{{label}}<b>{{value}}</b></div>
    {% endfor %}
    </div>
    <br>
    <div class="card">
    <form class="grid">
    <input name="q" value="{{q}}"
    placeholder="Tìm tên khách, SĐT, serial, mã phiếu">
    <select name="status">
    <option value="">Tất cả trạng thái</option>
    {% for s in statuses %}
    <option {% if s==status %}selected{% endif %}>
    {{s}}</option>
    {% endfor %}
    </select>
    <div class="actions">
    <button>Tìm kiếm</button>
    <a class="btn red" href="/new">+ Tiếp nhận máy</a>
    </div>
    </form>
    <div class="scroll">
    <table>
    <tr><th>Mã phiếu</th><th>Khách hàng</th>
    <th>Thiết bị</th><th class="important">Lỗi</th>
    <th>Kỹ thuật viên</th><th>Trạng thái</th>
    <th>Hình ảnh</th><th>Thao tác</th></tr>
    {% for j in jobs %}
    <tr>
    <td><b>{{code(j)}}</b><br>
    <small>{{j.created}}</small></td>
    <td style="color:#dc2626;font-size:16px">{{j.customer}}<br><span>{{format_phone(j.phone)}}</span></td>
    <td><b>{{j.device}}</b><br>{{j.model}}</td>
    <td class="important">{{ [j.faults or '', j.issue or ''] | reject('equalto', '') | join(', ') }}</td>
    <td>{{j.technician}}</td>
    <td><form method="post" action="{{url_for('quick_status', jid=j.id)}}">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <input type="hidden" name="q" value="{{q}}">
    <input type="hidden" name="filter_status" value="{{status}}">
    <input type="hidden" name="page" value="{{current_page}}">
    <select name="status" aria-label="Trạng thái {{code(j)}}" class="quick-status st-{{statuses.index(j.status) if j.status in statuses else 0}}" onchange="this.form.submit()">
    {% for s in statuses %}<option value="{{s}}" {% if s==j.status %}selected{% endif %}>{{s}}</option>{% endfor %}
    </select><noscript><button>Lưu</button></noscript>
    </form></td>
    <td><div class="job-images">
    {% for p in photo_map.get(j.id, []) %}
    <a href="{{url_for('image',filename=p.filename)}}" target="_blank" rel="noopener" class="job-thumb"><img loading="lazy" src="{{url_for('image',filename=p.filename)}}" alt="Ảnh tiếp nhận {{code(j)}}"></a>
    {% else %}<small>Chưa có ảnh</small>{% endfor %}
    </div></td>
    <td><div class="actions">
    <a class="btn" href="/edit/{{j.id}}">Sửa</a>
    <a class="btn gray" href="/print/{{j.id}}">In</a>
    <a class="btn green" href="/share/{{j.id}}">Link</a>
    <form method="post" action="/delete/{{j.id}}"
    onsubmit="return confirm('Chuyển vào thùng rác?')">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <button class="red">Xóa</button>
    </form></div></td>
    </tr>
    {% else %}
    <tr><td colspan="8">Chưa có phiếu sửa chữa.</td></tr>
    {% endfor %}
    </table></div>
    <div class="pagination">
      <small>Hiển thị {{offset+1 if total_filtered else 0}}–{{offset+jobs|length}} / {{total_filtered}} phiếu · Trang {{current_page}}/{{total_pages}}</small>
      <div class="page-links">
      {% if current_page > 1 %}<a class="btn gray" href="{{url_for('index',q=q,status=status,page=current_page-1)}}">‹ Trước</a>{% endif %}
      {% for p in page_numbers %}
        {% if p == current_page %}<span class="btn" aria-current="page">{{p}}</span>
        {% else %}<a class="btn gray" href="{{url_for('index',q=q,status=status,page=p)}}">{{p}}</a>{% endif %}
      {% endfor %}
      {% if current_page < total_pages %}<a class="btn gray" href="{{url_for('index',q=q,status=status,page=current_page+1)}}">Sau ›</a>{% endif %}
      </div>
    </div></div>
    <div id="hover-photo" hidden><img alt="Ảnh xem trước"></div>
    <dialog id="photo-view"><button type="button" aria-label="Đóng">Đóng ×</button><img alt="Ảnh tiếp nhận"></dialog>
    <script>
    (()=>{
      const hover=document.getElementById('hover-photo'), dialog=document.getElementById('photo-view');
      document.querySelectorAll('.job-thumb').forEach(a=>{
        a.addEventListener('pointerenter',e=>{if(e.pointerType==='mouse'){hover.querySelector('img').src=a.href;hover.hidden=false;}});
        a.addEventListener('pointerleave',()=>hover.hidden=true);
        a.addEventListener('click',e=>{if(!dialog.showModal)return;e.preventDefault();hover.hidden=true;dialog.querySelector('img').src=a.href;dialog.showModal();});
      });
      dialog.querySelector('button').onclick=()=>dialog.close();
      dialog.addEventListener('click',e=>{if(e.target===dialog)dialog.close();});
    })();
    </script>
    """, "Tổng quan", jobs=jobs, q=q, photo_map=photo_map,
        status=status, statuses=STATUS,
        current_page=current_page, total_pages=total_pages, total_filtered=total_filtered, offset=offset,
        page_numbers=sorted(set([1, total_pages] + list(range(max(1,current_page-2), min(total_pages,current_page+2)+1)))),
        stats=stats[:3]+[money(stats[3])],
        labels=["Tổng phiếu", "Đang xử lý",
                "Đã sửa xong", "Doanh thu bàn giao"],
        zip=zip)

@app.post("/status/<int:jid>")
@login_required
def quick_status(jid):
    value = request.form.get("status", "")
    if value not in STATUS:
        abort(400)
    if get_job(jid).get("deleted"):
        abort(404)
    execute("UPDATE jobs SET status=? WHERE id=? AND deleted=0", (value, jid))
    flash("Đã cập nhật trạng thái phiếu " + f"SC{jid:06d}")
    return redirect(url_for("index", q=request.form.get("q", ""), status=request.form.get("filter_status", ""), page=request.form.get("page", 1, type=int)))

def save_image(file):
    if not file or not file.filename:
        return None
    try:
        with Image.open(file.stream) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((1600, 1600))
            name = uuid.uuid4().hex + ".jpg"
            im.convert("RGB").save(
                UPLOAD / name, quality=85
            )
            return name
    except Exception:
        flash("Có ảnh không hợp lệ hoặc không được hỗ trợ")
        return None

@app.route("/new", methods=["GET", "POST"])
@app.route("/edit/<int:jid>", methods=["GET", "POST"])
@login_required
def edit(jid=None):
    job = get_job(jid) if jid else {}
    if job.get("deleted"):
        abort(404)

    if request.method == "POST":
        incoming = [f for f in request.files.getlist("photos") if f.filename]
        existing = query("SELECT COUNT(*) AS n FROM photos WHERE job_id=?", (jid,))[0]["n"] if jid else 0
        if incoming and existing + len(incoming) > 5:
            flash("Mỗi phiếu tối đa 5 ảnh. Vui lòng giảm số ảnh trước khi lưu.")
            return redirect(request.path)
        values = {}
        for key, label in FIELDS:
            value = request.form.get(key, "").strip()
            if key in ["estimate", "deposit", "total"]:
                try:
                    value = max(0, int(value or 0))
                except ValueError:
                    abort(400)
            values[key] = value

        selected = [x for x in ACCESSORIES[1:] if x in request.form.getlist("accessory_choices")]
        other = request.form.get("accessory_other", "").strip()
        values["accessories"] = ", ".join(selected + ([other] if other else [])) or "Không có"
        if not values["customer"] or not values["device"]:
            abort(400)

        values["conditions"] = ", ".join(
            request.form.getlist("conditions")
        )
        values["faults"] = ", ".join(
            request.form.getlist("faults")
        )
        values["technician"] = request.form.get(
            "technician", ""
        )
        values["status"] = request.form.get(
            "status", STATUS[0]
        )

        if values["status"] not in STATUS:
            abort(400)

        if jid:
            sql = ", ".join(k+"=?" for k in values)
            execute(
                "UPDATE jobs SET "+sql+" WHERE id=?",
                list(values.values())+[jid]
            )
        else:
            values["token"] = secrets.token_urlsafe(24)
            values["created"] = datetime.now(timezone(timedelta(hours=7))).strftime(
                "%d/%m/%Y %H:%M"
            )
            keys = ",".join(values)
            marks = ",".join("?" for k in values)
            jid = execute(
                f"INSERT INTO jobs({keys}) VALUES({marks})",
                list(values.values())
            )

        for file in request.files.getlist("photos"):
            name = save_image(file)
            if name:
                execute(
                    "INSERT INTO photos(job_id,filename) VALUES(?,?)",
                    (jid, name)
                )

        flash("Đã lưu phiếu sửa chữa " + f"SC{jid:06d}")
        return redirect(url_for("index"))

    photos = query(
        "SELECT * FROM photos WHERE job_id=?", (jid,)
    ) if jid else []

    saved_accessories = [x.strip() for x in (job.get("accessories") or "").split(",") if x.strip()]
    selected_accessories = [x for x in ACCESSORIES[1:] if x in saved_accessories]
    other_accessories = ", ".join(x for x in saved_accessories if x not in ACCESSORIES)
    if not selected_accessories and not other_accessories:
        selected_accessories = ["Không có"]
    return page("""
    <div class="card">
    <h2>{{code(j) if j else 'Tiếp nhận máy mới – V3.1'}}</h2>
    <form method="post" enctype="multipart/form-data">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <div class="grid">
    <div><label for="customer_name">Tên khách hàng</label><input id="customer_name" name="customer" list="customer_options" value="{{j.get('customer','') or ''}}" placeholder="Nhập tên hoặc chọn khách" required><datalist id="customer_options"><option value="Khách vãng lai"></option><option value="Khách lẻ"></option></datalist><button type="button" class="gray" style="margin-top:6px;padding:6px 10px" onclick="document.getElementById('customer_name').value='Khách vãng lai'">Khách vãng lai</button> <button type="button" class="gray" style="margin-top:6px;padding:6px 10px" onclick="document.getElementById('customer_name').value='Khách lẻ'">Khách lẻ</button></div>
    <div><label>Số điện thoại</label><input name="phone" type="tel" value="{{j.get('phone','') or ''}}"></div>
    <div><label>Tên máy</label><select name="device" required>
    <option value="">Chọn tên máy</option>
    {% if j.get('device') and j.device not in devices %}<option selected>{{j.device}}</option>{% endif %}
    {% for d in devices %}<option value="{{d}}" {% if j.get('device')==d %}selected{% endif %}>{{d}}</option>{% endfor %}
    </select></div>
    <div><label>Model</label><input name="model" value="{{j.get('model','') or ''}}"></div>
    <div class="full"><label>Serial / Service Tag</label><input name="serial" value="{{j.get('serial','') or ''}}"></div>
    <div class="full"><label>Cấu hình máy</label><textarea name="config">{{j.get('config','') or ''}}</textarea></div>
    <div class="full">
    <h3>Tình trạng máy lúc nhận</h3>
    <div class="checks">
    {% for x in conditions %}
    <label><input type="checkbox"
    name="conditions" value="{{x}}"
    {% if x in (j.get('conditions') or '').split(', ') %}
    checked{% endif %}> {{x}}</label>
    {% endfor %}
    </div></div>

    <div class="full">
    <h3 class="important">Danh sách lỗi thường gặp</h3>
    <div class="checks">
    {% for x in faults %}
    <label class="important"><input type="checkbox"
    name="faults" value="{{x}}"
    {% if x in (j.get('faults') or '').split(', ') %}
    checked{% endif %}> {{x}}</label>
    {% endfor %}
    </div></div>

    <div class="full"><label>Lỗi khác</label><textarea name="issue" placeholder="Nhập thêm lỗi không có trong danh sách (nếu có)">{{j.get('issue','') or ''}}</textarea></div>
    <div class="full"><h3>Phụ kiện nhận kèm</h3><div class="checks">
    {% for x in accessories %}<label><input type="checkbox" name="accessory_choices" value="{{x}}" {% if x in selected_accessories %}checked{% endif %}> {{x}}</label>{% endfor %}
    </div><input name="accessory_other" placeholder="Phụ kiện khác" value="{{other_accessories}}"></div>
    {% for key,label in fields if key in ['due','estimate','deposit','total','warranty'] %}
    <div><label>{{label}}</label><input name="{{key}}" value="{{j.get(key,'') if j.get(key) is not none else ''}}" type="{{'number' if key in nums else 'date' if key=='due' else 'text'}}" {% if key in nums %}min="0"{% endif %}></div>
    {% endfor %}

    <div>
    <label>Kỹ thuật viên phụ trách</label>
    <select name="technician">
    <option value="">Chưa phân công</option>
    {% for s in staff %}
    <option {% if j.get('technician')==s.name %}
    selected{% endif %}>{{s.name}}</option>
    {% endfor %}
    </select></div>

    <div><label>Trạng thái</label>
    <select name="status">
    {% for s in statuses %}
    <option {% if j.get('status')==s %}
    selected{% endif %}>{{s}}</option>
    {% endfor %}
    </select></div>

    <div class="full">
    <div class="upload-head"><b>Hình ảnh máy lúc nhận (Tối đa 5 ảnh)</b><span id="photo-count">{{photos|length}}/5 ảnh</span></div>
    <label class="upload-zone" for="gallery-photos" tabindex="0" id="upload-zone">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5l2-2h4l2 2h4a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zm4 3a5 5 0 1 0 0 10 5 5 0 0 0 0-10z"/></svg>
    Bấm chọn ảnh / Chụp camera hoặc dán Ctrl+V</label>
    <input type="file" id="gallery-photos" name="photos" accept="image/*" multiple hidden>
    <input type="file" id="camera-photos" accept="image/*" capture="environment" hidden>
    <div class="upload-tools"><button type="button" onclick="document.getElementById('camera-photos').click()">Chụp camera</button></div>
    <small id="photo-message" role="status"></small>
    <div id="pending-images" class="pending-images"></div>
    </div></div>

    <div class="actions">
    <button class="green">Lưu phiếu</button>
    {% if j %}
    <a class="btn" href="/print/{{j.id}}">In phiếu</a>
    <a class="btn" href="/share/{{j.id}}">Gửi link</a>
    {% endif %}
    <a class="btn gray" href="/">Quay lại</a>
    </div></form>

    <div class="photos">
    {% for p in photos %}
    <div>
    <a href="/image/{{p.filename}}" target="_blank">
    <img src="/image/{{p.filename}}"></a>
    <form method="post" action="/photo/delete/{{p.id}}"
    onsubmit="return confirm('Xóa ảnh này?')">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <button class="red">Xóa ảnh</button>
    </form></div>
    {% endfor %}
    </div></div>
    <script>
    (()=>{
      if(typeof DataTransfer==='undefined')return;
      const camera=document.getElementById('camera-photos'), gallery=document.getElementById('gallery-photos'), preview=document.getElementById('pending-images');
      let files=[], urls=[];
      const existing={{photos|length}}, limit=Math.max(0,5-existing), count=document.getElementById('photo-count'), msg=document.getElementById('photo-message'), zone=document.getElementById('upload-zone');
      function add(incoming){
        const images=[...incoming].filter(f=>f.type.startsWith('image/') || /\\.(jpg|jpeg|png|webp|gif|bmp|heic)$/i.test(f.name));
        const room=Math.max(0,limit-files.length);
        msg.textContent=images.length>room?'Chỉ được lưu tối đa 5 ảnh mỗi phiếu.':'';
        files.push(...images.slice(0,room));refresh();
      }
      zone.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();gallery.click();}});
      document.addEventListener('paste',e=>{const images=[...(e.clipboardData?.files||[])].filter(f=>f.type.startsWith('image/'));if(images.length){e.preventDefault();add(images);}});
      zone.addEventListener('dragover',e=>e.preventDefault());
      zone.addEventListener('drop',e=>{e.preventDefault();add(e.dataTransfer.files);});
      function refresh(){
        count.textContent=(existing+files.length)+"/5 ảnh";
        const dt=new DataTransfer();files.forEach(f=>dt.items.add(f));gallery.files=dt.files;camera.value='';
        urls.forEach(u=>URL.revokeObjectURL(u));urls=[];preview.replaceChildren();
        files.forEach((f,i)=>{const box=document.createElement('div'), img=document.createElement('img'), btn=document.createElement('button');
          const u=URL.createObjectURL(f);urls.push(u);img.src=u;img.alt=f.name;
          btn.type='button';btn.className='red';btn.textContent='Bỏ ảnh';btn.onclick=()=>{files.splice(i,1);refresh();};box.append(img,btn);preview.append(box);});
      }
      [camera,gallery].forEach(input=>input.addEventListener('change',()=>{add(input.files);}));
    })();
    const choices = [...document.querySelectorAll('[name=accessory_choices]')];
    const none = choices[0], other = document.querySelector('[name=accessory_other]');
    function sync(){none.checked = !choices.slice(1).some(x=>x.checked) && !other.value.trim();}
    choices.forEach(x=>x.addEventListener('change',()=>{if(x===none && none.checked){choices.slice(1).forEach(y=>y.checked=false);other.value='';}sync();}));
    other.addEventListener('input',sync);
    </script>
    """, "Tiếp nhận", j=job,
        devices=DEVICES, accessories=ACCESSORIES,
        selected_accessories=selected_accessories, other_accessories=other_accessories,
        fields=FIELDS, photos=photos,
        staff=query("SELECT * FROM staff ORDER BY name"),
        conditions=CONDITIONS, faults=FAULTS,
        statuses=STATUS,
        long=["config", "issue", "accessories"],
        nums=["estimate", "deposit", "total"])

@app.route("/image/<filename>")
@login_required
def image(filename):
    return send_from_directory(UPLOAD, filename)

@app.post("/photo/delete/<int:pid>")
@login_required
def delete_photo(pid):
    rows = query(
        "SELECT * FROM photos WHERE id=?", (pid,)
    )
    if not rows:
        abort(404)
    p = rows[0]
    execute("DELETE FROM photos WHERE id=?", (pid,))
    (UPLOAD / p["filename"]).unlink(missing_ok=True)
    return redirect("/edit/"+str(p["job_id"]))

@app.post("/delete/<int:jid>")
@login_required
def delete(jid):
    execute(
        "UPDATE jobs SET deleted=1 WHERE id=?", (jid,)
    )
    return redirect("/")

@app.post("/restore/<int:jid>")
@login_required
def restore(jid):
    execute(
        "UPDATE jobs SET deleted=0 WHERE id=?", (jid,)
    )
    return redirect("/trash")

@app.route("/trash")
@login_required
def trash():
    return page("""
    <div class="card"><h2>Thùng rác</h2>
    {% for j in jobs %}
    <p>{{code(j)}} - {{j.customer}} - {{j.device}}</p>
    <form method="post" action="/restore/{{j.id}}">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <button>Khôi phục</button></form><hr>
    {% else %}Thùng rác trống{% endfor %}
    </div>
    """, "Thùng rác", jobs=query(
        "SELECT * FROM jobs WHERE deleted=1"
    ))

@app.route("/staff", methods=["GET", "POST"])
@login_required
def staff():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if name:
            execute(
                "INSERT OR IGNORE INTO staff(name) VALUES(?)",
                (name,)
            )
        return redirect("/staff")

    return page("""
    <div class="card"><h2>Quản lý kỹ thuật viên</h2>
    <form method="post">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <input name="name" placeholder="Tên nhân viên" required>
    <br><br><button>+ Thêm nhân viên</button>
    </form><hr>
    {% for s in staff %}
    <form method="post" action="/staff/update/{{s.id}}">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <input name="name" value="{{s.name}}" required>
    <div class="actions">
    <button>Lưu tên</button>
    <button class="red" name="remove" value="1"
    onclick="return confirm('Xóa khỏi danh sách?')">
    Xóa</button></div></form>
    {% endfor %}</div>
    """, "Nhân viên", staff=query("SELECT * FROM staff"))

@app.post("/staff/update/<int:sid>")
@login_required
def update_staff(sid):
    if request.form.get("remove"):
        execute("DELETE FROM staff WHERE id=?", (sid,))
    else:
        name = request.form.get("name", "").strip()
        if name:
            try:
                execute(
                    "UPDATE staff SET name=? WHERE id=?",
                    (name, sid)
                )
            except DB_ERRORS:
                flash("Tên nhân viên đã tồn tại")
    return redirect("/staff")

@app.route("/settings", methods=["GET", "POST"])
@login_required
def setting_page():
    if request.method == "POST":
        for key in [
            "shop", "tax", "address",
            "phone", "hotline", "public_url"
        ]:
            execute(
                "UPDATE settings SET value=? WHERE key=?",
                (request.form.get(key, "").strip(), key)
            )

        logo = save_image(request.files.get("logo"))
        if logo:
            execute(
                "UPDATE settings SET value=? WHERE key='logo'",
                (logo,)
            )

        password = request.form.get("password", "")
        if password:
            if len(password) < 12:
                flash("Mật khẩu cần ít nhất 12 ký tự")
            else:
                execute(
                    "UPDATE settings SET value=? WHERE key='password'",
                    (generate_password_hash(password),)
                )

        flash("Đã lưu thông tin cửa hàng")
        return redirect("/settings")

    return page("""
    <div class="card"><h2>Cài đặt cửa hàng</h2>
    <form method="post" enctype="multipart/form-data">
    <input type="hidden" name="csrf" value="{{csrf()}}">
    <div class="grid">
    {% for k,label in fields %}
    <div><label>{{label}}</label>
    <input name="{{k}}" value="{{shop[k]}}"></div>
    {% endfor %}
    <div class="full">
    <label>Logo cửa hàng</label>
    {% if shop.logo %}
    <img src="/image/{{shop.logo}}" width="120"><br>
    {% endif %}
    <input type="file" name="logo" accept="image/*">
    </div>
    <div class="full">
    <label>Đổi mật khẩu Admin</label>
    <input type="password" name="password"
    placeholder="Để trống nếu không đổi">
    </div></div>
    <br><button>Lưu cài đặt</button>
    </form></div>
    """, "Cài đặt", fields=[
        ("shop", "Tên cửa hàng"),
        ("tax", "Mã số thuế"),
        ("address", "Địa chỉ"),
        ("phone", "Số điện thoại"),
        ("hotline", "Hotline"),
        ("public_url", "Địa chỉ web tra cứu")
    ])

def lan_addresses():
    found = []
    def add(value):
        try:
            ip = ipaddress.IPv4Address(value)
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast) and value not in found:
                found.append(value)
        except ValueError:
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 80))
            add(sock.getsockname()[0])
    except OSError:
        pass
    try:
        for entry in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(entry[4][0])
    except OSError:
        pass
    return found

@app.route('/lan')
@login_required
def lan_share():
    host = socket.gethostname().split('.')[0].lower()
    links = [('IP LAN', 'http://' + ip + ':8080') for ip in lan_addresses()]
    if re.fullmatch(r'[a-z0-9-]+', host):
        links.append(('Tên máy (cần DNS nội bộ)', 'http://' + host + ':8080'))
    return page('''
    <div class="card"><h2>Chia sẻ Web - Mạng LAN</h2>
    <p>Kết nối điện thoại hoặc máy tính bảng vào cùng Wi-Fi với máy chủ. Quét QR hoặc sao chép link bên dưới.</p>
    {% for label, link in links %}
    <div style="border:1px solid #dce3ec;border-radius:10px;padding:16px;margin:12px 0">
    <b>{{label}}</b><p><input readonly value="{{link}}" id="lan{{loop.index}}"></p>
    <div class="actions"><button type="button" onclick="copyLan('lan{{loop.index}}')">Sao chép link</button>
    <a class="btn green" href="{{link}}" target="_blank" rel="noopener">Mở Web</a></div>
    <img width="160" alt="QR truy cập" src="{{url_for('lan_qr', n=loop.index0)}}">
    </div>{% endfor %}
    <a class="btn" href="/lan">Làm mới địa chỉ IP</a>
    <p>IP có thể thay đổi khi đổi modem. Link IP cũ sẽ không còn đúng; mở lại trang này để lấy IP mới. Muốn giữ link cố định, đặt DHCP Reservation hoặc cấu hình DNS nội bộ cho tên hanhtinhso.</p>
    <p>Không mở port trên modem ra Internet. Máy chủ phải luôn bật.</p></div>
    <script>function copyLan(id){const e=document.getElementById(id);e.select();e.setSelectionRange(0,9999);if(document.execCommand('copy'))alert('Đã sao chép link');else alert('Hãy sao chép địa chỉ đang chọn');}</script>
    ''', 'Chia sẻ Web', links=links)

@app.route('/lan/qr/<int:n>')
@login_required
def lan_qr(n):
    links = ['http://' + ip + ':8080' for ip in lan_addresses()]
    host = socket.gethostname().split('.')[0].lower()
    if re.fullmatch(r'[a-z0-9-]+', host):
        links.append('http://' + host + ':8080')
    if n >= len(links):
        abort(404)
    out = io.BytesIO()
    qrcode.make(links[n]).save(out, format='PNG')
    out.seek(0)
    response = send_file(out, mimetype='image/png')
    response.headers['Cache-Control'] = 'no-store'
    return response

def tracking_url(j):
    base = settings().get("public_url", "").rstrip("/")
    if not base:
        base = request.host_url.rstrip("/")
        if request.host.split(":")[0] in ("localhost", "127.0.0.1"):
            ips = lan_addresses()
            if ips:
                base = "http://" + ips[0] + ":8080"
    return base + "/track/" + j["token"]

@app.route("/share/<int:jid>")
@login_required
def share(jid):
    j = get_job(jid)
    return page("""
    <div class="card"><h2>Gửi link tra cứu khách hàng</h2>
    <p>{{code(j)}} - {{j.device}}</p>
    <input id="link" value="{{link}}" readonly>
    <div class="actions">
    <button onclick="document.getElementById('link').select();
    document.execCommand('copy')">Sao chép link</button>
    <a class="btn" href="{{link}}" target="_blank">Mở link</a>
    </div>
    <img width="180" src="/qr/{{j.id}}">
    <p>Gửi link qua Zalo hoặc SMS.</p>
    <p>Link nội bộ chỉ dùng được trong mạng LAN/Wi-Fi.</p>
    </div>
    """, "Gửi link", j=j, link=tracking_url(j))

@app.route("/qr/<int:jid>")
@login_required
def qr(jid):
    img = qrcode.make(tracking_url(get_job(jid)))
    out = io.BytesIO()
    img.save(out, format="PNG")
    out.seek(0)
    return send_file(out, mimetype="image/png")

@app.route("/track/<token>")
def track(token):
    rows = query(
        "SELECT * FROM jobs WHERE token=? AND deleted=0",
        (token,)
    )
    if not rows:
        abort(404)

    return page("""
    <div class="card" style="max-width:600px;margin:auto">
    <h2 style="text-align:center">{{shop.shop}}</h2>
    <h3>Tra cứu tiến độ sửa chữa</h3><hr>
    <p>Mã phiếu: <b>{{code(j)}}</b></p>
    <p>Ngày nhận: {{j.created}}</p>
    <p>Thiết bị: {{j.device}} {{j.model}}</p>
    <p>Lỗi tiếp nhận: {{ [j.faults or '', j.issue or ''] | reject('equalto', '') | join(', ') }}</p>
    <p>Trạng thái: <span class="pill">{{j.status}}</span></p>
    <p>Ngày hẹn trả: {{j.due}}</p>
    <p>Chi phí dự kiến: {{money(j.estimate)}}</p>
    <p>Thành tiền: {{money(j.total)}}</p>
    <hr>{% if shop.phone or shop.hotline %}<p>{% if shop.phone %}SĐT: {{shop.phone}}{% endif %}{% if shop.phone and shop.hotline %} – {% endif %}{% if shop.hotline %}Hotline: {{shop.hotline}}{% endif %}</p>{% endif %}
    </div>
    """, "Tra cứu", j=rows[0], public=True)

@app.route("/print/<int:jid>")
@login_required
def print_job(jid):
    j = get_job(jid)
    return page("""
    <div class="no-print actions">
    <select id="paper" style="width:150px"
    onchange="changePaper(this.value)">
    <option value="80mm">K80</option>
    <option value="58mm">K58</option>
    <option value="148mm">A5</option>
    <option value="210mm">A4</option>
    </select>
    <button onclick="window.print()">In phiếu</button>
    <a class="btn gray" href="/">Quay lại</a>
    </div>
    <style id="printstyle">
    @page{size:80mm auto;margin:3mm}
    </style>
    <div class="card" id="receipt"
    style="max-width:80mm;margin:auto;font-size:12px">
    <div class="receipt-heading" style="text-align:center;line-height:1.25;overflow-wrap:anywhere">
    {% if shop.logo %}
    <img src="/image/{{shop.logo}}" alt="Logo" style="display:block;width:42px;max-height:26px;object-fit:contain;margin:0 auto 1px">
    {% endif %}
    <h2 class="fit-receipt-line" data-size="13" style="font-size:13px;font-weight:700;margin:1px 0;line-height:1.2;white-space:nowrap">{{shop.shop}}</h2>
    <div style="font-size:10px;font-weight:600;margin:2px 0">MUA BÁN - SỬA CHỮA MÁY TÍNH</div>
    <div style="font-size:11px;margin:3px 0">
    {% if shop.tax %}MST: {{shop.tax}}<br>{% endif %}
    {% if shop.address %}{{shop.address}}<br>{% endif %}
    <div class="fit-receipt-line" data-size="11" style="white-space:nowrap">{% if shop.phone %}SĐT: {{shop.phone}}{% endif %}{% if shop.phone and shop.hotline %} – {% endif %}{% if shop.hotline %}Hotline: {{shop.hotline}}{% endif %}</div>
    </div>
    <hr style="margin:5px 0">
    <h3 style="font-size:14px;margin:3px 0;line-height:1.25">PHIẾU TIẾP NHẬN</h3>
    <b style="font-size:12px">{{code(j)}}</b>
    </div><hr style="margin:5px 0">
    <p>Ngày nhận: {{j.created}}</p>
    {% for k,label in fields %}
    {% if k not in ['estimate','deposit','total','issue'] and j[k] %}
    <p ><b>{{label}}:</b> {{j[k]}}</p>
    {% elif k == "accessories" %}<p>Phụ kiện nhận kèm: Không có</p>
    {% endif %}
    {% endfor %}
    <p>Tình trạng: {{j.conditions}}</p>
    <p class="important">Lỗi: {{ [j.faults or '', j.issue or ''] | reject('equalto', '') | join(', ') }}</p>
    <p>Kỹ thuật viên: {{j.technician}}</p>
    <p>Trạng thái: {{j.status}}</p><hr>
    <p>Dự kiến: {{money(j.estimate)}}</p>
    <p>Đặt cọc: {{money(j.deposit)}}</p>
    <p>Thành tiền: {{money(j.total)}}</p>
    <p>Còn lại dự kiến:
    {{money((j.total or j.estimate or 0)-j.deposit)}}</p>
    <hr>
    <div style="display:flex;justify-content:space-between;
    height:70px">
    <b>Khách hàng</b><b>Người tiếp nhận</b>
    </div>
    <div style="text-align:center">
    <img src="/qr/{{j.id}}" width="100">
    <p>Quét QR để tra cứu sửa chữa</p>
    <b>Cảm ơn quý khách!</b>
    </div></div>
    <script>
    function fitReceiptLines(){
      document.querySelectorAll('#receipt .fit-receipt-line').forEach(el=>{
        let size=Number(el.dataset.size);
        el.style.fontSize=size+'px';
        while(el.scrollWidth>el.clientWidth && size>1){
          size-=0.25;
          el.style.fontSize=size+'px';
        }
      });
    }
    window.addEventListener('resize',fitReceiptLines);
    window.addEventListener('beforeprint',fitReceiptLines);
    window.addEventListener('afterprint',fitReceiptLines);
    if(document.fonts) document.fonts.ready.then(fitReceiptLines);
    fitReceiptLines();
    function changePaper(v){
      document.getElementById('receipt').style.maxWidth=v;
      let size=v==='148mm'?'A5':v==='210mm'?'A4':'auto';
      document.getElementById('printstyle').textContent=
        '@page{size:'+size+';margin:3mm}';
      fitReceiptLines();
    }
    </script>
    """, "In phiếu", j=j, fields=FIELDS)

@app.route("/export")
@login_required
def export():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sua chua"
    ws.append([
        "Mã phiếu", "Ngày nhận",
        "Khách hàng", "SĐT", "Tên máy",
        "Model", "Serial", "Cấu hình",
        "Lỗi", "Kỹ thuật viên", "Trạng thái",
        "Dự kiến", "Đặt cọc", "Thành tiền"
    ])
    for j in query(
        "SELECT * FROM jobs WHERE deleted=0 ORDER BY id"
    ):
        ws.append([
            code(j), j["created"], j["customer"],
            j["phone"], j["device"], j["model"],
            j["serial"], j["config"],
            ", ".join(x for x in (j["faults"], j["issue"]) if x),
            j["technician"], j["status"],
            j["estimate"], j["deposit"], j["total"]
        ])

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for col in ws.columns:
        ws.column_dimensions[
            col[0].column_letter
        ].width = 22

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(
        out, as_attachment=True,
        download_name="Danh_sach_sua_chua.xlsx"
    )

@app.route('/backup')
@login_required
def backup():
    import zipfile
    out = io.BytesIO()
    conn = db()
    try:
        if conn.is_mysql:
            conn.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
        data = {t: [dict(r) for r in conn.execute('SELECT * FROM ' + t).fetchall()] for t in TABLES}
    finally:
        conn.close()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('database.json', json.dumps(data, ensure_ascii=False, default=str))
        for f in UPLOAD.iterdir():
            if f.is_file():
                z.write(f, 'uploads/' + f.name)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name='hts-backup.zip')


TABLES = ['settings', 'staff', 'jobs', 'photos', 'accounts', 'products', 'stock_moves', 'sales', 'sale_items', 'serials']

def init_erp():
    init()
    c = db()
    try:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS accounts(id BIGINT PRIMARY KEY AUTO_INCREMENT,username VARCHAR(100) UNIQUE NOT NULL,password TEXT NOT NULL,active TINYINT DEFAULT 1);
        CREATE TABLE IF NOT EXISTS products(id BIGINT PRIMARY KEY AUTO_INCREMENT,sku VARCHAR(100) UNIQUE NOT NULL,name VARCHAR(250) NOT NULL,category VARCHAR(100),price BIGINT NOT NULL,cost BIGINT NOT NULL DEFAULT 0,qty BIGINT NOT NULL DEFAULT 0,warranty INT DEFAULT 0,min_qty INT DEFAULT 0,serialized TINYINT DEFAULT 0,photo VARCHAR(255));
        CREATE TABLE IF NOT EXISTS stock_moves(id BIGINT PRIMARY KEY AUTO_INCREMENT,product_id BIGINT NOT NULL,qty BIGINT NOT NULL,cost BIGINT NOT NULL,kind VARCHAR(30),ref VARCHAR(100),actor VARCHAR(100),created VARCHAR(30));
        CREATE TABLE IF NOT EXISTS sales(id BIGINT PRIMARY KEY AUTO_INCREMENT,customer VARCHAR(250),phone VARCHAR(50),actor VARCHAR(100),created VARCHAR(30),discount BIGINT,total BIGINT,payment VARCHAR(30),voided TINYINT DEFAULT 0,job_id BIGINT NULL);
        CREATE TABLE IF NOT EXISTS sale_items(id BIGINT PRIMARY KEY AUTO_INCREMENT,sale_id BIGINT,product_id BIGINT,name VARCHAR(250),qty BIGINT,price BIGINT,cost BIGINT,warranty INT,serial VARCHAR(190),photo VARCHAR(255));
        CREATE TABLE IF NOT EXISTS serials(id BIGINT PRIMARY KEY AUTO_INCREMENT,product_id BIGINT,serial VARCHAR(190) UNIQUE NOT NULL,cost BIGINT,sale_id BIGINT NULL);
        ''')
        c.commit()
    finally:
        c.close()

def now():
    return datetime.now(timezone(timedelta(hours=7))).strftime('%Y-%m-%d %H:%M:%S')

def number(key, minimum=0):
    try:
        n = int(request.form.get(key, ''))
        assert minimum <= n <= 10**12
        return n
    except (ValueError, AssertionError):
        abort(400)

def token_field():
    return '<input type="hidden" name="csrf" value="{{csrf()}}">'

@app.route('/dashboard')
@login_required
def dashboard():
    sales = query('SELECT COUNT(*) n,COALESCE(SUM(total),0) total FROM sales WHERE voided=0 AND created LIKE ?', (now()[:10] + '%',))[0]
    jobs = query('SELECT COUNT(*) n FROM jobs WHERE deleted=0 AND status NOT IN (?,?)', ('Đã bàn giao', 'Không sửa được'))[0]['n']
    low = query('SELECT COUNT(*) n FROM products WHERE qty<=min_qty')[0]['n']
    return page('''<div class="card"><h2>HÀNH TÍNH SỐ ERP V4.0</h2><div class="grid"><div>Doanh thu bán hàng hôm nay <h2>{{money(s.total)}}</h2>{{s.n}} phiếu</div><div>Máy chưa bàn giao<h2>{{jobs}}</h2></div><div>Hàng sắp hết<h2>{{low}}</h2></div></div><div class="actions"><a class="btn" href="/sales">Bán hàng</a><a class="btn" href="/inventory">Kho linh kiện</a><a class="btn" href="/new">Tiếp nhận máy</a></div></div>''', 'Tổng quan', s=sales, jobs=jobs, low=low)

@app.route('/accounts', methods=['GET', 'POST'])
@login_required
def accounts():
    if request.method == 'POST':
        u = request.form.get('username', '').strip()
        pw = request.form.get('password', '')
        if not re.fullmatch(r'[a-zA-Z0-9_.-]{3,60}', u) or u.lower() == 'admin':
            abort(400)
        if request.form.get('disable'):
            execute('UPDATE accounts SET active=0 WHERE username=?', (u,))
        else:
            if len(pw) < 12:
                abort(400)
            c = db()
            try:
                if c.is_mysql:
                    c.execute('INSERT INTO accounts(username,password,active) VALUES(?,?,1) ON DUPLICATE KEY UPDATE password=VALUES(password),active=1', (u, generate_password_hash(pw)))
                else:
                    c.execute('INSERT INTO accounts(username,password,active) VALUES(?,?,1) ON CONFLICT(username) DO UPDATE SET password=excluded.password,active=1', (u, generate_password_hash(pw)))
                c.commit()
            finally:
                c.close()
        return redirect('/accounts')
    return page('''<div class="card"><h2>Tài khoản nhân viên</h2><form method="post">''' + token_field() + '''<label>Tài khoản</label><input name="username" required><label>Mật khẩu mới (ít nhất 12 ký tự)</label><input type="password" name="password"><button>Lưu / kích hoạt</button><button name="disable" value="1">Vô hiệu hóa</button></form>{% for a in rows %}<p>{{a.username}} — {{'Hoạt động' if a.active else 'Đã khóa'}}</p>{% endfor %}</div>''', 'Tài khoản', rows=query('SELECT username,active FROM accounts'))

@app.route('/inventory')
@login_required
def inventory():
    q = request.args.get('q', '')
    rows = query('SELECT * FROM products WHERE name LIKE ? OR sku LIKE ? OR category LIKE ? ORDER BY name', tuple(['%' + q + '%'] * 3))
    return page('''<div class="card"><h2>Kho linh kiện</h2><form><input name="q" value="{{q}}" placeholder="Tên, mã, nhóm hàng"><button>Tìm</button></form>{% if session.admin %}<div class="actions"><a class="btn" href="/inventory/new">+ Tạo hàng</a><a class="btn" href="/inventory/receive">+ Nhập kho</a><a class="btn" href="/inventory/moves">Lịch sử kho</a></div>{% endif %}<div style="overflow:auto"><table><tr><th>Ảnh</th><th>Mã / Tên hàng</th><th>Nhóm</th><th>Tồn</th><th>Giá bán</th>{% if session.admin %}<th>Giá vốn</th>{% endif %}<th>BH tháng</th></tr>{% for p in rows %}<tr><td>{% if p.photo %}<a href="/image/{{p.photo}}"><img width="48" src="/image/{{p.photo}}"></a>{% endif %}</td><td>{{p.sku}}<br>{{p.name}}</td><td>{{p.category}}</td><td style="color:{{'red' if p.qty<=p.min_qty else 'inherit'}}">{{p.qty}}</td><td>{{money(p.price)}}</td>{% if session.admin %}<td>{{money(p.cost)}}<br><a href="/inventory/edit/{{p.id}}">Sửa</a></td>{% endif %}<td>{{p.warranty}}</td></tr>{% endfor %}</table></div></div>''', 'Kho', rows=rows, q=q)

@app.route('/inventory/new', methods=['GET', 'POST'])
@login_required
def new_product():
    if request.method == 'POST':
        sku = request.form.get('sku', '').strip()
        name = request.form.get('name', '').strip()
        if not sku or not name:
            abort(400)
        price = number('price')
        warranty = number('warranty')
        minimum = number('min_qty')
        photo = save_image(request.files.get('photo'))
        try:
            execute('INSERT INTO products(sku,name,category,price,warranty,min_qty,serialized,photo) VALUES(?,?,?,?,?,?,?,?)', (sku, name, request.form.get('category', ''), price, warranty, minimum, int(bool(request.form.get('serialized'))), photo or ''))
        except DB_ERRORS:
            flash('Mã hàng đã tồn tại')
            return redirect(request.path)
        return redirect('/inventory')
    return page('''<div class="card"><h2>Tạo mã hàng</h2><form method="post" enctype="multipart/form-data">''' + token_field() + '''<div class="grid"><div><label>Mã hàng / barcode</label><input name="sku" required></div><div><label>Tên hàng</label><input name="name" required></div><div><label>Nhóm hàng</label><input name="category" list="groups"><datalist id="groups">{% for g in ['CPU','RAM','SSD','HDD','VGA','Mainboard','Laptop','Màn hình','Nguồn','Phụ kiện'] %}<option>{{g}}</option>{% endfor %}</datalist></div>{% for k,l in [('price','Giá bán'),('warranty','Bảo hành (tháng)'),('min_qty','Tồn tối thiểu')] %}<div><label>{{l}}</label><input type="number" min="0" name="{{k}}" value="0" required></div>{% endfor %}<div><label>Ảnh hàng</label><input type="file" name="photo" accept="image/*"></div></div><label><input type="checkbox" name="serialized"> Quản lý Serial từng chiếc</label><button>Lưu mã hàng</button></form></div>''', 'Tạo hàng')

@app.route('/inventory/receive', methods=['GET', 'POST'])
@login_required
def receive_stock():
    if request.method == 'POST':
        pid = number('product', 1)
        qty = number('qty', 1)
        cost = number('cost')
        serials = [x.strip() for x in request.form.get('serials', '').splitlines() if x.strip()]
        c = db()
        try:
            p = c.execute('SELECT * FROM products WHERE id=? FOR UPDATE', (pid,)).fetchone()
            if not p or (p['serialized'] and (len(serials) != qty or len(set(serials)) != qty)) or (not p['serialized'] and serials):
                raise ValueError('Serial không khớp số lượng')
            for sn in serials:
                c.execute('INSERT INTO serials(product_id,serial,cost) VALUES(?,?,?)', (pid, sn, cost))
            avg = (p['cost'] * p['qty'] + cost * qty) // (p['qty'] + qty)
            c.execute('UPDATE products SET qty=qty+?,cost=? WHERE id=?', (qty, avg, pid))
            c.execute('INSERT INTO stock_moves(product_id,qty,cost,kind,ref,actor,created) VALUES(?,?,?,?,?,?,?)', (pid, qty, cost, 'NHẬP', request.form.get('supplier', ''), session['user'], now()))
            c.commit()
        except (ValueError, *DB_ERRORS):
            c.rollback()
            flash('Không nhập được: kiểm tra mã hàng và Serial trùng.')
            return redirect(request.path)
        finally:
            c.close()
        return redirect('/inventory')
    return page('''<div class="card"><h2>Nhập hàng</h2><form method="post">''' + token_field() + '''<label>Hàng hóa</label><select name="product">{% for p in rows %}<option value="{{p.id}}">{{p.sku}} — {{p.name}} {{'(Serial)' if p.serialized else ''}}</option>{% endfor %}</select><label>Số lượng</label><input type="number" name="qty" min="1" required><label>Giá nhập mỗi chiếc</label><input type="number" name="cost" min="0" required><label>Nhà cung cấp / chứng từ</label><input name="supplier"><label>Serial (mỗi dòng một số, nếu quản lý Serial)</label><textarea name="serials"></textarea><button>Lưu nhập kho</button></form></div>''', 'Nhập kho', rows=query('SELECT id,sku,name,serialized FROM products ORDER BY name'))

@app.route('/inventory/moves')
@login_required
def moves():
    if not session.get('admin'):
        abort(403)
    return page('''<div class="card"><h2>Lịch sử nhập xuất</h2><table><tr><th>Ngày</th><th>Hàng</th><th>SL</th><th>Giá vốn</th><th>Loại</th><th>Tham chiếu</th><th>NV</th></tr>{% for r in rows %}<tr><td>{{r.created}}</td><td>{{r.name}}</td><td>{{r.qty}}</td><td>{{money(r.cost)}}</td><td>{{r.kind}}</td><td>{{r.ref}}</td><td>{{r.actor}}</td></tr>{% endfor %}</table></div>''', 'Nhập xuất', rows=query('SELECT m.*,p.name FROM stock_moves m JOIN products p ON p.id=m.product_id ORDER BY m.id DESC LIMIT 500'))

@app.route('/sales', methods=['GET', 'POST'])
@login_required
def sales():
    if request.method == 'POST':
        try:
            lines = json.loads(request.form.get('cart', '[]'))
            assert isinstance(lines, list) and 0 < len(lines) <= 100
            discount = number('discount')
            payment = request.form.get('payment')
            assert payment in ('Tiền mặt', 'Chuyển khoản', 'Khác')
            job_id = int(request.form.get('job_id') or 0) or None
        except (ValueError, AssertionError):
            abort(400)
        c = db()
        try:
            if job_id and not c.execute('SELECT id FROM jobs WHERE id=? AND deleted=0 FOR UPDATE', (job_id,)).fetchone():
                raise ValueError('Phiếu sửa chữa không tồn tại')
            sid = c.execute('INSERT INTO sales(customer,phone,actor,created,discount,total,payment,job_id) VALUES(?,?,?,?,?,0,?,?)', (request.form.get('customer') or 'Khách lẻ', request.form.get('phone', ''), session['user'], now(), discount, payment, job_id)).lastrowid
            total = 0
            for line in sorted(lines, key=lambda x: int(x['id'])):
                pid = int(line['id'])
                qty = int(line['qty'])
                sn = str(line.get('serial', '')).strip()
                p = c.execute('SELECT * FROM products WHERE id=? FOR UPDATE', (pid,)).fetchone()
                if not p or qty <= 0 or qty > p['qty']:
                    raise ValueError('Không đủ tồn kho')
                cost = p['cost']
                if p['serialized']:
                    serial = c.execute('SELECT * FROM serials WHERE product_id=? AND serial=? AND sale_id IS NULL FOR UPDATE', (pid, sn)).fetchone()
                    if qty != 1 or not serial:
                        raise ValueError('Serial không hợp lệ hoặc đã bán')
                    cost = serial['cost']
                    c.execute('UPDATE serials SET sale_id=? WHERE id=?', (sid, serial['id']))
                elif sn:
                    raise ValueError('Hàng không quản lý Serial')
                c.execute('UPDATE products SET qty=qty-? WHERE id=?', (qty, pid))
                c.execute('INSERT INTO sale_items(sale_id,product_id,name,qty,price,cost,warranty,serial,photo) VALUES(?,?,?,?,?,?,?,?,?)', (sid, pid, p['name'], qty, p['price'], cost, p['warranty'], sn, p['photo']))
                c.execute('INSERT INTO stock_moves(product_id,qty,cost,kind,ref,actor,created) VALUES(?,?,?,?,?,?,?)', (pid, -qty, cost, 'BÁN', str(sid), session['user'], now()))
                total += qty * p['price']
            if discount > total:
                raise ValueError('Giảm giá vượt tổng tiền')
            c.execute('UPDATE sales SET total=? WHERE id=?', (total - discount, sid))
            c.commit()
        except (ValueError, KeyError, TypeError, pymysql.MySQLError, sqlite3.Error) as e:
            c.rollback()
            flash(str(e) if isinstance(e, ValueError) else 'Không lưu được phiếu. Kiểm tra giỏ hàng và thử lại.')
            return redirect('/sales')
        finally:
            c.close()
        return redirect('/sales/receipt/' + str(sid))
    return page('''<div class="card"><h2>Bán hàng</h2><input id="search" placeholder="Tìm tên hàng / SKU / Serial"><div id="results" style="max-height:260px;overflow:auto"></div><form method="post" id="saleform">''' + token_field() + '''<h3>Giỏ hàng</h3><div id="cart"></div><input type="hidden" name="cart" id="cartdata"><div class="grid"><div><label>Khách hàng</label><input name="customer" value="Khách lẻ"></div><div><label>Số điện thoại</label><input name="phone"></div><div><label>Giảm giá</label><input type="number" name="discount" id="discount" value="0" min="0"></div><div><label>Thanh toán</label><select name="payment"><option>Tiền mặt</option><option>Chuyển khoản</option><option>Khác</option></select></div><div><label>Mã số phiếu sửa chữa (nếu dùng linh kiện)</label><input type="number" name="job_id" min="1" placeholder="VD: 10 cho SC000010"></div></div><h2 id="total"></h2><button>Lưu bán hàng / In phiếu</button></form></div><script>
const products={{products|tojson}}, serials={{serials|tojson}}, cart=[]; const $=id=>document.getElementById(id); const fmt=n=>n.toLocaleString('vi-VN')+' đ';
function renderResults(){let q=$('search').value.toLowerCase(); $('results').replaceChildren(); products.filter(p=>(p.name+' '+p.sku).toLowerCase().includes(q)||serials.some(s=>s.product_id===p.id&&s.serial.toLowerCase().includes(q))).slice(0,60).forEach(p=>{let b=document.createElement('button');b.type='button';b.style.margin='4px';b.textContent=p.name+' | '+fmt(p.price)+' | Tồn '+p.qty;b.onclick=()=>{if(p.serialized){let sn=prompt('Nhập Serial còn trong kho');if(!sn)return;cart.push({id:p.id,qty:1,serial:sn});}else{let x=cart.find(x=>x.id===p.id);if(x)x.qty++;else cart.push({id:p.id,qty:1,serial:''});}renderCart();};$('results').append(b);});}
function renderCart(){$('cart').replaceChildren();let total=0;cart.forEach((x,i)=>{let p=products.find(p=>p.id===x.id);total+=p.price*x.qty;let row=document.createElement('div');row.style.padding='8px';let label=document.createElement('span');label.textContent=p.name+' '+x.serial+' | '+fmt(p.price)+' × ';let n=document.createElement('input');n.type='number';n.min=1;n.max=p.qty;n.value=x.qty;n.style.width='80px';n.disabled=!!p.serialized;n.onchange=()=>{x.qty=Number(n.value);renderCart();};let del=document.createElement('button');del.type='button';del.textContent='Xóa';del.onclick=()=>{cart.splice(i,1);renderCart();};row.append(label,n,del);$('cart').append(row);});$('cartdata').value=JSON.stringify(cart);$('total').textContent='Thanh toán: '+fmt(Math.max(0,total-Number($('discount').value)));} $('search').oninput=renderResults;$('discount').oninput=renderCart; $('saleform').onsubmit=e=>{if(!cart.length){e.preventDefault();alert('Chưa chọn hàng');}else if(!confirm('Xác nhận lưu phiếu bán?'))e.preventDefault();};renderResults();renderCart();</script>''', 'Bán hàng', products=query('SELECT id,sku,name,price,qty,serialized FROM products WHERE qty>0 ORDER BY name'), serials=query('SELECT product_id,serial FROM serials WHERE sale_id IS NULL'))

@app.route('/sales/history')
@login_required
def sale_history():
    q = request.args.get('q', '')
    rows = query('SELECT * FROM sales WHERE customer LIKE ? OR phone LIKE ? ORDER BY id DESC LIMIT 200', ('%' + q + '%', '%' + q + '%'))
    return page('''<div class="card"><h2>Danh sách bán hàng</h2><form><input name="q" value="{{q}}" placeholder="Khách hàng / SĐT"><button>Tìm</button></form><table><tr><th>Mã</th><th>Ngày</th><th>Khách</th><th>Tổng</th><th>NV</th><th>Thao tác</th></tr>{% for s in rows %}<tr><td>BH{{s.id}}</td><td>{{s.created}}</td><td>{{s.customer}}<br>{{format_phone(s.phone)}}</td><td>{{money(s.total)}} {{'Đã hủy' if s.voided else ''}}</td><td>{{s.actor}}</td><td><a class="btn" href="/sales/receipt/{{s.id}}">Xem / In</a></td></tr>{% endfor %}</table></div>''', 'Phiếu bán', rows=rows, q=q)

@app.route('/sales/receipt/<int:sid>')
@login_required
def receipt(sid):
    rows = query('SELECT * FROM sales WHERE id=?', (sid,))
    if not rows:
        abort(404)
    return page('''<style>@media print{header,.no-print{display:none!important}main{padding:0!important}.card{border:0!important}} </style><div class="card" style="max-width:76mm;margin:auto;font-size:12px"><div style="text-align:center">{% if shop.logo %}<img width="45" src="/image/{{shop.logo}}">{% endif %}<b style="display:block">{{shop.shop}}</b>{{shop.address}}<br>MST: {{shop.tax}}<br>SĐT: {{shop.phone}} Hotline: {{shop.hotline}}<h3>PHIẾU BÁN HÀNG BH{{s.id}}</h3></div>{{s.created}}<br>{{s.customer}} — {{format_phone(s.phone)}}{% if s.voided %}<h3>ĐÃ HỦY</h3>{% endif %}{% for i in items %}<hr>{{i.name}}<br>{{i.qty}} × {{money(i.price)}} = {{money(i.qty*i.price)}}<br>BH: {{i.warranty}} tháng {% if i.serial %} | SN: {{i.serial}}{% endif %}{% if i.photo %}<img class="no-print" width="40" src="/image/{{i.photo}}">{% endif %}{% endfor %}<hr>Giảm giá: {{money(s.discount)}}<h3>Tổng: {{money(s.total)}}</h3>{{s.payment}}<div class="no-print"><button onclick="print()">In phiếu</button> <a href="/sales/history">Danh sách</a>{% if session.admin and not s.voided %}<form method="post" action="/sales/void/{{s.id}}" onsubmit="return confirm('Hủy phiếu và hoàn kho?')">''' + token_field() + '''<button class="red">Hủy phiếu</button></form>{% endif %}</div></div>''', 'Phiếu bán', s=rows[0], items=query('SELECT * FROM sale_items WHERE sale_id=?', (sid,)))

@app.post('/sales/void/<int:sid>')
@login_required
def void_sale(sid):
    c = db()
    try:
        s = c.execute('SELECT * FROM sales WHERE id=? FOR UPDATE', (sid,)).fetchone()
        if not s or s['voided']:
            abort(400)
        for i in c.execute('SELECT * FROM sale_items WHERE sale_id=? ORDER BY product_id', (sid,)).fetchall():
            p = c.execute('SELECT * FROM products WHERE id=? FOR UPDATE', (i['product_id'],)).fetchone()
            avg = (p['cost'] * p['qty'] + i['cost'] * i['qty']) // (p['qty'] + i['qty'])
            c.execute('UPDATE products SET qty=qty+?,cost=? WHERE id=?', (i['qty'], avg, p['id']))
            c.execute('INSERT INTO stock_moves(product_id,qty,cost,kind,ref,actor,created) VALUES(?,?,?,?,?,?,?)', (p['id'], i['qty'], i['cost'], 'HỦY BÁN', str(sid), session['user'], now()))
        c.execute('UPDATE serials SET sale_id=NULL WHERE sale_id=?', (sid,))
        c.execute('UPDATE sales SET voided=1 WHERE id=?', (sid,))
        c.commit()
    finally:
        c.close()
    return redirect('/sales/history')

@app.route('/inventory/edit/<int:pid>', methods=['GET', 'POST'])
@login_required
def edit_product(pid):
    rows = query('SELECT * FROM products WHERE id=?', (pid,))
    if not rows:
        abort(404)
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            abort(400)
        execute('UPDATE products SET name=?,category=?,price=?,warranty=?,min_qty=? WHERE id=?', (name, request.form.get('category', ''), number('price'), number('warranty'), number('min_qty'), pid))
        return redirect('/inventory')
    return page('''<div class="card"><h2>Sửa hàng hóa {{p.sku}}</h2><form method="post">''' + token_field() + '''{% for k,l in [('name','Tên'),('category','Nhóm'),('price','Giá bán'),('warranty','BH tháng'),('min_qty','Tồn tối thiểu')] %}<label>{{l}}</label><input name="{{k}}" value="{{p[k]}}" required>{% endfor %}<button>Lưu</button></form></div>''', 'Sửa hàng', p=rows[0])

@app.route('/report')
@login_required
def report():
    start = request.args.get('start', now()[:7] + '-01')
    end = request.args.get('end', now()[:10])
    try:
        datetime.strptime(start, '%Y-%m-%d')
        datetime.strptime(end, '%Y-%m-%d')
    except ValueError:
        abort(400)
    r = query('SELECT COALESCE(SUM(total),0) revenue,COUNT(*) n FROM sales WHERE voided=0 AND created>=? AND created<=?', (start, end + ' 23:59:59'))[0]
    cost = query('SELECT COALESCE(SUM(i.qty*i.cost),0) cost FROM sale_items i JOIN sales s ON s.id=i.sale_id WHERE s.voided=0 AND s.created>=? AND s.created<=?', (start, end + ' 23:59:59'))[0]['cost']
    stock = query('SELECT COALESCE(SUM(qty*cost),0) v FROM products')[0]['v']
    return page('''<div class="card"><h2>Báo cáo bán hàng</h2><form><input type="date" name="start" value="{{start}}"><input type="date" name="end" value="{{end}}"><button>Xem</button></form><p>Số phiếu: {{r.n}}</p><p>Doanh thu: {{money(r.revenue)}}</p><p>Giá vốn: {{money(cost)}}</p><p>Lãi gộp: {{money(r.revenue-cost)}}</p><p>Giá trị tồn ước tính: {{money(stock)}}</p><small>Chưa gồm chi phí vận hành và thuế.</small></div>''', 'Báo cáo', r=r, cost=cost, stock=stock, start=start, end=end)

@app.after_request
def secure_headers(response):
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Cache-Control'] = 'no-store'
    return response

try:
    init_erp()
except Exception:
    pass

if __name__ == '__main__':
    init_erp()
    serve(app, host='0.0.0.0', port=int(os.environ.get('PORT', '8080')))
