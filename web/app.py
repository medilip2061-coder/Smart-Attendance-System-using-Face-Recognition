import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# ============================================================
# PATHS & CONFIGURATION (supports persistent disks via env vars)
# ============================================================
PROJECT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"

DATA_DIR = Path(os.getenv("DATA_DIR", str(PROJECT_DIR))).resolve()
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "attendance.db"))).resolve()
FACE_DIR = Path(os.getenv("FACE_DIR", str(DATA_DIR / "data" / "faces"))).resolve()
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", str(DATA_DIR / "removed_student_faces"))).resolve()
MODEL_DIR = Path(os.getenv("MODEL_DIR", str(DATA_DIR / "recognisation" / "models"))).resolve()

MODEL_PATH = MODEL_DIR / "lbph_model.yml"
LABELS_PATH = MODEL_DIR / "labels.json"

DEFAULT_CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", "75"))
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB per frame upload
MAX_FACE_IMAGES_PER_STUDENT = 30
SESSION_COOKIE_NAME = "sas_session"
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", str(60 * 60 * 12)))  # 12 hours

SESSION_SECRET = os.getenv("SESSION_SECRET") or ""
if not SESSION_SECRET:
    SESSION_SECRET = secrets.token_hex(32)
    print(
        "[WARNING] SESSION_SECRET env var not set; using an ephemeral key. "
        "Sessions will reset on server restart."
    )

STUDENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,50}$")

# Simple in-memory login rate limiter (max 10 failed attempts per 15 min per IP)
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_login_lock = threading.Lock()
MAX_LOGIN_FAILURES = 10
LOGIN_WINDOW_SECONDS = 15 * 60

# Rate limiter for public student check-in endpoint (max 90 requests per 60 sec per IP)
_checkin_hits: dict[str, deque[float]] = defaultdict(deque)
_checkin_lock = threading.Lock()
MAX_CHECKIN_PER_MINUTE = 90
CHECKIN_WINDOW_SECONDS = 60

# Thread safety for OpenCV LBPH recognizer
_model_lock = threading.RLock()
_recognizer = None
_labels: dict[str, str] = {}
_model_loaded_at: Optional[str] = None


def _resolve_cascade_path() -> Path:
    candidates = [
        MODEL_DIR / "haarcascade_frontalface_default.xml",
        PROJECT_DIR / "recognisation" / "models" / "haarcascade_frontalface_default.xml",
    ]
    if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
        candidates.append(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
    for path in candidates:
        if path.exists():
            return path
    raise RuntimeError("Could not locate haarcascade_frontalface_default.xml")


CASCADE_PATH = _resolve_cascade_path()
_face_detector = cv2.CascadeClassifier(str(CASCADE_PATH))
if _face_detector.empty():
    raise RuntimeError(f"Could not load Haar Cascade model from {CASCADE_PATH}")


# ============================================================
# DATABASE HELPERS
# ============================================================
def ensure_directories() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    FACE_DIR.mkdir(parents=True, exist_ok=True)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)


@contextmanager
def get_db():
    ensure_directories()
    conn = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_database() -> None:
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT UNIQUE,
                name TEXT NOT NULL,
                email TEXT,
                face_encoding TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT,
                date TEXT,
                time TEXT,
                status TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL
            )
            """
        )

        # Ensure subject-wise columns exist (matches database/db_connection.py)
        existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(attendance)").fetchall()}
        new_cols = {
            "subject_name": "TEXT",
            "professor": "TEXT",
            "class_day": "TEXT",
            "class_time": "TEXT",
            "session_key": "TEXT",
        }
        for col, col_type in new_cols.items():
            if col not in existing_cols:
                conn.execute(f"ALTER TABLE attendance ADD COLUMN {col} {col_type}")

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_attendance_session
            ON attendance(student_id, date, session_key)
            """
        )

        # Optional env-based initial admin password for headless cloud deployments
        env_password = os.getenv("ADMIN_PASSWORD", "")
        existing_hash = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key='admin_password_hash'"
        ).fetchone()
        if env_password and not existing_hash:
            if len(env_password) >= 8:
                pw_hash = hash_password(env_password)
                conn.execute(
                    """
                    INSERT INTO app_settings(setting_key, setting_value)
                    VALUES('admin_password_hash', ?)
                    """,
                    (pw_hash,),
                )
                print("[INFO] Initialized admin password from ADMIN_PASSWORD env var.")
            else:
                print("[WARNING] ADMIN_PASSWORD env var is shorter than 8 characters; ignored.")

        # Optional env-based initial guest password
        env_guest_pw = os.getenv("GUEST_PASSWORD", "")
        existing_guest_hash = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key='guest_password_hash'"
        ).fetchone()
        if env_guest_pw and not existing_guest_hash:
            if len(env_guest_pw) >= 6:
                conn.execute(
                    """
                    INSERT INTO app_settings(setting_key, setting_value)
                    VALUES('guest_password_hash', ?)
                    """,
                    (hash_password(env_guest_pw),),
                )
                print("[INFO] Initialized guest password from GUEST_PASSWORD env var.")

        # Default public student check-in page to enabled unless explicitly disabled
        existing_checkin = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key='public_checkin_enabled'"
        ).fetchone()
        if not existing_checkin:
            conn.execute(
                """
                INSERT INTO app_settings(setting_key, setting_value)
                VALUES('public_checkin_enabled', '1')
                """
            )


