"""Jain University Tuck Shop — Remote PDF Printing Portal (Flask + SQLite)."""

from __future__ import annotations

import io
import os
import random
import re
import shutil
import sqlite3
import tempfile
import uuid
from datetime import timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import quote

from flask import (
    Flask,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

from qr_gen import generate_qr_svg

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "tuckshop.db"
UPLOAD_FOLDER = BASE_DIR / "uploads"

# Valid Jain University USN / Register No. pattern: 2*BTR***** (e.g., 26BTRCF015)
USN_PATTERN = re.compile(r"^2[0-9]BTR[A-Z0-9]{5}$")
EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

BW_SINGLE_RATE = 2
BW_DOUBLE_RATE = 1.5
COLOR_SINGLE_RATE = 5
COLOR_DOUBLE_RATE = 4
SPIRAL_BINDING_FEE = 20

VALID_STATUSES = ("Queued", "Preparing", "Ready", "Collected", "No-Show")


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_test_{uuid.uuid4().hex[:8]}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _resolve_storage_paths() -> tuple[Path, Path]:
    """Use project directory locally, and /tmp when running on read-only serverless (e.g. Vercel)."""
    if not os.environ.get("VERCEL") and _is_dir_writable(BASE_DIR):
        return BASE_DIR / "tuckshop.db", BASE_DIR / "uploads"

    runtime_dir = Path(tempfile.gettempdir()) / "jain_tuckshop"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = runtime_dir / "tuckshop.db"
    upload_dir = runtime_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    # Seed writable /tmp storage from bundled DB/uploads on cold start if present
    bundled_db = BASE_DIR / "tuckshop.db"
    bundled_uploads = BASE_DIR / "uploads"
    if not db_path.exists() and bundled_db.exists():
        shutil.copy2(bundled_db, db_path)
    if bundled_uploads.exists():
        for src in bundled_uploads.iterdir():
            if src.is_file():
                dst = upload_dir / src.name
                if not dst.exists():
                    shutil.copy2(src, dst)
    return db_path, upload_dir


def create_app() -> Flask:
    db_path, upload_dir = _resolve_storage_paths()
    app = Flask(__name__)
    app.permanent_session_lifetime = timedelta(days=30)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "jain-tuckshop-dev-secret-key"),
        STAFF_PIN=os.environ.get("STAFF_PIN", "admin123"),
        ALLOWED_EMAIL_DOMAIN=os.environ.get("ALLOWED_EMAIL_DOMAIN", "jainuniversity.ac.in"),
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,  # 20 MB upload cap
        UPLOAD_FOLDER=str(upload_dir),
        DATABASE_PATH=str(db_path),
    )

    upload_dir.mkdir(parents=True, exist_ok=True)

    @app.teardown_appcontext
    def close_db(exception: BaseException | None = None) -> None:
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.errorhandler(RequestEntityTooLarge)
    def handle_file_too_large(error: RequestEntityTooLarge):
        if request.path.startswith("/api/"):
            return jsonify({"error": "PDF file exceeds the 20 MB size limit."}), 413
        flash("Upload rejected: PDF file exceeds the 20 MB limit.", "error")
        return redirect(url_for("index"))

    with app.app_context():
        init_db(app)

    register_routes(app)
    return app


def get_db(app: Flask | None = None) -> sqlite3.Connection:
    if "db" not in g:
        target_app = app or current_app
        db_path = target_app.config["DATABASE_PATH"]
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def _build_minimal_pdf(title: str, lines: list[str], page_count: int = 1) -> bytes:
    """Create a valid multi-page minimal PDF for seeded sample orders."""
    objects: list[bytes] = []
    # Object 1: Catalog, Object 2: Pages, Object 3: Font
    kids_refs = []
    page_objects: list[bytes] = []
    next_id = 4

    for page_idx in range(1, page_count + 1):
        page_obj_id = next_id
        content_obj_id = next_id + 1
        next_id += 2
        kids_refs.append(f"{page_obj_id} 0 R")

        text_ops = ["BT", "/F1 14 Tf", "50 750 Td", f"({title} - Page {page_idx}/{page_count}) Tj"]
        for line_num, line in enumerate(lines, start=1):
            safe_line = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            text_ops.append("0 -22 Td")
            text_ops.append("/F1 11 Tf")
            text_ops.append(f"({safe_line}) Tj")
        text_ops.append("ET")
        stream_data = "\n".join(text_ops).encode("latin-1", errors="replace")

        page_objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj_id} 0 R >>".encode("ascii")
        )
        page_objects.append(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{' '.join(kids_refs)}] /Count {page_count} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.extend(page_objects)

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("ascii"))
        buf.write(obj)
        buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buf.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return buf.getvalue()