def is_public_checkin_enabled() -> bool:
    val = setting_get("public_checkin_enabled")
    if val is None:
        return True
    return val == "1"


def setting_get(key: str) -> Optional[str]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT setting_value FROM app_settings WHERE setting_key=?",
            (key,),
        ).fetchone()
    return row["setting_value"] if row else None


def setting_set(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO app_settings(setting_key, setting_value)
            VALUES(?, ?)
            ON CONFLICT(setting_key)
            DO UPDATE SET setting_value=excluded.setting_value
            """,
            (key, value),
        )


# ============================================================
# PASSWORD HASHING & SIGNED SESSION COOKIES
# (Uses same PBKDF2 format as dashboard.py)
# ============================================================
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200000)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password: str, saved_hash: Optional[str]) -> bool:
    if not saved_hash or ":" not in saved_hash:
        return False
    try:
        salt_hex, digest_hex = saved_hash.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200000)
        return secrets.compare_digest(actual, expected)
    except Exception:
        return False


def _sign_token(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(SESSION_SECRET.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_token(token: Optional[str]) -> Optional[dict]:
    if not token or "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected_sig = hmac.new(
        SESSION_SECRET.encode("utf-8"), b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padding = "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(b64 + padding).decode("utf-8"))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


def _is_https(request: Request) -> bool:
    if os.getenv("COOKIE_SECURE", "").lower() in ("1", "true", "yes"):
        return True
    proto = request.headers.get("x-forwarded-proto", "")
    if proto:
        return proto.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def _set_session_cookie(response: Response, request: Request, role: str = "admin") -> None:
    token = _sign_token(
        {
            "role": role,
            "iat": int(time.time()),
            "exp": int(time.time()) + SESSION_TTL_SECONDS,
        }
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate_limit(ip: str) -> None:
    now = time.time()
    with _login_lock:
        attempts = _login_attempts[ip]
        while attempts and now - attempts[0] > LOGIN_WINDOW_SECONDS:
            attempts.popleft()
        if len(attempts) >= MAX_LOGIN_FAILURES:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Please wait 15 minutes and try again.",
            )


def _record_login_failure(ip: str) -> None:
    with _login_lock:
        _login_attempts[ip].append(time.time())


def _clear_login_failures(ip: str) -> None:
    with _login_lock:
        _login_attempts.pop(ip, None)


def _check_checkin_rate_limit(ip: str) -> None:
    now = time.time()
    with _checkin_lock:
        hits = _checkin_hits[ip]
        while hits and now - hits[0] > CHECKIN_WINDOW_SECONDS:
            hits.popleft()
        if len(hits) >= MAX_CHECKIN_PER_MINUTE:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many check-in requests. Please wait a moment and try again.",
            )
        hits.append(now)


def require_viewer(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    payload = _verify_token(token)
    if not payload or payload.get("role") not in ("admin", "guest"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return payload


def require_admin(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    payload = _verify_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    if payload.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required.",
        )
    return payload


# ============================================================
# PATH & INPUT VALIDATION
# ============================================================
def validate_student_id(student_id: str) -> str:
    sid = student_id.strip()
    if not STUDENT_ID_RE.match(sid):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student ID must be 1–50 characters (letters, numbers, '-' or '_' only).",
        )
    return sid


def safe_student_folder(student_id: str) -> Path:
    sid = validate_student_id(student_id)
    folder = (FACE_DIR / sid).resolve()
    if not folder.is_relative_to(FACE_DIR.resolve()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid student ID.")
    return folder


def count_face_images(student_id: str) -> int:
    try:
        folder = safe_student_folder(student_id)
    except HTTPException:
        return 0
    if not folder.exists():
        return 0
    return sum(
        1 for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png")
    )


def sanitize_csv_cell(value):
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


# ============================================================
# OPENCV FACE DETECTION / LBPH MODEL HELPERS
# ============================================================
def load_lbph_model() -> bool:
    global _recognizer, _labels, _model_loaded_at
    with _model_lock:
        if not hasattr(cv2, "face"):
            print("[ERROR] OpenCV face module missing. Install opencv-contrib-python-headless.")
            _recognizer = None
            _labels = {}
            return False
        if not MODEL_PATH.exists() or not LABELS_PATH.exists():
            _recognizer = None
            _labels = {}
            _model_loaded_at = None
            return False
        try:
            recognizer = cv2.face.LBPHFaceRecognizer_create()
            recognizer.read(str(MODEL_PATH))
            with open(LABELS_PATH, "r", encoding="utf-8") as f:
                labels = json.load(f)
            _recognizer = recognizer
            _labels = {str(k): str(v) for k, v in labels.items()}
            _model_loaded_at = datetime.now().isoformat(timespec="seconds")
            return True
        except Exception as exc:
            print(f"[ERROR] Failed to load LBPH model: {exc}")
            _recognizer = None
            _labels = {}
            return False


def decode_uploaded_image(data: bytes) -> tuple[np.ndarray, np.ndarray]:
    if not data:
        raise HTTPException(status_code=400, detail="Empty image uploaded.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 5 MB).")
    arr = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(status_code=400, detail="Could not decode image.")
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return frame, gray


def detect_faces(gray: np.ndarray):
    # Haar cascade runs slightly faster and cleaner on reasonable dimensions
    return _face_detector.detectMultiScale(
        gray,
        scaleFactor=1.2,
        minNeighbors=5,
        minSize=(60, 60),
    )


def train_lbph_model() -> dict:
    if not hasattr(cv2, "face"):
        raise HTTPException(
            status_code=500,
            detail="OpenCV face module missing. Install opencv-contrib-python-headless.",
        )

    ensure_directories()
    faces: list[np.ndarray] = []
    labels: list[int] = []
    label_map: dict[str, str] = {}
    current_label = 0
    per_student = []

    if not FACE_DIR.exists():
        raise HTTPException(status_code=400, detail="No face images found yet.")

    for student_folder in sorted(FACE_DIR.iterdir(), key=lambda p: p.name):
        if not student_folder.is_dir():
            continue
        student_id = student_folder.name
        image_count = 0
        for img_path in sorted(student_folder.iterdir()):
            if img_path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            img = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            img = cv2.resize(img, (200, 200))
            faces.append(img)
            labels.append(current_label)
            image_count += 1
        if image_count > 0:
            label_map[str(current_label)] = student_id
            per_student.append({"student_id": student_id, "images": image_count})
            current_label += 1

    if not faces:
        raise HTTPException(
            status_code=400,
            detail="No face images available to train. Capture student faces first.",
        )

    with _model_lock:
        recognizer = cv2.face.LBPHFaceRecognizer_create(
            radius=1, neighbors=8, grid_x=8, grid_y=8
        )
        recognizer.train(faces, np.array(labels, dtype=np.int32))
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        recognizer.write(str(MODEL_PATH))
        with open(LABELS_PATH, "w", encoding="utf-8") as f:
            json.dump(label_map, f, indent=4)

    load_lbph_model()
    return {
        "total_images": len(faces),
        "total_students": len(label_map),
        "students": per_student,
        "trained_at": _model_loaded_at,
    }


def mark_attendance_db(
    student_id: str,
    subject_name: str = "",
    professor: str = "",
    class_day: str = "",
    class_time: str = "",
) -> str:
    now = datetime.now()
    current_date = now.strftime("%Y-%m-%d")
    current_time = now.strftime("%H:%M:%S")
    subject_name = subject_name.strip()
    professor = professor.strip()
    class_day = class_day.strip()
    class_time = class_time.strip()
    session_key = f"{current_date}|{subject_name}|{class_time}" if subject_name else f"{current_date}|GENERAL|"

    with get_db() as conn:
        if subject_name:
            existing = conn.execute(
                """
                SELECT id FROM attendance
                WHERE student_id=? AND date=? AND session_key=?
                LIMIT 1
                """,
                (student_id, current_date, session_key),
            ).fetchone()
        else:
            existing = conn.execute(
                """
                SELECT id FROM attendance
                WHERE student_id=? AND date=?
                LIMIT 1
                """,
                (student_id, current_date),
            ).fetchone()

        if existing:
            return "ALREADY MARKED PRESENT"

        conn.execute(
            """
            INSERT INTO attendance
            (student_id, date, time, status, subject_name, professor, class_day, class_time, session_key)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                student_id,
                current_date,
                current_time,
                "Present",
                subject_name or None,
                professor or None,
                class_day or None,
                class_time or None,
                session_key,
            ),
        )
        return "PRESENT - ATTENDANCE SAVED"