def init_db(app: Flask) -> None:
    """Create database tables if needed and seed sample records on first run."""
    db = get_db(app)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS print_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pickup_code TEXT NOT NULL,
            usn TEXT NOT NULL,
            student_name TEXT NOT NULL,
            college_email TEXT NOT NULL,
            hostel_room TEXT NOT NULL DEFAULT '',
            original_filename TEXT NOT NULL,
            stored_filename TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL,
            page_count INTEGER NOT NULL,
            copies INTEGER NOT NULL,
            print_type TEXT NOT NULL CHECK (print_type IN ('bw', 'color')),
            sides TEXT NOT NULL CHECK (sides IN ('single', 'double')),
            finishing TEXT NOT NULL CHECK (finishing IN ('none', 'staple', 'spiral')),
            instructions TEXT NOT NULL DEFAULT '',
            total_amount REAL NOT NULL,
            payment_method TEXT NOT NULL CHECK (payment_method IN ('online_upi', 'pay_at_counter')),
            payment_status TEXT NOT NULL CHECK (payment_status IN ('Paid', 'Unpaid')),
            upi_txn_ref TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Queued' CHECK (status IN ('Queued', 'Preparing', 'Ready', 'Collected', 'No-Show')),
            flag_cleared INTEGER NOT NULL DEFAULT 0,
            cleared_at TEXT DEFAULT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );

        CREATE INDEX IF NOT EXISTS idx_print_jobs_usn ON print_jobs(usn);
        CREATE INDEX IF NOT EXISTS idx_print_jobs_code ON print_jobs(pickup_code);
        CREATE INDEX IF NOT EXISTS idx_print_jobs_status ON print_jobs(status);

        CREATE TABLE IF NOT EXISTS students (
            usn TEXT PRIMARY KEY,
            student_name TEXT NOT NULL,
            college_email TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            last_login_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        );
        """
    )

    existing_count = db.execute("SELECT COUNT(*) FROM print_jobs").fetchone()[0]
    if existing_count == 0:
        seed_sample_jobs(db, Path(app.config["UPLOAD_FOLDER"]))

    # Ensure existing print_jobs students (including seeded ones) are registered in students table
    db.execute(
        """
        INSERT OR IGNORE INTO students (usn, student_name, college_email)
        SELECT usn, MAX(student_name), MAX(college_email)
        FROM print_jobs
        GROUP BY usn
        """
    )
    db.commit()


def seed_sample_jobs(db: sqlite3.Connection, upload_dir: Path) -> None:
    """Seed 3 realistic sample print jobs with valid sample PDFs."""
    samples = [
        {
            "pickup_code": "4829",
            "usn": "26BTRCF015",
            "student_name": "Aarav Sharma",
            "college_email": "aarav.26btrcf015@jainuniversity.ac.in",
            "hostel_room": "",
            "original_filename": "OS_Lab_Record_Unit3.pdf",
            "stored_filename": "seed_4829_os_lab.pdf",
            "page_count": 12,
            "copies": 1,
            "print_type": "bw",
            "sides": "double",
            "finishing": "staple",
            "instructions": "Corner staple top-left please.",
            "payment_method": "online_upi",
            "payment_status": "Paid",
            "upi_txn_ref": "UPI409812773",
            "status": "Queued",
            "flag_cleared": 0,
        },
        {
            "pickup_code": "7314",
            "usn": "25BTRCS088",
            "student_name": "Diya Nair",
            "college_email": "diya.25btrcs088@jainuniversity.ac.in",
            "hostel_room": "",
            "original_filename": "DBMS_Project_Report_Final.pdf",
            "stored_filename": "seed_7314_dbms_report.pdf",
            "page_count": 10,
            "copies": 2,
            "print_type": "color",
            "sides": "single",
            "finishing": "spiral",
            "instructions": "Spiral bind both copies separately.",
            "payment_method": "pay_at_counter",
            "payment_status": "Unpaid",
            "upi_txn_ref": "",
            "status": "Ready",
            "flag_cleared": 0,
        },
        {
            "pickup_code": "1952",
            "usn": "24BTRCE041",
            "student_name": "Rohan Verma",
            "college_email": "rohan.24btrce041@jainuniversity.ac.in",
            "hostel_room": "",
            "original_filename": "Engg_Math_Assignment4.pdf",
            "stored_filename": "seed_1952_math_assign.pdf",
            "page_count": 6,
            "copies": 2,
            "print_type": "bw",
            "sides": "single",
            "finishing": "none",
            "instructions": "",
            "payment_method": "pay_at_counter",
            "payment_status": "Unpaid",
            "upi_txn_ref": "",
            "status": "No-Show",
            "flag_cleared": 0,
        },
    ]

    for item in samples:
        pdf_bytes = _build_minimal_pdf(
            title=item["original_filename"],
            lines=[
                f"Student: {item['student_name']} ({item['usn']})",
                "Sample PDF generated for Jain University Tuck Shop demo queue.",
            ],
            page_count=item["page_count"],
        )
        pdf_path = upload_dir / item["stored_filename"]
        pdf_path.write_bytes(pdf_bytes)

        total_amount = calculate_print_total(
            page_count=item["page_count"],
            copies=item["copies"],
            print_type=item["print_type"],
            sides=item["sides"],
            finishing=item["finishing"],
        )

        db.execute(
            """
            INSERT INTO print_jobs (
                pickup_code, usn, student_name, college_email, hostel_room,
                original_filename, stored_filename, file_size_bytes,
                page_count, copies, print_type, sides, finishing, instructions,
                total_amount, payment_method, payment_status, upi_txn_ref,
                status, flag_cleared
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["pickup_code"],
                item["usn"],
                item["student_name"],
                item["college_email"],
                item["hostel_room"],
                item["original_filename"],
                item["stored_filename"],
                len(pdf_bytes),
                item["page_count"],
                item["copies"],
                item["print_type"],
                item["sides"],
                item["finishing"],
                item["instructions"],
                total_amount,
                item["payment_method"],
                item["payment_status"],
                item["upi_txn_ref"],
                item["status"],
                item["flag_cleared"],
            ),
        )


def get_page_rate(print_type: str, sides: str) -> float:
    if print_type == "color":
        return COLOR_DOUBLE_RATE if sides == "double" else COLOR_SINGLE_RATE
    return BW_DOUBLE_RATE if sides == "double" else BW_SINGLE_RATE


def calculate_print_total(
    page_count: int, copies: int, print_type: str, sides: str, finishing: str
) -> float:
    rate = get_page_rate(print_type, sides)
    binding_fee = SPIRAL_BINDING_FEE * copies if finishing == "spiral" else 0
    total = round((page_count * copies * rate) + binding_fee, 2)
    return int(total) if total == int(total) else total


def format_rupees(value: float | int) -> str:
    num = float(value)
    if num.is_integer():
        return str(int(num))
    return f"{num:.2f}"


def detect_pdf_page_count(pdf_bytes: bytes) -> int | None:
    """Detect page count using pypdf when installed, with a lightweight pure-Python fallback."""
    if PdfReader is not None:
        try:
            reader = PdfReader(io.BytesIO(pdf_bytes))
            count = len(reader.pages)
            if count > 0:
                return count
        except Exception:
            pass

    # Fallback: count /Type /Page dictionary markers (excluding /Type /Pages)
    try:
        matches = re.findall(rb"/Type\s*/Page\b(?!s)", pdf_bytes)
        if matches:
            return len(matches)
    except Exception:
        pass
    return None


def validate_pdf_upload(filename: str, header_bytes: bytes) -> str | None:
    """Return error message if file is not a valid .pdf, else None."""
    if not filename or not filename.lower().endswith(".pdf"):
        return "Only .pdf files are accepted."
    if not header_bytes.startswith(b"%PDF-"):
        return "Invalid file content: uploaded file is not a valid PDF document."
    return None