# ============================================================
# FASTAPI APP
# ============================================================
app = FastAPI(title="Smart Attendance System", version="2.0.0")


@app.on_event("startup")
def on_startup():
    ensure_directories()
    init_database()
    load_lbph_model()


# ---------------- PYDANTIC SCHEMAS ----------------
class PasswordPayload(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)


class ChangePasswordPayload(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class GuestPasswordPayload(BaseModel):
    password: str = Field("", max_length=128)


class PublicCheckinTogglePayload(BaseModel):
    enabled: bool


class StudentCreatePayload(BaseModel):
    student_id: str
    name: str = Field(..., min_length=1, max_length=120)
    email: Optional[str] = Field("", max_length=160)


class StudentUpdatePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: Optional[str] = Field("", max_length=160)


# ---------------- HEALTH ----------------
@app.get("/api/health")
def health_check():
    return {"status": "ok"}


# ---------------- AUTH ----------------
@app.get("/api/auth/status")
def auth_status(request: Request):
    has_admin = bool(setting_get("admin_password_hash"))
    has_guest = bool(setting_get("guest_password_hash"))
    payload = _verify_token(request.cookies.get(SESSION_COOKIE_NAME))
    role = payload.get("role") if payload and payload.get("role") in ("admin", "guest") else None
    return {
        "needs_setup": not has_admin,
        "authenticated": role is not None,
        "role": role,
        "guest_enabled": has_guest,
        "public_checkin_enabled": is_public_checkin_enabled(),
    }


@app.post("/api/auth/setup")
def auth_setup(body: PasswordPayload, request: Request, response: Response):
    if setting_get("admin_password_hash"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Admin password is already configured.",
        )
    if len(body.password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters.",
        )
    setting_set("admin_password_hash", hash_password(body.password))
    _set_session_cookie(response, request, role="admin")
    return {"ok": True, "role": "admin", "message": "Admin password created."}


@app.post("/api/auth/login")
def auth_login(body: PasswordPayload, request: Request, response: Response):
    ip = _client_ip(request)
    _check_rate_limit(ip)
    saved = setting_get("admin_password_hash")
    if not saved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admin password has not been set up yet.",
        )
    if not verify_password(body.password, saved):
        _record_login_failure(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect password.",
        )
    _clear_login_failures(ip)
    _set_session_cookie(response, request, role="admin")
    return {"ok": True, "role": "admin"}