def generate_pickup_code(db: sqlite3.Connection) -> str:
    """Generate a unique 4-digit pickup code (1000-9999)."""
    active_codes = {
        row["pickup_code"]
        for row in db.execute(
            "SELECT pickup_code FROM print_jobs WHERE status != 'Collected'"
        ).fetchall()
    }
    all_codes = {
        row["pickup_code"]
        for row in db.execute("SELECT pickup_code FROM print_jobs").fetchall()
    }

    for _ in range(100):
        candidate = f"{random.randint(1000, 9999)}"
        if candidate not in all_codes:
            return candidate
    for _ in range(200):
        candidate = f"{random.randint(1000, 9999)}"
        if candidate not in active_codes:
            return candidate
    return f"{random.randint(1000, 9999)}"


def get_usn_flag_summary(db: sqlite3.Connection, usn: str) -> dict:
    """Return active No-Show flag details for a student USN."""
    rows = db.execute(
        """
        SELECT pickup_code, total_amount, created_at
        FROM print_jobs
        WHERE usn = ? AND status = 'No-Show' AND flag_cleared = 0
        ORDER BY id DESC
        """,
        (usn,),
    ).fetchall()
    active_count = len(rows)
    unpaid_dues = sum(r["total_amount"] for r in rows)
    codes = [r["pickup_code"] for r in rows]
    return {
        "usn": usn,
        "is_flagged": active_count > 0,
        "active_no_shows": active_count,
        "unpaid_dues": unpaid_dues,
        "no_show_codes": codes,
    }


def staff_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("staff_authenticated"):
            return redirect(url_for("staff_login"))
        return view_func(*args, **kwargs)

    return wrapped


def format_file_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def upsert_student(db: sqlite3.Connection, usn: str, student_name: str, college_email: str) -> None:
    db.execute(
        """
        INSERT INTO students (usn, student_name, college_email, last_login_at)
        VALUES (?, ?, ?, datetime('now', 'localtime'))
        ON CONFLICT(usn) DO UPDATE SET
            student_name = excluded.student_name,
            college_email = excluded.college_email,
            last_login_at = datetime('now', 'localtime')
        """,
        (usn, student_name, college_email),
    )


def register_routes(app: Flask) -> None:
    app.jinja_env.filters["filesize"] = format_file_size
    app.jinja_env.filters["rupees"] = format_rupees

    @app.route("/", methods=["GET"])
    def index():
        db = get_db()
        track_query = request.args.get("track", "").strip().upper()
        tracked_jobs = []
        if track_query:
            tracked_jobs = db.execute(
                """
                SELECT * FROM print_jobs
                WHERE pickup_code = ? OR usn = ?
                ORDER BY id DESC
                """,
                (track_query, track_query),
            ).fetchall()

        logged_in_student = session.get("student")
        student_flag = None
        my_recent_jobs = []
        if logged_in_student and logged_in_student.get("usn"):
            student_flag = get_usn_flag_summary(db, logged_in_student["usn"])
            my_recent_jobs = db.execute(
                "SELECT * FROM print_jobs WHERE usn = ? ORDER BY id DESC LIMIT 4",
                (logged_in_student["usn"],),
            ).fetchall()

        return render_template(
            "index.html",
            allowed_domain=app.config["ALLOWED_EMAIL_DOMAIN"],
            track_query=track_query,
            tracked_jobs=tracked_jobs,
            logged_in_student=logged_in_student,
            student_flag=student_flag,
            my_recent_jobs=my_recent_jobs,
            bw_single_rate=BW_SINGLE_RATE,
            bw_double_rate=BW_DOUBLE_RATE,
            color_single_rate=COLOR_SINGLE_RATE,
            color_double_rate=COLOR_DOUBLE_RATE,
            spiral_fee=SPIRAL_BINDING_FEE,
        )

    @app.route("/student/login", methods=["POST"])
    def student_login():
        db = get_db()
        login_mode = request.form.get("login_mode", "register").strip()
        usn = request.form.get("usn", "").strip().upper()

        if not USN_PATTERN.match(usn):
            flash("Invalid USN format. Must match 2*BTR***** (e.g. 26BTRCF015).", "error")
            return redirect(url_for("index"))

        if login_mode == "quick":
            row = db.execute("SELECT * FROM students WHERE usn = ?", (usn,)).fetchone()
            if row is None:
                flash(
                    f"USN {usn} is not saved yet. Please sign in once using First-Time Student Sign In.",
                    "warning",
                )
                return redirect(url_for("index"))
            db.execute(
                "UPDATE students SET last_login_at = datetime('now', 'localtime') WHERE usn = ?",
                (usn,),
            )
            db.commit()
            session.permanent = True
            session["student"] = {
                "usn": row["usn"],
                "student_name": row["student_name"],
                "college_email": row["college_email"],
            }
            flash(f"Signed in as {row['student_name']} ({row['usn']}).", "info")
            return redirect(url_for("index"))

        student_name = request.form.get("student_name", "").strip()
        college_email = request.form.get("college_email", "").strip().lower()
        allowed_domain = app.config["ALLOWED_EMAIL_DOMAIN"].lower()

        errors: list[str] = []
        if len(student_name) < 2 or len(student_name) > 80:
            errors.append("Please enter your full name (2–80 characters).")
        if not EMAIL_PATTERN.match(college_email) or not college_email.endswith(f"@{allowed_domain}"):
            errors.append(f"Official college email must end with @{allowed_domain}.")

        if errors:
            for msg in errors:
                flash(msg, "error")
            return redirect(url_for("index"))

        upsert_student(db, usn, student_name, college_email)
        db.commit()

        session.permanent = True
        session["student"] = {
            "usn": usn,
            "student_name": student_name,
            "college_email": college_email,
        }
        flash(f"Student account verified & saved for {student_name} ({usn}).", "info")
        return redirect(url_for("index"))

    @app.route("/student/logout", methods=["POST"])
    def student_logout():
        session.pop("student", None)
        flash("Signed out of student account.", "info")
        return redirect(url_for("index"))

    @app.route("/api/upi-qr.svg", methods=["GET"])
    def api_upi_qr():
        amount_raw = request.args.get("amount", "0").strip()
        usn = request.args.get("usn", "").strip().upper()
        try:
            amount_val = max(0.0, float(amount_raw))
        except ValueError:
            amount_val = 0.0
        amount_str = format_rupees(amount_val)
        note = f"Print {usn}" if usn else "Tuck Shop Print"
        upi_uri = (
            f"upi://pay?pa=tuckshop@jainuniversity"
            f"&pn={quote('Jain University Tuck Shop')}"
            f"&am={amount_str}&cu=INR&tn={quote(note)}"
        )
        svg = generate_qr_svg(upi_uri)
        return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})

    @app.route("/api/check-usn", methods=["GET"])
    def api_check_usn():
        usn = request.args.get("usn", "").strip().upper()
        if not usn:
            return jsonify({"valid": False, "is_flagged": False})
        if not USN_PATTERN.match(usn):
            return jsonify(
                {
                    "valid": False,
                    "is_flagged": False,
                    "message": "Invalid USN format. Use 2*BTR***** (e.g., 26BTRCF015)",
                }
            )
        db = get_db()
        summary = get_usn_flag_summary(db, usn)
        summary["valid"] = True
        return jsonify(summary)

    @app.route("/api/inspect-pdf", methods=["POST"])
    def api_inspect_pdf():
        uploaded = request.files.get("pdf_file")
        if not uploaded or not uploaded.filename:
            return jsonify({"error": "No PDF file selected."}), 400

        raw_bytes = uploaded.read()
        err = validate_pdf_upload(uploaded.filename, raw_bytes[:16])
        if err:
            return jsonify({"error": err}), 400

        pages = detect_pdf_page_count(raw_bytes)
        return jsonify(
            {
                "filename": secure_filename(uploaded.filename) or "document.pdf",
                "size_bytes": len(raw_bytes),
                "size_formatted": format_file_size(len(raw_bytes)),
                "pages": pages,
                "auto_detected": pages is not None,
            }
        )

    @app.route("/submit", methods=["POST"])
    def submit_print_job():
        db = get_db()

        logged_student = session.get("student") or {}
        usn = (request.form.get("usn") or logged_student.get("usn") or "").strip().upper()
        student_name = (request.form.get("student_name") or logged_student.get("student_name") or "").strip()
        college_email = (request.form.get("college_email") or logged_student.get("college_email") or "").strip().lower()
        hostel_room = request.form.get("hostel_room", "").strip()

        allowed_domain = app.config["ALLOWED_EMAIL_DOMAIN"].lower()

        # 1. Validate student identity fields
        errors: list[str] = []
        if not USN_PATTERN.match(usn):
            errors.append("Invalid College ID / USN format. Use 2*BTR***** (e.g. 26BTRCF015).")
        if len(student_name) < 2 or len(student_name) > 80:
            errors.append("Please sign in with your full name (2–80 characters).")
        if not EMAIL_PATTERN.match(college_email) or not college_email.endswith(f"@{allowed_domain}"):
            errors.append(f"Official college email must end with @{allowed_domain}.")

        # 2. Validate print options
        try:
            copies = int(request.form.get("copies", "1"))
        except ValueError:
            copies = 0
        if not (1 <= copies <= 50):
            errors.append("Copies must be between 1 and 50.")

        print_type = request.form.get("print_type", "bw")
        if print_type not in ("bw", "color"):
            errors.append("Invalid print type selected.")

        sides = request.form.get("sides", "single")
        if sides not in ("single", "double"):
            errors.append("Invalid sides option selected.")

        finishing = request.form.get("finishing", "none")
        if finishing not in ("none", "staple", "spiral"):
            errors.append("Invalid finishing option selected.")

        instructions = request.form.get("instructions", "").strip()[:250]

        payment_method = request.form.get("payment_method", "pay_at_counter")
        if payment_method not in ("online_upi", "pay_at_counter"):
            errors.append("Invalid payment method selected.")

        # Enforce anti-prank USN restriction on Pay at Counter
        flag_info = get_usn_flag_summary(db, usn) if USN_PATTERN.match(usn) else {"is_flagged": False}
        if flag_info.get("is_flagged") and payment_method == "pay_at_counter":
            errors.append(
                f"USN {usn} is flagged for an uncollected No-Show order (₹{flag_info['unpaid_dues']} dues). "
                "Pay at Counter is blocked until cleared by staff. Please choose Pay Now (Online UPI)."
            )

        # 3. Validate PDF upload
        uploaded = request.files.get("pdf_file")
        pdf_bytes = b""
        safe_original_name = ""
        if not uploaded or not uploaded.filename:
            errors.append("Please attach a .pdf file to print.")
        else:
            pdf_bytes = uploaded.read()
            pdf_err = validate_pdf_upload(uploaded.filename, pdf_bytes[:16])
            if pdf_err:
                errors.append(pdf_err)
            elif len(pdf_bytes) == 0:
                errors.append("Uploaded PDF file is empty.")
            safe_original_name = secure_filename(uploaded.filename) or "document.pdf"

        # Determine page count (backend pypdf/scanner with manual fallback)
        manual_pages_raw = request.form.get("page_count", "").strip()
        manual_pages = None
        if manual_pages_raw:
            try:
                manual_pages = int(manual_pages_raw)
            except ValueError:
                manual_pages = None

        detected_pages = detect_pdf_page_count(pdf_bytes) if pdf_bytes else None
        if manual_pages and 1 <= manual_pages <= 500:
            page_count = manual_pages
        elif detected_pages and 1 <= detected_pages <= 500:
            page_count = detected_pages
        else:
            page_count = 0
            errors.append("Could not determine PDF page count. Please enter the page count (1–500).")

        # Simulated UPI confirmation check
        upi_txn_ref = ""
        if payment_method == "online_upi":
            upi_confirmed = request.form.get("upi_confirmed", "")
            if upi_confirmed != "1":
                errors.append("Please complete the UPI payment confirmation step before submitting.")
            else:
                provided_ref = request.form.get("upi_txn_ref", "").strip().upper()
                upi_txn_ref = provided_ref if provided_ref else f"UPI{random.randint(10000000, 99999999)}"

        if errors:
            for msg in errors:
                flash(msg, "error")
            return redirect(url_for("index"))

        # 4. Save PDF securely with unique filename and insert DB record
        pickup_code = generate_pickup_code(db)
        stored_filename = f"{pickup_code}_{uuid.uuid4().hex[:12]}.pdf"
        upload_dir = Path(app.config["UPLOAD_FOLDER"])
        upload_dir.mkdir(parents=True, exist_ok=True)
        upload_path = upload_dir / stored_filename
        upload_path.write_bytes(pdf_bytes)

        total_amount = calculate_print_total(page_count, copies, print_type, sides, finishing)
        payment_status = "Paid" if payment_method == "online_upi" else "Unpaid"

        # Persist student profile in DB & session so they don't re-enter details next time
        upsert_student(db, usn, student_name, college_email)
        session.permanent = True
        session["student"] = {
            "usn": usn,
            "student_name": student_name,
            "college_email": college_email,
        }

        db.execute(
            """
            INSERT INTO print_jobs (
                pickup_code, usn, student_name, college_email, hostel_room,
                original_filename, stored_filename, file_size_bytes,
                page_count, copies, print_type, sides, finishing, instructions,
                total_amount, payment_method, payment_status, upi_txn_ref, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Queued')
            """,
            (
                pickup_code,
                usn,
                student_name,
                college_email,
                hostel_room,
                safe_original_name,
                stored_filename,
                len(pdf_bytes),
                page_count,
                copies,
                print_type,
                sides,
                finishing,
                instructions,
                total_amount,
                payment_method,
                payment_status,
                upi_txn_ref,
            ),
        )
        db.commit()

        return redirect(url_for("view_ticket", pickup_code=pickup_code))

    @app.route("/ticket/<pickup_code>", methods=["GET"])
    def view_ticket(pickup_code: str):
        db = get_db()
        job = db.execute(
            "SELECT * FROM print_jobs WHERE pickup_code = ? ORDER BY id DESC LIMIT 1",
            (pickup_code.strip(),),
        ).fetchone()
        if job is None:
            flash(f"No print order found for pickup code {pickup_code}.", "error")
            return redirect(url_for("index"))

        return render_template("ticket.html", job=job)

    # ---------------- Staff Routes ---------------- #

    @app.route("/staff/login", methods=["GET", "POST"])
    def staff_login():
        if session.get("staff_authenticated"):
            return redirect(url_for("staff_dashboard"))

        if request.method == "POST":
            pin = request.form.get("pin", "")
            if pin == app.config["STAFF_PIN"]:
                session["staff_authenticated"] = True
                return redirect(url_for("staff_dashboard"))
            flash("Incorrect staff PIN. Please try again.", "error")

        return render_template("staff_login.html")

    @app.route("/staff/logout", methods=["POST"])
    def staff_logout():
        session.pop("staff_authenticated", None)
        flash("Signed out of Staff Dashboard.", "info")
        return redirect(url_for("staff_login"))

    @app.route("/staff", methods=["GET"])
    @staff_required
    def staff_dashboard():
        db = get_db()
        status_filter = request.args.get("status", "All").strip()
        search_query = request.args.get("q", "").strip().upper()
        active_tab = request.args.get("tab", "queue").strip()

        # Counters across all jobs
        counter_rows = db.execute(
            "SELECT status, COUNT(*) AS cnt FROM print_jobs GROUP BY status"
        ).fetchall()
        counts = {s: 0 for s in VALID_STATUSES}
        for row in counter_rows:
            counts[row["status"]] = row["cnt"]

        flagged_usns = db.execute(
            """
            SELECT
                usn,
                MAX(student_name) AS student_name,
                MAX(college_email) AS college_email,
                MAX(hostel_room) AS hostel_room,
                COUNT(*) AS no_show_count,
                SUM(total_amount) AS total_dues,
                GROUP_CONCAT(pickup_code, ', ') AS pickup_codes,
                MAX(updated_at) AS last_no_show_at
            FROM print_jobs
            WHERE status = 'No-Show' AND flag_cleared = 0
            GROUP BY usn
            ORDER BY last_no_show_at DESC
            """
        ).fetchall()

        flagged_map = {row["usn"]: row["no_show_count"] for row in flagged_usns}

        query_parts = ["SELECT * FROM print_jobs WHERE 1=1"]
        params: list = []

        if status_filter != "All" and status_filter in VALID_STATUSES:
            query_parts.append("AND status = ?")
            params.append(status_filter)

        if search_query:
            query_parts.append("AND (pickup_code LIKE ? OR usn LIKE ? OR UPPER(student_name) LIKE ?)")
            like_val = f"%{search_query}%"
            params.extend([like_val, like_val, like_val])

        # Order active statuses first, newest within each group
        query_parts.append(
            """
            ORDER BY
                CASE status
                    WHEN 'Queued' THEN 1
                    WHEN 'Preparing' THEN 2
                    WHEN 'Ready' THEN 3
                    WHEN 'No-Show' THEN 4
                    WHEN 'Collected' THEN 5
                END,
                id DESC
            """
        )

        jobs = db.execute(" ".join(query_parts), params).fetchall()

        return render_template(
            "staff.html",
            jobs=jobs,
            counts=counts,
            flagged_usns=flagged_usns,
            flagged_map=flagged_map,
            status_filter=status_filter,
            search_query=search_query,
            active_tab=active_tab,
        )

    @app.route("/staff/job/<int:job_id>/status", methods=["POST"])
    @staff_required
    def update_job_status(job_id: int):
        db = get_db()
        job = db.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            abort(404)

        action = request.form.get("action", "")
        next_status_map = {
            "start_printing": "Preparing",
            "mark_ready": "Ready",
            "mark_collected": "Collected",
            "mark_no_show": "No-Show",
        }
        if action not in next_status_map:
            flash("Invalid job action requested.", "error")
            return redirect(url_for("staff_dashboard"))

        new_status = next_status_map[action]
        payment_status = job["payment_status"]
        flag_cleared = job["flag_cleared"]

        if action == "mark_collected":
            payment_status = "Paid"
            # If a previously No-Show job is collected and paid, mark its flag settled
            if job["status"] == "No-Show":
                flag_cleared = 1
        elif action == "mark_no_show":
            flag_cleared = 0

        # Persist student profile in DB & session so they don't re-enter details next time
        upsert_student(db, usn, student_name, college_email)
        session.permanent = True
        session["student"] = {
            "usn": usn,
            "student_name": student_name,
            "college_email": college_email,
        }

        db.execute(
            """
            UPDATE print_jobs
            SET status = ?, payment_status = ?, flag_cleared = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (new_status, payment_status, flag_cleared, job_id),
        )
        db.commit()

        flash(f"Order #{job['pickup_code']} ({job['usn']}) updated to {new_status}.", "info")
        return redirect(
            url_for(
                "staff_dashboard",
                status=request.form.get("current_filter", "All"),
                q=request.form.get("current_search", ""),
            )
        )

    @app.route("/staff/clear-flag/<usn>", methods=["POST"])
    @staff_required
    def clear_usn_flag(usn: str):
        db = get_db()
        clean_usn = usn.strip().upper()
        cur = db.execute(
            """
            UPDATE print_jobs
            SET flag_cleared = 1,
                cleared_at = datetime('now', 'localtime'),
                updated_at = datetime('now', 'localtime')
            WHERE usn = ? AND status = 'No-Show' AND flag_cleared = 0
            """,
            (clean_usn,),
        )
        db.commit()
        if cur.rowcount > 0:
            flash(f"Cleared No-Show flag for USN {clean_usn}. They may now use Pay at Counter again.", "info")
        else:
            flash(f"No active flags found for USN {clean_usn}.", "info")
        return redirect(url_for("staff_dashboard", tab="flagged"))

    @app.route("/staff/download/<int:job_id>", methods=["GET"])
    @staff_required
    def download_pdf(job_id: int):
        db = get_db()
        job = db.execute("SELECT * FROM print_jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            abort(404)

        upload_dir = Path(app.config["UPLOAD_FOLDER"])
        file_path = upload_dir / job["stored_filename"]
        if not file_path.exists():
            flash(f"PDF file for #{job['pickup_code']} was not found on disk.", "error")
            return redirect(url_for("staff_dashboard"))

        inline = request.args.get("view") == "1"
        return send_from_directory(
            app.config["UPLOAD_FOLDER"],
            job["stored_filename"],
            as_attachment=not inline,
            download_name=f"{job['pickup_code']}_{job['usn']}_{job['original_filename']}",
            mimetype="application/pdf",
        )


app = create_app()


if __name__ == "__main__":
    app.run(debug=True, host="127.0.0.1", port=5000)