@app.post("/api/auth/guest-login")
def auth_guest_login(body: PasswordPayload, request: Request, response: Response):
    ip = _client_ip(request)
    _check_rate_limit(ip)
    saved_guest = setting_get("guest_password_hash")
    if not saved_guest:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Guest demo login is not enabled. Ask the admin to set a guest password.",
        )
    if not verify_password(body.password, saved_guest):
        _record_login_failure(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect guest password.",
        )
    _clear_login_failures(ip)
    _set_session_cookie(response, request, role="guest")
    return {"ok": True, "role": "guest"}


@app.post("/api/auth/guest-password")
def set_guest_password(body: GuestPasswordPayload, _user: dict = Depends(require_admin)):
    pw = body.password.strip()
    if not pw:
        with get_db() as conn:
            conn.execute("DELETE FROM app_settings WHERE setting_key='guest_password_hash'")
        return {"ok": True, "guest_enabled": False, "message": "Guest demo login disabled."}
    if len(pw) < 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Guest password must be at least 6 characters.",
        )
    setting_set("guest_password_hash", hash_password(pw))
    return {"ok": True, "guest_enabled": True, "message": "Guest demo password saved."}


@app.post("/api/settings/public-checkin")
def set_public_checkin(body: PublicCheckinTogglePayload, _user: dict = Depends(require_admin)):
    setting_set("public_checkin_enabled", "1" if body.enabled else "0")
    return {
        "ok": True,
        "public_checkin_enabled": body.enabled,
        "message": "Public check-in page enabled." if body.enabled else "Public check-in page disabled.",
    }


@app.post("/api/auth/logout")
def auth_logout(response: Response):
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@app.post("/api/auth/change-password")
def auth_change_password(body: ChangePasswordPayload, _user: dict = Depends(require_admin)):
    saved = setting_get("admin_password_hash")
    if not verify_password(body.current_password, saved):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect.",
        )
    setting_set("admin_password_hash", hash_password(body.new_password))
    return {"ok": True, "message": "Password updated."}


# ---------------- DASHBOARD STATS ----------------
@app.get("/api/stats")
def get_stats(_user: dict = Depends(require_viewer)):
    today = date.today().isoformat()
    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0] or 0
        present = (
            conn.execute(
                """
                SELECT COUNT(DISTINCT student_id)
                FROM attendance
                WHERE date=? AND LOWER(status)='present'
                """,
                (today,),
            ).fetchone()[0]
            or 0
        )
        total_records = conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0] or 0
    absent = max(total - present, 0)
    rate = round(present * 100 / total) if total else 0
    return {
        "total_students": total,
        "present_today": present,
        "absent_today": absent,
        "attendance_rate": rate,
        "total_records": total_records,
        "model_ready": _recognizer is not None,
        "trained_students": len(_labels),
        "today": today,
    }


# ---------------- STUDENTS CRUD ----------------
@app.get("/api/students")
def list_students(search: str = "", _user: dict = Depends(require_admin)):
    q = search.strip()
    with get_db() as conn:
        if q:
            term = f"%{q}%"
            rows = conn.execute(
                """
                SELECT id, student_id, name, email
                FROM students
                WHERE student_id LIKE ? OR name LIKE ? OR COALESCE(email,'') LIKE ?
                ORDER BY name
                """,
                (term, term, term),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, student_id, name, email FROM students ORDER BY name"
            ).fetchall()
    return [
        {
            "id": r["id"],
            "student_id": r["student_id"],
            "name": r["name"],
            "email": r["email"] or "",
            "face_images": count_face_images(r["student_id"]),
        }
        for r in rows
    ]


@app.post("/api/students", status_code=status.HTTP_201_CREATED)
def create_student(body: StudentCreatePayload, _user: dict = Depends(require_admin)):
    sid = validate_student_id(body.student_id)
    name = body.name.strip()
    email = (body.email or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Student name cannot be empty.")
    try:
        with get_db() as conn:
            cur = conn.execute(
                "INSERT INTO students (student_id, name, email) VALUES (?, ?, ?)",
                (sid, name, email),
            )
            new_id = cur.lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="This Student ID already exists.")
    return {"id": new_id, "student_id": sid, "name": name, "email": email, "face_images": 0}


@app.put("/api/students/{db_id}")
def update_student(db_id: int, body: StudentUpdatePayload, _user: dict = Depends(require_admin)):
    name = body.name.strip()
    email = (body.email or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Student name cannot be empty.")
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE students SET name=?, email=? WHERE id=?",
            (name, email, db_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Student not found.")
    return {"ok": True}


@app.delete("/api/students/{db_id}")
def delete_student(db_id: int, _user: dict = Depends(require_admin)):
    with get_db() as conn:
        row = conn.execute(
            "SELECT student_id, name FROM students WHERE id=?",
            (db_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Student not found.")
        student_id = row["student_id"]
        student_name = row["name"]

        # Move face folder to recoverable backup, matching dashboard.py
        try:
            student_folder = safe_student_folder(student_id)
            if student_folder.exists():
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                shutil.move(str(student_folder), str(BACKUP_DIR / f"{student_id}_{stamp}"))
        except HTTPException:
            pass

        conn.execute("DELETE FROM students WHERE id=?", (db_id,))
    return {
        "ok": True,
        "message": f"{student_name} removed. Attendance history preserved. Please retrain the model.",
    }


# ---------------- FACE CAPTURE ----------------
@app.post("/api/faces/capture")
async def capture_face(
    student_id: str = Form(...),
    image: UploadFile = File(...),
    _user: dict = Depends(require_admin),
):
    sid = validate_student_id(student_id)
    with get_db() as conn:
        student = conn.execute(
            "SELECT name FROM students WHERE student_id=?",
            (sid,),
        ).fetchone()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found. Register the student first.")

    folder = safe_student_folder(sid)
    folder.mkdir(parents=True, exist_ok=True)
    existing_imgs = sorted(folder.glob("*.jpg"))
    if len(existing_imgs) >= MAX_FACE_IMAGES_PER_STUDENT:
        return {
            "saved": False,
            "count": len(existing_imgs),
            "max": MAX_FACE_IMAGES_PER_STUDENT,
            "message": f"Already captured {MAX_FACE_IMAGES_PER_STUDENT} images for this student.",
        }

    data = await image.read()
    _frame, gray = decode_uploaded_image(data)
    faces = detect_faces(gray)

    if len(faces) == 0:
        return JSONResponse(
            status_code=422,
            content={"saved": False, "count": len(existing_imgs), "message": "No face detected. Face the camera clearly."},
        )
    if len(faces) > 1:
        return JSONResponse(
            status_code=422,
            content={"saved": False, "count": len(existing_imgs), "message": "Multiple faces detected. Keep only one person in frame."},
        )

    x, y, w, h = [int(v) for v in faces[0]]
    face_crop = cv2.resize(gray[y : y + h, x : x + w], (200, 200))

    # Avoid overwriting if any previous file was removed
    next_index = len(existing_imgs) + 1
    filename = folder / f"{sid}_{next_index:02d}.jpg"
    while filename.exists():
        next_index += 1
        filename = folder / f"{sid}_{next_index:02d}.jpg"

    cv2.imwrite(str(filename), face_crop)
    new_count = count_face_images(sid)
    return {
        "saved": True,
        "count": new_count,
        "max": MAX_FACE_IMAGES_PER_STUDENT,
        "box": {"x": x, "y": y, "w": w, "h": h},
        "message": f"Image {new_count}/{MAX_FACE_IMAGES_PER_STUDENT} saved!",
    }


@app.delete("/api/faces/{student_id}")
def clear_student_faces(student_id: str, _user: dict = Depends(require_admin)):
    sid = validate_student_id(student_id)
    folder = safe_student_folder(sid)
    if folder.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.move(str(folder), str(BACKUP_DIR / f"{sid}_cleared_{stamp}"))
    return {"ok": True, "count": 0, "message": "Face images archived. Capture new photos and retrain."}


# ---------------- MODEL TRAINING & STATUS ----------------
@app.get("/api/model/status")
def model_status(_user: dict = Depends(require_admin)):
    student_folders = []
    total_images = 0
    if FACE_DIR.exists():
        for folder in sorted(FACE_DIR.iterdir(), key=lambda p: p.name):
            if folder.is_dir():
                cnt = sum(
                    1
                    for p in folder.iterdir()
                    if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png")
                )
                total_images += cnt
                student_folders.append({"student_id": folder.name, "images": cnt})
    return {
        "model_loaded": _recognizer is not None,
        "model_exists": MODEL_PATH.exists(),
        "labels_exists": LABELS_PATH.exists(),
        "cascade_exists": CASCADE_PATH.exists(),
        "trained_students": len(_labels),
        "model_loaded_at": _model_loaded_at,
        "total_face_images": total_images,
        "face_folders": student_folders,
    }


@app.post("/api/model/train")
def train_model_endpoint(_user: dict = Depends(require_admin)):
    return train_lbph_model()


# ---------------- LIVE RECOGNITION ----------------
async def _run_recognition(
    image: UploadFile,
    threshold: float,
    subject_name: str,
    professor: str,
    class_day: str,
    class_time: str,
) -> dict:
    threshold = max(20.0, min(150.0, float(threshold)))
    data = await image.read()
    _frame, gray = decode_uploaded_image(data)
    height, width = gray.shape[:2]
    faces = detect_faces(gray)

    with _model_lock:
        recognizer = _recognizer
        labels = dict(_labels)

    if recognizer is None:
        return {
            "model_ready": False,
            "frame_width": width,
            "frame_height": height,
            "faces": [
                {
                    "x": int(x),
                    "y": int(y),
                    "w": int(w),
                    "h": int(h),
                    "recognized": False,
                    "name": "MODEL NOT TRAINED",
                    "student_id": None,
                    "confidence": None,
                    "status": "Train the model first",
                }
                for (x, y, w, h) in faces
            ],
        }

    results = []
    student_ids_to_lookup = set()
    predictions = []
    for (x, y, w, h) in faces:
        face_crop = cv2.resize(gray[y : y + h, x : x + w], (200, 200))
        with _model_lock:
            label, confidence = recognizer.predict(face_crop)
        sid = labels.get(str(label)) if confidence < threshold else None
        if sid:
            student_ids_to_lookup.add(sid)
        predictions.append((int(x), int(y), int(w), int(h), float(confidence), sid))

    names_map: dict[str, str] = {}
    if student_ids_to_lookup:
        placeholders = ",".join("?" for _ in student_ids_to_lookup)
        with get_db() as conn:
            rows = conn.execute(
                f"SELECT student_id, name FROM students WHERE student_id IN ({placeholders})",
                tuple(student_ids_to_lookup),
            ).fetchall()
        names_map = {r["student_id"]: r["name"] for r in rows}

    for x, y, w, h, conf, sid in predictions:
        if sid:
            att_status = mark_attendance_db(
                sid,
                subject_name=subject_name,
                professor=professor,
                class_day=class_day,
                class_time=class_time,
            )
            results.append(
                {
                    "x": x,
                    "y": y,
                    "w": w,
                    "h": h,
                    "recognized": True,
                    "student_id": sid,
                    "name": names_map.get(sid, "Registered Student"),
                    "confidence": round(conf, 2),
                    "status": att_status,
                }
            )
        else:
            results.append(
                {
                    "x": x,
                    "y": y,
                    "w": w,
                    "h": h,
                    "recognized": False,
                    "student_id": None,
                    "name": "UNKNOWN STUDENT",
                    "confidence": round(conf, 2),
                    "status": "NOT RECOGNIZED",
                }
            )

    return {
        "model_ready": True,
        "frame_width": width,
        "frame_height": height,
        "faces": results,
    }


@app.post("/api/recognize")
async def recognize_frame(
    image: UploadFile = File(...),
    threshold: float = Form(DEFAULT_CONFIDENCE_THRESHOLD),
    subject_name: str = Form(""),
    professor: str = Form(""),
    class_day: str = Form(""),
    class_time: str = Form(""),
    _user: dict = Depends(require_viewer),
):
    return await _run_recognition(image, threshold, subject_name, professor, class_day, class_time)


# ---------------- PUBLIC STUDENT CHECK-IN ----------------
@app.get("/api/public/status")
def public_status():
    return {
        "enabled": is_public_checkin_enabled(),
        "model_ready": _recognizer is not None,
        "trained_students": len(_labels),
    }


@app.post("/api/public/checkin")
async def public_checkin(
    request: Request,
    image: UploadFile = File(...),
    subject_name: str = Form(""),
    class_time: str = Form(""),
):
    if not is_public_checkin_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Student check-in page is currently disabled by the admin.",
        )
    _check_checkin_rate_limit(_client_ip(request))
    return await _run_recognition(
        image=image,
        threshold=DEFAULT_CONFIDENCE_THRESHOLD,
        subject_name=subject_name,
        professor="",
        class_day=datetime.now().strftime("%A"),
        class_time=class_time,
    )


# ---------------- ATTENDANCE & REPORTS ----------------
@app.get("/api/attendance")
def list_attendance(search: str = "", limit: int = 500, _user: dict = Depends(require_viewer)):
    limit = max(1, min(2000, limit))
    q = search.strip()
    query = """
        SELECT a.id, a.student_id,
               COALESCE(s.name, 'Former/Unknown Student') AS name,
               a.date, a.time, a.status,
               COALESCE(a.subject_name, '') AS subject_name,
               COALESCE(a.professor, '') AS professor,
               COALESCE(a.class_time, '') AS class_time
        FROM attendance a
        LEFT JOIN students s ON s.student_id = a.student_id
    """
    params: list = []
    if q:
        term = f"%{q}%"
        query += """
            WHERE a.student_id LIKE ?
               OR COALESCE(s.name, '') LIKE ?
               OR a.date LIKE ?
               OR a.status LIKE ?
               OR COALESCE(a.subject_name, '') LIKE ?
        """
        params.extend([term, term, term, term, term])
    query += " ORDER BY a.date DESC, a.time DESC, a.id DESC LIMIT ?"
    params.append(limit)
    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/reports")
def get_reports(_user: dict = Depends(require_viewer)):
    with get_db() as conn:
        daily = conn.execute(
            """
            SELECT date,
                   COUNT(DISTINCT CASE WHEN LOWER(status)='present' THEN student_id END) AS present_count,
                   COUNT(*) AS record_count
            FROM attendance
            GROUP BY date
            ORDER BY date DESC
            LIMIT 31
            """
        ).fetchall()
        monthly = conn.execute(
            """
            SELECT substr(date, 1, 7) AS month,
                   COUNT(DISTINCT student_id) AS student_count,
                   COUNT(*) AS record_count
            FROM attendance
            GROUP BY substr(date, 1, 7)
            ORDER BY month DESC
            LIMIT 12
            """
        ).fetchall()
    return {
        "daily": [dict(r) for r in daily],
        "monthly": [dict(r) for r in monthly],
    }


# ---------------- CSV EXPORTS ----------------
@app.get("/api/export/students")
def export_students_csv(_user: dict = Depends(require_admin)):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, student_id, name, email FROM students ORDER BY name"
        ).fetchall()
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel
    writer = csv.writer(buf)
    writer.writerow(["Database ID", "Student ID", "Name", "Email"])
    for r in rows:
        writer.writerow([sanitize_csv_cell(v) for v in (r["id"], r["student_id"], r["name"], r["email"])])
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="students.csv"'},
    )


@app.get("/api/export/attendance")
def export_attendance_csv(_user: dict = Depends(require_admin)):
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.student_id,
                   COALESCE(s.name, 'Former/Unknown Student') AS name,
                   a.date, a.time, a.status,
                   COALESCE(a.subject_name, '') AS subject_name,
                   COALESCE(a.professor, '') AS professor,
                   COALESCE(a.class_time, '') AS class_time
            FROM attendance a
            LEFT JOIN students s ON s.student_id = a.student_id
            ORDER BY a.date DESC, a.time DESC, a.id DESC
            """
        ).fetchall()
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        ["Record ID", "Student ID", "Student Name", "Date", "Time", "Status", "Subject", "Professor", "Class Time"]
    )
    for r in rows:
        writer.writerow(
            [
                sanitize_csv_cell(r[col])
                for col in ("id", "student_id", "name", "date", "time", "status", "subject_name", "professor", "class_time")
            ]
        )
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="attendance_report.csv"'},
    )


# ---------------- SYSTEM STATUS ----------------
@app.get("/api/settings/status")
def settings_status(_user: dict = Depends(require_admin)):
    return {
        "database_exists": DB_PATH.exists(),
        "database_path": str(DB_PATH),
        "model_exists": MODEL_PATH.exists(),
        "labels_exists": LABELS_PATH.exists(),
        "cascade_exists": CASCADE_PATH.exists(),
        "face_dir": str(FACE_DIR),
        "opencv_version": cv2.__version__,
        "opencv_face_module": hasattr(cv2, "face"),
        "model_loaded": _recognizer is not None,
        "trained_students": len(_labels),
        "model_loaded_at": _model_loaded_at,
        "session_secret_configured": bool(os.getenv("SESSION_SECRET")),
        "guest_enabled": bool(setting_get("guest_password_hash")),
        "public_checkin_enabled": is_public_checkin_enabled(),
    }


# ---------------- STATIC FRONTEND ----------------
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/checkin")
def serve_checkin():
    return FileResponse(str(STATIC_DIR / "checkin.html"))
