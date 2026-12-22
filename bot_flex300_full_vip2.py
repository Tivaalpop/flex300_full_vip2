# -*- coding: utf-8 -*-
import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import random
import re
import sqlite3
import string
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse
from zoneinfo import ZoneInfo

import aiohttp
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# كتم تحذيرات SSL للطلبات المباشرة
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

# ================== 1. التوقيت المحلي (القاهرة) ==================
try:
    CAIRO_TZ = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO_TZ = None


def now_cairo() -> datetime:
    if CAIRO_TZ is None:
        return datetime.utcnow() + timedelta(hours=2)
    return datetime.now(CAIRO_TZ).replace(tzinfo=None)


# ================== 2. الإعدادات العامة ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "8750833576:AAG4bLZ0tZZmn9Vzlum7S7iTpJkvhGCcAkc").strip()
ADMIN_ID = 1444139300
LOG_FILE = Path("bot_actions.log")
MAINTENANCE_MODE = False
TOKEN_REFRESH_THRESHOLD = 300  # تجديد التوكن قبل انتهائه بـ 5 دقائق
MAX_SENDONLY_ATTEMPTS = 15     # الحد الأقصى لمحاولات تعليق الدعوتين
PASSWORD_SAVE_HOURS = 24 * 30  # مدة حفظ كلمة المرور للدخول التلقائي (30 يوم)

GENERIC_ACCOUNT_NAMES = {"", "مستخدم", "بطل", "VF-app", "صديقي"}

SYSTEM_TRANSLATIONS = {
    "14pt_Raya7Balak": "ريح بالك كله 14 قرش",
    "14PTS": "14 قرش",
    "14pt": "14 قرش",
    "100_100_Mokalamat": "100% مكالمات",
    "Flex_40": "فليكس 40", "Flex_60": "فليكس 60", "Flex_90": "فليكس 90",
    "Flex_130": "فليكس 130", "Flex_260": "فليكس 260",
    "Flex_45": "فليكس 45", "Flex_70": "فليكس 70", "Flex_100": "فليكس 100",
    "Flex_150": "فليكس 150", "Flex_300": "فليكس 300",
    "Flex_Family_2021": "فليكس فاميلي 2021",
    "Flex_Family_2024": "فليكس فاميلي 2024",
    "Flex_Family_Member": "فليكس فاميلي",
    "Flex_Family": "فليكس فاميلي",
    "Family_Flex": "فليكس فاميلي",
    "Flex_2021": "فليكس 2021", "Flex_2024": "فليكس 2024",
    "511": "فليكس 40", "513": "فليكس 60", "515": "فليكس 90",
    "517": "فليكس 130", "523": "فليكس 300",
    "627": "فليكس 45", "629": "فليكس 70", "631": "فليكس 100",
    "633": "فليكس 150", "637": "فليكس 300",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"), logging.StreamHandler()],
)
logger = logging.getLogger("family_bot")


def log_action(user_id: int, action: str, details: str = "") -> None:
    logger.info(f"User {user_id}: {action} - {details}")


def admin_log(action: str, details: str = "") -> None:
    logger.info(f"ADMIN: {action} - {details}")


# ================== 3. محرك الشبكة والبروكسي والأقفال ==================
PROXY_URL = (
    os.getenv("VODAFONE_PROXY")
    or os.getenv("ALL_PROXY")
    or os.getenv("HTTPS_PROXY")
    or os.getenv("HTTP_PROXY")
    or ""
).strip()

PROXIES_DICT = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None


def create_turbo_session() -> requests.Session:
    session = requests.Session()
    retry_strategy = Retry(
        total=2,
        backoff_factor=0.4,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=["HEAD", "GET", "OPTIONS"],
    )
    adapter = HTTPAdapter(pool_connections=150, pool_maxsize=150, max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.trust_env = True
    if PROXIES_DICT:
        session.proxies.update(PROXIES_DICT)
    return session


HTTP_SESSION = create_turbo_session()
WEB_HTTP_SESSION = create_turbo_session()
GLOBAL_AIOHTTP_SESSION: Optional[aiohttp.ClientSession] = None


async def get_aiohttp_session() -> aiohttp.ClientSession:
    global GLOBAL_AIOHTTP_SESSION
    if GLOBAL_AIOHTTP_SESSION is None or GLOBAL_AIOHTTP_SESSION.closed:
        connector = aiohttp.TCPConnector(limit=80, limit_per_host=30, ssl=False, keepalive_timeout=30)
        timeout = aiohttp.ClientTimeout(total=18, connect=8)
        GLOBAL_AIOHTTP_SESSION = aiohttp.ClientSession(connector=connector, timeout=timeout)
    return GLOBAL_AIOHTTP_SESSION


USER_OPERATION_LOCKS: Dict[int, asyncio.Lock] = {}
REFRESH_TOKEN_CACHE: Dict[str, Dict[str, Any]] = {}
QUICK_DASH_CACHE: Dict[str, Tuple[datetime, Dict[str, Any]]] = {}
QUICK_DASH_TTL_SECONDS = 60


def get_user_operation_lock(user_id: int) -> asyncio.Lock:
    lock = USER_OPERATION_LOCKS.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        USER_OPERATION_LOCKS[user_id] = lock
    return lock


# ================== 4. محرك البصمة الثابتة المحدث (2026.8.4 - 2026.11.1) ==================
DEVICE_PROFILES = [
    ("HONOR VKJ-NX9", "17", "2026.8.4", "1208"),
    ("Samsung SM-S918B", "15", "2026.11.1", "1246"),
    ("Samsung SM-A556E", "15", "2026.11.1", "1246"),
    ("OPPO CPH2581", "14", "2026.10.2", "1235"),
    ("Xiaomi 2312DRA50G", "15", "2026.11.1", "1246"),
    ("Realme RMX3851", "14", "2026.9.3", "1222"),
    ("Infinix X6851", "14", "2026.8.4", "1208"),
    ("Samsung SM-A165F", "15", "2026.11.1", "1246"),
]

STICKY_FINGERPRINT_CACHE: Dict[str, Dict[str, str]] = {}


def get_sticky_fingerprint(msisdn: Optional[str] = None) -> Dict[str, str]:
    """يولد بصمة جهاز ثابتة لكل رقم هاتف لمنع فودافون من كشف تغير الجهاز."""
    if not msisdn:
        model, os_v, app_v, build_n = random.choice(DEVICE_PROFILES)
        return {
            "device_model": model,
            "os_version": os_v,
            "app_ver": app_v,
            "build_num": build_n,
            "device_id": "".join(random.choices("0123456789abcdef", k=16)),
            "digital_id": "".join(random.choices(string.ascii_uppercase + string.digits, k=13)),
        }
    if msisdn in STICKY_FINGERPRINT_CACHE:
        return STICKY_FINGERPRINT_CACHE[msisdn]

    seed_hash = hashlib.sha256(f"VF_STICKY_{msisdn}_SALT2026V2".encode()).hexdigest()
    profile_idx = int(seed_hash[:8], 16) % len(DEVICE_PROFILES)
    model, os_v, app_v, build_n = DEVICE_PROFILES[profile_idx]
    device_id = seed_hash[8:24]

    chars = string.ascii_uppercase + string.digits
    digital_id = "".join(
        chars[int(seed_hash[24 + i * 2 : 26 + i * 2], 16) % len(chars)] for i in range(13)
    )
    fp = {
        "device_model": model,
        "os_version": os_v,
        "app_ver": app_v,
        "build_num": build_n,
        "device_id": device_id,
        "digital_id": digital_id,
    }
    STICKY_FINGERPRINT_CACHE[msisdn] = fp
    return fp


def get_slot_fingerprint(msisdn: str, slot_id: int = 0) -> Dict[str, str]:
    """
    بصمة الـ Slot الموحدة:
    - slot 0 = البصمة الأساسية للرقم (نفس بصمة تسجيل دخول البوت والـ API العادي).
    - slot 1+ = بصمات أجهزة إضافية مستقلة تُستخدم لجلسات تعليق الدعوات.
    """
    slot_num = int(slot_id or 0)
    key = msisdn if slot_num == 0 else f"{msisdn}_slot_{slot_num}"
    return get_sticky_fingerprint(key)


def slot_fingerprint_headers(fp: Dict[str, str]) -> Dict[str, str]:
    """الهيدرز الكاملة لبصمة الجهاز (نفس اللي بتتبعت في طلب الدعوة الناجح)."""
    return {
        "device-id": fp["device_id"],
        "digitalId": fp["digital_id"],
        "x-agent-device": fp["device_model"],
        "x-agent-version": fp["app_ver"],
        "x-agent-build": fp["build_num"],
        "x-agent-operatingsystem": fp["os_version"],
    }


# ================== 5. أدوات النصوص والتحقق وقراءة الـ JWT ==================
def convert_to_local(phone: str) -> str:
    return "0" + phone[2:] if phone.startswith("20") and len(phone) == 12 else phone


def _safe_str(val: Any) -> str:
    return str(val).strip() if val is not None else ""


def _safe_md(text: Any) -> str:
    s = str(text or "")
    for ch in ("\\", "*", "_", "`", "["):
        s = s.replace(ch, "")
    return s.strip()


def _normalize_arabic_digits(text: str) -> str:
    trans = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
    return (text or "").translate(trans).strip()


def _clean_bearer(token: str) -> str:
    return (token or "").replace("Bearer ", "").strip()


def progress_bar(current: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "▱" * width + " 0%"
    pct = max(0.0, min(100.0, (current / total) * 100.0))
    filled = int(round(width * pct / 100.0))
    return "▰" * filled + "▱" * (width - filled) + f" {pct:.0f}%"


async def safe_delete_message(message: Any) -> None:
    if not message:
        return
    try:
        await message.delete()
    except Exception:
        pass


def translate_system(system_name: Optional[str]) -> str:
    if not system_name:
        return "غير محدد"
    raw = str(system_name).strip()
    if not raw or raw.lower() == "none":
        return "غير محدد"

    m = re.match(r"^Flex[_\s]+(\d+)(?:[_\s]+(\d{4}))?$", raw, re.IGNORECASE)
    if m:
        tier, year = m.group(1), m.group(2)
        return f"فليكس {tier}" + (f" ({year})" if year else "")

    m_fam = re.match(r"^Flex[_\s]+Family[_\s]+(\d{4})$", raw, re.IGNORECASE)
    if m_fam:
        return f"فليكس فاميلي ({m_fam.group(1)})"

    if raw in SYSTEM_TRANSLATIONS:
        return SYSTEM_TRANSLATIONS[raw]
    for key, value in SYSTEM_TRANSLATIONS.items():
        if key in raw:
            return value
    return raw.replace("_", " ")


def validate_phone(number: str) -> Tuple[bool, str]:
    if not number.isdigit():
        return False, "❌ الرقم يجب أن يحتوي على أرقام فقط"
    if len(number) != 11:
        return False, "❌ الرقم يجب أن يكون 11 رقماً"
    if not number.startswith("01"):
        return False, "❌ الرقم يجب أن يبدأ بـ 01"
    return True, "✅"


def extract_jwt_userinfo(token: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    try:
        clean_tok = _clean_bearer(token)
        parts = clean_tok.split(".")
        if len(parts) < 2:
            return info
        payload_b64 = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8", errors="ignore"))
        if not isinstance(data, dict):
            return info
        ui = data.get("userInfo") if isinstance(data.get("userInfo"), dict) else {}

        first = _safe_str(ui.get("firstName") or data.get("given_name"))
        last = _safe_str(ui.get("lastName") or data.get("family_name"))
        full_name = f"{first} {last}".strip()
        if not full_name:
            for key in ("name", "fullName", "customerName"):
                cand = _safe_str(ui.get(key) or data.get(key))
                if cand and not cand.isdigit() and not cand.startswith(("01", "201")):
                    full_name = cand
                    break

        authorities = ui.get("authorities") if isinstance(ui.get("authorities"), list) else []
        role = _safe_str(ui.get("contractRole")).upper()
        info = {
            "full_name": full_name,
            "first_name": first,
            "last_name": last,
            "msisdn": _safe_str(ui.get("msisdn")),
            "customer_id": _safe_str(ui.get("customerID")),
            "contract_id": _safe_str(ui.get("contractId")),
            "account_number": _safe_str(ui.get("accountNumber")),
            "service_class_name": _safe_str(ui.get("serviceClassName")),
            "service_class_code": _safe_str(ui.get("serviceClassCode") or data.get("serviceClassCode")),
            "contract_sub_type": _safe_str(ui.get("contractSubType")),
            "tariff_model_name": _safe_str(ui.get("tariffModelName")),
            "customer_type": _safe_str(ui.get("customerType") or ui.get("contractType")),
            "contract_status": _safe_str(ui.get("contractStatus")),
            "email": _safe_str(ui.get("email") or data.get("email")),
            "is_owner": role == "OWNER" or "ROLE_OWNER" in authorities,
            "contract_role": role,
        }
    except Exception:
        pass
    return info


def extract_name_from_jwt(token: str, fallback_name: str = "صديقي") -> str:
    ui = extract_jwt_userinfo(token)
    name = (ui.get("full_name") or "").strip()
    if name and not name.isdigit() and not name.startswith(("01", "201")):
        return name
    return (fallback_name or "").strip()


def extract_tariff_from_jwt(token: str) -> Optional[str]:
    ui = extract_jwt_userinfo(token)
    return (
        ui.get("service_class_name")
        or ui.get("contract_sub_type")
        or ui.get("tariff_model_name")
        or ui.get("service_class_code")
        or None
    )


# ================== 6. قاعدة البيانات (SQLite WAL + دعم refresh_token) ==================
def get_db_connection() -> sqlite3.Connection:
    base_dir = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or os.path.dirname(os.path.abspath(__file__))
    os.makedirs(base_dir, exist_ok=True)
    db_path = os.path.join(base_dir, "database.db")
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    except Exception:
        pass
    return conn


def init_db() -> None:
    with get_db_connection() as conn:
        c = conn.cursor()
        c.execute(
            """CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                phone TEXT,
                access_token TEXT,
                token_expiry TEXT,
                account_name TEXT DEFAULT '',
                refresh_token TEXT DEFAULT '',
                refresh_expiry TEXT DEFAULT '',
                auth_client TEXT DEFAULT 'AnaVF'
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS saved_numbers (
                telegram_id INTEGER,
                number TEXT,
                account_name TEXT DEFAULT '',
                PRIMARY KEY (telegram_id, number)
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS saved_tokens (
                user_id INTEGER,
                number TEXT,
                token TEXT,
                expiry TIMESTAMP,
                refresh_token TEXT DEFAULT '',
                refresh_expiry TEXT DEFAULT '',
                auth_client TEXT DEFAULT 'AnaVF',
                PRIMARY KEY (user_id, number)
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS saved_passwords (
                telegram_id INTEGER,
                number TEXT,
                password_encrypted TEXT,
                expiry TIMESTAMP,
                PRIMARY KEY (telegram_id, number)
            )"""
        )
        c.execute("CREATE TABLE IF NOT EXISTS banned_users (telegram_id INTEGER PRIMARY KEY)")
        c.execute(
            "CREATE TABLE IF NOT EXISTS user_activity (telegram_id INTEGER PRIMARY KEY, first_seen TIMESTAMP, last_seen TIMESTAMP)"
        )
        c.execute("CREATE TABLE IF NOT EXISTS admins (telegram_id INTEGER PRIMARY KEY)")
        c.execute("CREATE TABLE IF NOT EXISTS subscriptions (telegram_id INTEGER PRIMARY KEY, expiry TIMESTAMP)")
        c.execute("CREATE TABLE IF NOT EXISTS bot_config (key TEXT PRIMARY KEY, value TEXT)")
        c.execute(
            """CREATE TABLE IF NOT EXISTS scheduled_discounts (
                telegram_id INTEGER,
                phone TEXT,
                offer_json TEXT,
                scheduled_time TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT,
                PRIMARY KEY (telegram_id, phone)
            )"""
        )
        # ترقية آمنة لقاعدة البيانات القديمة دون فقدان بيانات
        for alter_sql in (
            "ALTER TABLE users ADD COLUMN account_name TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN refresh_token TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN refresh_expiry TEXT DEFAULT ''",
            "ALTER TABLE users ADD COLUMN auth_client TEXT DEFAULT 'AnaVF'",
            "ALTER TABLE saved_numbers ADD COLUMN account_name TEXT DEFAULT ''",
            "ALTER TABLE saved_tokens ADD COLUMN refresh_token TEXT DEFAULT ''",
            "ALTER TABLE saved_tokens ADD COLUMN refresh_expiry TEXT DEFAULT ''",
            "ALTER TABLE saved_tokens ADD COLUMN auth_client TEXT DEFAULT 'AnaVF'",
        ):
            try:
                c.execute(alter_sql)
            except Exception:
                pass

        c.execute("INSERT OR IGNORE INTO admins (telegram_id) VALUES (?)", (ADMIN_ID,))
        c.execute("INSERT OR IGNORE INTO bot_config (key, value) VALUES ('free_mode', '1')")
        conn.commit()


init_db()


def encrypt_password(password: str) -> str:
    return base64.b64encode(password.encode()).decode()


def decrypt_password(encrypted: str) -> str:
    return base64.b64decode(encrypted.encode()).decode()


def save_password(user_id: int, number: str, password: str, expiry_hours: int = PASSWORD_SAVE_HOURS) -> None:
    with get_db_connection() as conn:
        expiry = now_cairo() + timedelta(hours=expiry_hours)
        conn.execute(
            "INSERT OR REPLACE INTO saved_passwords (telegram_id, number, password_encrypted, expiry) VALUES (?, ?, ?, ?)",
            (user_id, number, encrypt_password(password), expiry.isoformat()),
        )
        conn.commit()


def get_saved_password(user_id: int, number: str) -> Optional[str]:
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT password_encrypted, expiry FROM saved_passwords WHERE telegram_id = ? AND number = ?",
            (user_id, number),
        ).fetchone()
    if row:
        encrypted, expiry_str = row
        try:
            if datetime.fromisoformat(expiry_str) > now_cairo():
                return decrypt_password(encrypted)
        except Exception:
            delete_saved_password(user_id, number)
    return None


def delete_saved_password(user_id: int, number: str) -> None:
    with get_db_connection() as conn:
        conn.execute("DELETE FROM saved_passwords WHERE telegram_id = ? AND number = ?", (user_id, number))
        conn.commit()


def save_number(telegram_id: int, number: str, account_name: str = "") -> None:
    clean_name = (account_name or "").strip()
    with get_db_connection() as conn:
        if clean_name and clean_name not in GENERIC_ACCOUNT_NAMES:
            conn.execute(
                "INSERT OR REPLACE INTO saved_numbers (telegram_id, number, account_name) VALUES (?, ?, ?)",
                (telegram_id, number, clean_name),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO saved_numbers (telegram_id, number, account_name) VALUES (?, ?, '')",
                (telegram_id, number),
            )
        conn.commit()


def get_saved_numbers(telegram_id: int) -> List[str]:
    with get_db_connection() as conn:
        rows = conn.execute("SELECT number FROM saved_numbers WHERE telegram_id = ?", (telegram_id,)).fetchall()
    return [r[0] for r in rows]


def get_saved_account_name(telegram_id: int, number: str) -> str:
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT account_name FROM saved_numbers WHERE telegram_id = ? AND number = ?",
            (telegram_id, number),
        ).fetchone()
    return row[0] if row and row[0] else ""


def delete_saved_number(telegram_id: int, number: str) -> None:
    with get_db_connection() as conn:
        conn.execute("DELETE FROM saved_numbers WHERE telegram_id = ? AND number = ?", (telegram_id, number))
        conn.execute("DELETE FROM saved_tokens WHERE user_id = ? AND number = ?", (telegram_id, number))
        conn.commit()
    delete_saved_password(telegram_id, number)
    QUICK_DASH_CACHE.pop(number, None)


def _resolve_refresh_fields(
    user_id: int,
    number: str,
    refresh_token: str = "",
    refresh_expiry: Optional[datetime] = None,
    auth_client: str = "",
) -> Tuple[str, Optional[datetime], str]:
    """
    يحافظ على بيانات الـ Refresh Token المخزنة (وكذلك auth_client) عند تحديث التوكن
    بدون تمرير قيم جديدة، لمنع مسحها بالخطأ أثناء تبديل الحسابات أو تحديث الاسم.
    """
    cached = REFRESH_TOKEN_CACHE.get(number, {}) or {}
    existing = get_token_record(user_id, number) or {}
    r_tok = refresh_token or cached.get("refresh_token") or existing.get("refresh_token") or ""
    if not r_tok:
        return "", refresh_expiry, auth_client or cached.get("auth_client") or existing.get("auth_client") or VF_APP_CLIENT_ID

    if refresh_expiry is None:
        if r_tok == cached.get("refresh_token"):
            refresh_expiry = cached.get("refresh_expiry")
        if refresh_expiry is None and r_tok == existing.get("refresh_token"):
            refresh_expiry = existing.get("refresh_expiry")

    if not auth_client:
        if r_tok == cached.get("refresh_token"):
            auth_client = cached.get("auth_client") or ""
        if not auth_client and r_tok == existing.get("refresh_token"):
            auth_client = existing.get("auth_client") or ""
        auth_client = auth_client or VF_APP_CLIENT_ID
    return r_tok, refresh_expiry, auth_client


def save_token(
    user_id: int,
    number: str,
    token: str,
    expiry: datetime,
    refresh_token: str = "",
    refresh_expiry: Optional[datetime] = None,
    auth_client: str = "",
) -> None:
    r_tok, r_exp, client = _resolve_refresh_fields(
        user_id, number, refresh_token, refresh_expiry, auth_client
    )
    r_exp_str = r_exp.isoformat() if isinstance(r_exp, datetime) else ""
    with get_db_connection() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO saved_tokens
               (user_id, number, token, expiry, refresh_token, refresh_expiry, auth_client)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (user_id, number, token, expiry.isoformat(), r_tok, r_exp_str, client),
        )
        conn.commit()


def get_token_record(user_id: int, number: str) -> Optional[Dict[str, Any]]:
    with get_db_connection() as conn:
        row = conn.execute(
            """SELECT token, expiry, refresh_token, refresh_expiry, auth_client
               FROM saved_tokens WHERE user_id = ? AND number = ?""",
            (user_id, number),
        ).fetchone()
    if not row:
        return None
    token, exp_str, r_tok, r_exp_str, client = row
    exp_dt = None
    r_exp_dt = None
    try:
        exp_dt = datetime.fromisoformat(exp_str)
    except Exception:
        pass
    if r_exp_str:
        try:
            r_exp_dt = datetime.fromisoformat(r_exp_str)
        except Exception:
            pass
    return {
        "token": token,
        "expiry": exp_dt,
        "refresh_token": r_tok or "",
        "refresh_expiry": r_exp_dt,
        "auth_client": client or "AnaVF",
    }


def get_valid_token(user_id: int, number: str) -> Optional[str]:
    rec = get_token_record(user_id, number)
    if rec and rec["expiry"] and rec["expiry"] > now_cairo():
        return rec["token"]
    return None


def has_saved_account_credentials(user_id: int, number: str) -> bool:
    """هل يوجد لهذا الرقم أي وسيلة دخول تلقائي محفوظة؟ (باسورد / توكن صالح / Refresh صالح)"""
    if get_saved_password(user_id, number):
        return True
    rec = get_token_record(user_id, number)
    if not rec:
        return False
    now = now_cairo()
    if rec.get("token") and rec.get("expiry") and rec["expiry"] > now:
        return True
    if rec.get("refresh_token") and (rec.get("refresh_expiry") is None or rec["refresh_expiry"] > now):
        return True
    return False


def save_account_credentials(
    user_id: int,
    phone: str,
    token: str,
    expiry: datetime,
    password: Optional[str] = None,
    account_name: str = "",
    make_active: bool = False,
) -> None:
    """
    الحفظ الموحد للحساب في قاعدة البيانات:
    - التوكن + الـ Refresh Token + auth_client في saved_tokens
    - كلمة المرور (اختياري) في saved_passwords
    - الرقم + اسم الحساب في saved_numbers
    - ولو make_active=True يتم تحديث جلسة المستخدم النشطة في users أيضاً.
    """
    clean_tok = _clean_bearer(token)
    if password:
        save_password(user_id, phone, password, PASSWORD_SAVE_HOURS)
    if make_active:
        save_user(user_id, phone, clean_tok, expiry, account_name or "")
        return
    save_token(user_id, phone, clean_tok, expiry)
    clean_name = (account_name or "").strip()
    if not clean_name or clean_name in GENERIC_ACCOUNT_NAMES:
        jwt_name = extract_name_from_jwt(clean_tok, "")
        if jwt_name and jwt_name not in GENERIC_ACCOUNT_NAMES:
            clean_name = jwt_name
        else:
            clean_name = get_saved_account_name(user_id, phone)
    save_number(user_id, phone, clean_name)


def save_user(
    telegram_id: int,
    phone: str,
    token: str,
    expiry: datetime,
    account_name: str = "",
    refresh_token: str = "",
    refresh_expiry: Optional[datetime] = None,
    auth_client: str = "",
) -> None:
    clean_name = (account_name or "").strip()
    if clean_name in GENERIC_ACCOUNT_NAMES:
        jwt_name = extract_name_from_jwt(token, "")
        if jwt_name and jwt_name not in GENERIC_ACCOUNT_NAMES:
            clean_name = jwt_name
        else:
            saved_name = get_saved_account_name(telegram_id, phone)
            clean_name = saved_name if saved_name and saved_name not in GENERIC_ACCOUNT_NAMES else "صديقي"

    cached = REFRESH_TOKEN_CACHE.get(phone, {})
    r_tok = refresh_token or cached.get("refresh_token", "")
    r_exp = refresh_expiry or cached.get("refresh_expiry")
    client = auth_client or cached.get("auth_client", "")
    r_tok, r_exp, client = _resolve_refresh_fields(telegram_id, phone, r_tok, r_exp, client)
    r_exp_str = r_exp.isoformat() if isinstance(r_exp, datetime) else ""

    with get_db_connection() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO users
               (telegram_id, phone, access_token, token_expiry, account_name, refresh_token, refresh_expiry, auth_client)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (telegram_id, phone, token, expiry.isoformat(), clean_name, r_tok, r_exp_str, client),
        )
        conn.commit()
    save_token(telegram_id, phone, token, expiry, r_tok, r_exp, client)
    save_number(telegram_id, phone, clean_name)


def get_user(telegram_id: int) -> Optional[Dict[str, Any]]:
    with get_db_connection() as conn:
        row = conn.execute(
            """SELECT phone, access_token, token_expiry, account_name,
                      refresh_token, refresh_expiry, auth_client
               FROM users WHERE telegram_id = ?""",
            (telegram_id,),
        ).fetchone()
    if not row:
        return None
    phone, token, expiry_str, acc_name, r_tok, r_exp_str, client = row
    clean_name = (acc_name or "").strip()
    if clean_name in GENERIC_ACCOUNT_NAMES:
        jwt_name = extract_name_from_jwt(token or "", "")
        if jwt_name and jwt_name not in GENERIC_ACCOUNT_NAMES:
            clean_name = jwt_name
    r_exp = None
    if r_exp_str:
        try:
            r_exp = datetime.fromisoformat(r_exp_str)
        except Exception:
            pass
    return {
        "phone": phone,
        "access_token": token,
        "token_expiry": datetime.fromisoformat(expiry_str),
        "account_name": clean_name or "صديقي",
        "refresh_token": r_tok or "",
        "refresh_expiry": r_exp,
        "auth_client": client or "AnaVF",
    }


def delete_user(telegram_id: int) -> None:
    with get_db_connection() as conn:
        conn.execute("DELETE FROM users WHERE telegram_id = ?", (telegram_id,))
        conn.commit()


# ================== 7. دوال الأدمن والاشتراكات والحظر والإحصائيات ==================
def is_admin(user_id: int) -> bool:
    with get_db_connection() as conn:
        return conn.execute("SELECT 1 FROM admins WHERE telegram_id = ?", (user_id,)).fetchone() is not None


def add_admin(user_id: int) -> bool:
    if is_admin(user_id):
        return False
    with get_db_connection() as conn:
        conn.execute("INSERT INTO admins (telegram_id) VALUES (?)", (user_id,))
        conn.commit()
    return True


def remove_admin(user_id: int) -> bool:
    if user_id == ADMIN_ID:
        return False
    with get_db_connection() as conn:
        cur = conn.execute("DELETE FROM admins WHERE telegram_id = ?", (user_id,))
        conn.commit()
        return cur.rowcount > 0


def list_admins() -> List[int]:
    with get_db_connection() as conn:
        return [r[0] for r in conn.execute("SELECT telegram_id FROM admins").fetchall()]


def is_free_mode() -> bool:
    with get_db_connection() as conn:
        row = conn.execute("SELECT value FROM bot_config WHERE key = 'free_mode'").fetchone()
    return row is not None and row[0] == "1"


def set_free_mode(enabled: bool) -> None:
    with get_db_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('free_mode', ?)", ("1" if enabled else "0",))
        conn.commit()


def get_subscription_expiry(user_id: int) -> Optional[datetime]:
    with get_db_connection() as conn:
        row = conn.execute("SELECT expiry FROM subscriptions WHERE telegram_id = ?", (user_id,)).fetchone()
    return datetime.fromisoformat(row[0]) if row else None


def is_subscription_active(user_id: int) -> bool:
    expiry = get_subscription_expiry(user_id)
    return expiry is not None and expiry > now_cairo()


def add_subscription(user_id: int, days: int) -> datetime:
    new_expiry = now_cairo() + timedelta(days=days)
    with get_db_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO subscriptions (telegram_id, expiry) VALUES (?, ?)", (user_id, new_expiry.isoformat()))
        conn.commit()
    return new_expiry


def remove_subscription(user_id: int) -> bool:
    with get_db_connection() as conn:
        cur = conn.execute("DELETE FROM subscriptions WHERE telegram_id = ?", (user_id,))
        conn.commit()
        return cur.rowcount > 0


def list_active_subscriptions() -> List[Tuple[int, datetime]]:
    with get_db_connection() as conn:
        rows = conn.execute("SELECT telegram_id, expiry FROM subscriptions WHERE expiry > ?", (now_cairo().isoformat(),)).fetchall()
    return [(r[0], datetime.fromisoformat(r[1])) for r in rows]


def is_user_banned(telegram_id: int) -> bool:
    with get_db_connection() as conn:
        return conn.execute("SELECT 1 FROM banned_users WHERE telegram_id = ?", (telegram_id,)).fetchone() is not None


def ban_user(telegram_id: int) -> None:
    with get_db_connection() as conn:
        conn.execute("INSERT OR IGNORE INTO banned_users (telegram_id) VALUES (?)", (telegram_id,))
        conn.commit()


def unban_user(telegram_id: int) -> None:
    with get_db_connection() as conn:
        conn.execute("DELETE FROM banned_users WHERE telegram_id = ?", (telegram_id,))
        conn.commit()


def record_user_activity(telegram_id: int) -> None:
    now = now_cairo()
    with get_db_connection() as conn:
        conn.execute("INSERT OR IGNORE INTO user_activity (telegram_id, first_seen, last_seen) VALUES (?, ?, ?)", (telegram_id, now, now))
        conn.execute("UPDATE user_activity SET last_seen = ? WHERE telegram_id = ?", (now, telegram_id))
        conn.commit()


def get_all_users() -> List[Tuple[int, datetime, datetime]]:
    with get_db_connection() as conn:
        rows = conn.execute("SELECT telegram_id, first_seen, last_seen FROM user_activity ORDER BY last_seen DESC").fetchall()
    return [
        (uid, datetime.fromisoformat(f) if isinstance(f, str) else f, datetime.fromisoformat(l) if isinstance(l, str) else l)
        for uid, f, l in rows
    ]


def get_stats() -> Dict[str, int]:
    with get_db_connection() as conn:
        return {
            "total_users": conn.execute("SELECT COUNT(*) FROM user_activity").fetchone()[0],
            "active_sessions": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "saved_numbers": conn.execute("SELECT COUNT(*) FROM saved_numbers").fetchone()[0],
            "banned_count": conn.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0],
            "active_subs": conn.execute("SELECT COUNT(*) FROM subscriptions WHERE expiry > ?", (now_cairo().isoformat(),)).fetchone()[0],
            "scheduled_cnt": conn.execute("SELECT COUNT(*) FROM scheduled_discounts WHERE status = 'pending'").fetchone()[0],
        }


async def require_subscription_or_free(
    update: Update, context: ContextTypes.DEFAULT_TYPE, is_callback: bool = False, query=None
) -> bool:
    user_id = query.from_user.id if is_callback and query else update.effective_user.id
    if is_admin(user_id) or is_free_mode() or is_subscription_active(user_id):
        return True
    text = (
        "🔒 **هذا البوت يعمل بنظام الاشتراك.**\n\n"
        "لم يعد لديك اشتراك نشط.\n"
        "يرجى التواصل مع الأدمن للحصول على اشتراك.\n"
        "📞 تواصل مع المالك: @Q9_TV"
    )
    try:
        if is_callback and query:
            await query.edit_message_text(text, parse_mode="Markdown")
        else:
            await update.message.reply_text(text, parse_mode="Markdown")
    except Exception:
        pass
    return False
# ================== 8. الهيدرز ومحرك الدخول المزدوج (App + Web PKCE) ==================
VF_APP_TOKEN_URL = "https://mobile.vodafone.com.eg/auth/realms/vf-realm/protocol/openid-connect/token"
VF_WEB_AUTH_URL = "https://web.vodafone.com.eg/auth/realms/vf-realm/protocol/openid-connect/auth"
VF_WEB_TOKEN_URL = "https://web.vodafone.com.eg/auth/realms/vf-realm/protocol/openid-connect/token"
VF_WEB_REDIRECT_URI = "https://web.vodafone.com.eg/spa/myHome"
VF_APP_CLIENT_ID = "AnaVF"
VF_APP_CLIENT_SECRET = "dca0pbLUWXVhXR266Gw1iT5rqwvvJQoN"
CHROME_MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36"
)


def build_base_headers(additional: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    msisdn = additional.get("msisdn") if additional else None
    fp = get_sticky_fingerprint(msisdn)
    headers = {
        "User-Agent": "okhttp/4.12.0",
        "Connection": "Keep-Alive",
        "Accept": "application/json",
        "device-id": fp["device_id"],
        "x-agent-operatingsystem": fp["os_version"],
        "clientId": "AnaVodafoneAndroid",
        "x-agent-device": fp["device_model"],
        "x-agent-version": fp["app_ver"],
        "x-agent-build": fp["build_num"],
        "Accept-Language": "ar",
        "Content-Type": "application/json; charset=UTF-8",
        "digitalId": fp["digital_id"],
    }
    if additional:
        headers.update(additional)
    return headers


def build_web_headers(
    msisdn: Optional[str] = None,
    token: Optional[str] = None,
    *,
    lang: str = "EN",
    referer: str = "https://web.vodafone.com.eg/spa/flexHome",
    extra: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """هيدرات بوابة الويب المطابقة لآخر تحديث (Chrome 158)."""
    fp = get_sticky_fingerprint(msisdn)
    headers = {
        "User-Agent": CHROME_MOBILE_UA,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": lang,
        "Origin": "https://web.vodafone.com.eg",
        "Referer": referer,
        "DNT": "1",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?1",
        "sec-ch-ua-platform": '"Android"',
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "clientId": "WebsiteConsumer",
        "device-id": fp["device_id"],
        "digitalId": fp["digital_id"],
    }
    if msisdn:
        headers["msisdn"] = msisdn
    if token:
        headers["Authorization"] = f"Bearer {_clean_bearer(token)}"
    if extra:
        headers.update(extra)
    return headers


def _generate_pkce_pair() -> Tuple[str, str]:
    alphabet = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(random.choices(alphabet, k=96))
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def _cache_auth_result(phone: str, auth_res: Dict[str, Any]) -> Tuple[str, datetime]:
    now = now_cairo()
    access_token = auth_res["access_token"]
    exp_in = int(auth_res.get("expires_in", 900))
    ref_token = auth_res.get("refresh_token", "")
    ref_exp_in = int(auth_res.get("refresh_expires_in", 14400))
    client_id = auth_res.get("auth_client", VF_APP_CLIENT_ID)

    expiry = now + timedelta(seconds=max(60, exp_in - 30))
    ref_expiry = now + timedelta(seconds=max(120, ref_exp_in - 60)) if ref_token else None

    REFRESH_TOKEN_CACHE[phone] = {
        "refresh_token": ref_token,
        "refresh_expiry": ref_expiry,
        "auth_client": client_id,
    }
    return access_token, expiry


def _login_app_sync(phone: str, password: str, slot_index: int = 0) -> Dict[str, Any]:
    """الطريقة الأساسية: تسجيل الدخول بريكوست التطبيق الجديد (AnaVF)."""
    fp = get_sticky_fingerprint(f"{phone}_slot_{slot_index}" if slot_index else phone)
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Connection": "keep-alive",
        "silentLogin": "true",
        "msisdn": phone,
        "x-agent-operatingsystem": fp["os_version"],
        "clientId": "AnaVodafoneAndroid",
        "Accept-Language": "ar",
        "x-agent-device": fp["device_model"],
        "x-agent-version": fp["app_ver"],
        "x-agent-build": fp["build_num"],
        "digitalId": fp["digital_id"],
        "device-id": fp["device_id"],
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "okhttp/4.12.0",
    }
    data = {
        "grant_type": "password",
        "username": phone,
        "password": password,
        "client_secret": VF_APP_CLIENT_SECRET,
        "client_id": VF_APP_CLIENT_ID,
    }
    resp = HTTP_SESSION.post(VF_APP_TOKEN_URL, headers=headers, data=data, timeout=25, verify=False)
    if resp.status_code == 200:
        js = resp.json()
        if js.get("access_token"):
            js["auth_client"] = VF_APP_CLIENT_ID
            return js
    try:
        err_js = resp.json()
        err_desc = err_js.get("error_description") or err_js.get("error") or ""
    except Exception:
        err_desc = ""
    raise RuntimeError(f"APP_LOGIN_FAIL:{resp.status_code}:{err_desc}")


def _login_web_sync(phone: str, password: str) -> Dict[str, Any]:
    """الطريقة البديلة: تسجيل الدخول عبر المتصفح (website + PKCE S256)."""
    sess = create_turbo_session()
    verifier, challenge = _generate_pkce_pair()
    state = "".join(random.choices("0123456789abcdef", k=32))
    nonce = "".join(random.choices("0123456789abcdef", k=32))

    nav_headers = {
        "User-Agent": CHROME_MOBILE_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en,ar;q=0.9,en-US;q=0.8",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?1",
        "sec-ch-ua-platform": '"Android"',
        "DNT": "1",
    }

    auth_params = {
        "client_id": "website",
        "redirect_uri": VF_WEB_REDIRECT_URI,
        "state": state,
        "response_mode": "query",
        "response_type": "code",
        "scope": "openid",
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    r1 = sess.get(VF_WEB_AUTH_URL, params=auth_params, headers=nav_headers, timeout=25, verify=False)
    if r1.status_code != 200:
        raise RuntimeError(f"WEB_AUTH_PAGE_FAIL:{r1.status_code}")

    action_match = re.search(r'<form[^>]+action="([^"]+)"', r1.text, re.IGNORECASE)
    if not action_match:
        raise RuntimeError("WEB_FORM_ACTION_NOT_FOUND")
    post_url = urljoin(r1.url, html.unescape(action_match.group(1)))

    form_headers = dict(nav_headers)
    form_headers.update({
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://web.vodafone.com.eg",
        "Referer": r1.url,
    })
    r2 = sess.post(
        post_url,
        data={"username": phone, "password": password, "credentialId": ""},
        headers=form_headers,
        allow_redirects=False,
        timeout=25,
        verify=False,
    )

    code = None
    redirect_url = r2.headers.get("Location", "")
    hops = 0
    while redirect_url and hops < 5:
        qs = parse_qs(urlparse(redirect_url).query)
        if "code" in qs and qs["code"]:
            code = qs["code"][0]
            break
        r_next = sess.get(
            urljoin(post_url, redirect_url),
            headers=nav_headers,
            allow_redirects=False,
            timeout=20,
            verify=False,
        )
        redirect_url = r_next.headers.get("Location", "")
        hops += 1

    if not code:
        raise RuntimeError(f"WEB_LOGIN_NO_CODE:{r2.status_code}")

    token_headers = {
        "User-Agent": CHROME_MOBILE_UA,
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://web.vodafone.com.eg",
        "Referer": VF_WEB_REDIRECT_URI,
        "Accept-Language": "en,ar;q=0.9,en-US;q=0.8",
        "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
        "sec-ch-ua-mobile": "?1",
        "sec-ch-ua-platform": '"Android"',
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "DNT": "1",
    }
    token_data = {
        "code": code,
        "grant_type": "authorization_code",
        "client_id": "website",
        "redirect_uri": VF_WEB_REDIRECT_URI,
        "code_verifier": verifier,
    }
    r3 = sess.post(VF_WEB_TOKEN_URL, headers=token_headers, data=token_data, timeout=25, verify=False)
    if r3.status_code == 200:
        js = r3.json()
        if js.get("access_token"):
            js["auth_client"] = "website"
            return js
    raise RuntimeError(f"WEB_TOKEN_EXCHANGE_FAIL:{r3.status_code}")


def _refresh_token_sync(phone: str, refresh_token: str, auth_client: str = VF_APP_CLIENT_ID) -> Dict[str, Any]:
    """تجديد التوكن تلقائياً باستخدام refresh_token بدون إعادة تسجيل دخول."""
    if not refresh_token:
        raise RuntimeError("EMPTY_REFRESH_TOKEN")

    if auth_client == "website":
        headers = build_web_headers(
            phone,
            lang="en,ar;q=0.9",
            referer=VF_WEB_REDIRECT_URI,
            extra={"Content-Type": "application/x-www-form-urlencoded", "Accept": "*/*"},
        )
        data = {
            "grant_type": "refresh_token",
            "client_id": "website",
            "refresh_token": refresh_token,
        }
        resp = WEB_HTTP_SESSION.post(VF_WEB_TOKEN_URL, headers=headers, data=data, timeout=20, verify=False)
    else:
        fp = get_sticky_fingerprint(phone)
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Connection": "keep-alive",
            "msisdn": phone,
            "x-agent-operatingsystem": fp["os_version"],
            "clientId": "AnaVodafoneAndroid",
            "Accept-Language": "ar",
            "x-agent-device": fp["device_model"],
            "x-agent-version": fp["app_ver"],
            "x-agent-build": fp["build_num"],
            "digitalId": fp["digital_id"],
            "device-id": fp["device_id"],
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "okhttp/4.12.0",
        }
        data = {
            "grant_type": "refresh_token",
            "client_id": VF_APP_CLIENT_ID,
            "client_secret": VF_APP_CLIENT_SECRET,
            "refresh_token": refresh_token,
        }
        resp = HTTP_SESSION.post(VF_APP_TOKEN_URL, headers=headers, data=data, timeout=20, verify=False)

    if resp.status_code == 200:
        js = resp.json()
        if js.get("access_token"):
            js["auth_client"] = auth_client
            return js
    raise RuntimeError(f"REFRESH_FAIL:{auth_client}:{resp.status_code}")


async def refresh_vodafone_token(
    phone: str, refresh_token: str, auth_client: str = VF_APP_CLIENT_ID
) -> Tuple[str, datetime]:
    js = await asyncio.to_thread(_refresh_token_sync, phone, refresh_token, auth_client)
    return _cache_auth_result(phone, js)


async def login_vodafone(phone: str, password: str) -> Tuple[str, datetime]:
    """تسجيل دخول هجين: يجرب الأبلكيشن أولاً، ولو فشل ينتقل أوتوماتيك للمتصفح."""
    def _hybrid_sync():
        try:
            return _login_app_sync(phone, password)
        except Exception as app_err:
            err_text = str(app_err)
            logger.warning(f"App login failed for {phone} ({err_text}), falling back to Web login...")
            try:
                return _login_web_sync(phone, password)
            except Exception as web_err:
                logger.error(f"Web fallback login failed for {phone}: {web_err}")
                if "invalid_grant" in err_text.lower() or ":401:" in err_text:
                    raise Exception("رقم الهاتف أو كلمة المرور غير صحيحة")
                raise Exception("فشل تسجيل الدخول من التطبيق والمتصفح، حاول مرة أخرى بعد لحظات")

    auth_js = await asyncio.to_thread(_hybrid_sync)
    return _cache_auth_result(phone, auth_js)


async def get_or_refresh_phone_token(user_id: int, phone: str) -> Optional[Tuple[str, datetime]]:
    """
    دالة مركزية ذكية للتبديل السلس بين الحسابات:
    1) تستخدم التوكن الصالح إن وجد.
    2) لو منتهي، تجدده بالـ refresh_token المحفوظ للرقم.
    3) لو الـ refresh منتهي، تسجل دخول هجين تلقائي بكلمة المرور المحفوظة.
    """
    now = now_cairo()
    rec = get_token_record(user_id, phone)

    if rec and rec["token"] and rec["expiry"] and rec["expiry"] > (now + timedelta(seconds=60)):
        save_number(user_id, phone, get_saved_account_name(user_id, phone))
        return rec["token"], rec["expiry"]

    if rec and rec["refresh_token"]:
        r_exp = rec["refresh_expiry"]
        if r_exp is None or now < r_exp:
            try:
                tok, exp = await refresh_vodafone_token(phone, rec["refresh_token"], rec["auth_client"])
                save_token(user_id, phone, tok, exp)
                save_number(user_id, phone, get_saved_account_name(user_id, phone))
                return tok, exp
            except Exception as e:
                log_action(user_id, "SAVED_NUM_REFRESH_FAIL", f"{phone}: {e}")

    saved_pass = get_saved_password(user_id, phone)
    if saved_pass:
        try:
            tok, exp = await login_vodafone(phone, saved_pass)
            save_token(user_id, phone, tok, exp)
            save_number(user_id, phone, get_saved_account_name(user_id, phone))
            return tok, exp
        except Exception as e:
            log_action(user_id, "SAVED_NUM_RELOGIN_FAIL", f"{phone}: {e}")

    return None


async def try_auto_login_saved_account(user_id: int, phone: str) -> Optional[Tuple[str, datetime, str]]:
    """
    يدخل تلقائياً لأي رقم محفوظ في قاعدة البيانات بدون طلب كلمة مرور:
    (توكن صالح -> Refresh Token -> كلمة مرور محفوظة).
    يرجع (التوكن، الانتهاء، اسم الحساب) أو None لو مفيش وسيلة دخول صالحة.
    """
    if not has_saved_account_credentials(user_id, phone):
        return None
    resolved = await get_or_refresh_phone_token(user_id, phone)
    if not resolved:
        return None
    token, exp = resolved
    acc_name = get_saved_account_name(user_id, phone)
    if not acc_name or acc_name in GENERIC_ACCOUNT_NAMES:
        jwt_name = extract_name_from_jwt(token, "")
        if jwt_name and jwt_name not in GENERIC_ACCOUNT_NAMES:
            acc_name = jwt_name
    return token, exp, acc_name or ""


# ================== 9. دوال API فودافون (البروفايل، الرصيد، العيلة، الاستهلاك) ==================
async def get_line_info(token: str, msisdn: str) -> Dict[str, Any]:
    jwt_info = extract_jwt_userinfo(token)
    query = f"?@type=userProfile&$.resources[?(@resourceType=='MSISDN')].IDs[0].value={msisdn}"

    def _sync_fetch():
        mob_headers = build_base_headers({
            "Authorization": f"Bearer {_clean_bearer(token)}",
            "msisdn": msisdn,
            "api-version": "v2",
        })
        try:
            r_mob = HTTP_SESSION.get(
                f"https://mobile.vodafone.com.eg/services/dxl/sam/serviceAccountManagement/v1/serviceAccount{query}",
                headers=mob_headers,
                timeout=15,
                verify=False,
            )
            if r_mob.status_code == 200:
                d = r_mob.json()
                if isinstance(d, list) and d:
                    return d
        except Exception:
            pass

        web_headers = build_web_headers(msisdn, token, lang="EN", referer="https://web.vodafone.com.eg/spa/profile")
        try:
            r_web = WEB_HTTP_SESSION.get(
                f"https://web.vodafone.com.eg/services/dxl/sam/serviceAccountManagement/v1/serviceAccount{query}",
                headers=web_headers,
                timeout=15,
                verify=False,
            )
            if r_web.status_code == 200:
                d = r_web.json()
                if isinstance(d, list) and d:
                    return d
        except Exception:
            pass
        return None

    data = await asyncio.to_thread(_sync_fetch)
    if not data:
        if jwt_info.get("full_name") or jwt_info.get("customer_id"):
            return {
                "success": True,
                "full_name": jwt_info.get("full_name", ""),
                "msisdn": msisdn,
                "customer_id": jwt_info.get("customer_id", ""),
            }
        return {"success": False}

    user_info = data[0] if isinstance(data[0], dict) else {}
    contacts = user_info.get("contact") if isinstance(user_info.get("contact"), list) else []
    contact = contacts[0] if contacts and isinstance(contacts[0], dict) else {}

    first = _safe_str(contact.get("contactFirstName"))
    last = _safe_str(contact.get("contactLastName"))
    profile_name = f"{first} {last}".strip()
    jwt_name = jwt_info.get("full_name", "")
    full_name = jwt_name if len(jwt_name) >= len(profile_name) else (profile_name or jwt_name)

    return {
        "success": True,
        "full_name": full_name,
        "msisdn": msisdn,
        "customer_id": jwt_info.get("customer_id", ""),
    }


async def fetch_vodafone_customer_name(token: str, phone: str, fallback_name: str = "صديقي") -> str:
    jwt_name = extract_name_from_jwt(token, "")
    if jwt_name and jwt_name not in GENERIC_ACCOUNT_NAMES:
        return jwt_name
    info = await get_line_info(token, phone)
    if info and info.get("success") and (info.get("full_name") or "").strip():
        cand = str(info["full_name"]).strip()
        if cand and not cand.isdigit() and not cand.startswith(("01", "201")):
            return cand
    return fallback_name.strip() if fallback_name and fallback_name.strip() else "صديقي"


async def get_quick_account_snapshot(token: str, phone: str, force: bool = False) -> Dict[str, Any]:
    now = now_cairo()
    cached = QUICK_DASH_CACHE.get(phone)
    if cached and not force and (now - cached[0]).total_seconds() < QUICK_DASH_TTL_SECONDS:
        return cached[1]

    jwt_info = extract_jwt_userinfo(token)
    system_name = translate_system(extract_tariff_from_jwt(token))

    def _sync_balance() -> Optional[float]:
        params = {"bucket.product.publicIdentifier": phone, "@type": "aggregated"}
        web_headers = build_web_headers(phone, token, lang="EN", referer="https://web.vodafone.com.eg/spa/flexHome")
        data = None
        try:
            r = WEB_HTTP_SESSION.get(
                "https://web.vodafone.com.eg/services/dxl/usage/usageConsumptionReport",
                params=params,
                headers=web_headers,
                timeout=12,
                verify=False,
            )
            if r.status_code == 200:
                d = r.json()
                if isinstance(d, list):
                    data = d
        except Exception:
            pass

        if data is None:
            mob_headers = build_base_headers({
                "Authorization": f"Bearer {_clean_bearer(token)}",
                "msisdn": phone,
                "api-host": "usageConsumptionHost",
                "useCase": "aggregated",
                "api-version": "v2",
            })
            try:
                r2 = HTTP_SESSION.get(
                    "https://mobile.vodafone.com.eg/services/dxl/usage/usageConsumptionReport",
                    params=params,
                    headers=mob_headers,
                    timeout=12,
                    verify=False,
                )
                if r2.status_code == 200:
                    d2 = r2.json()
                    if isinstance(d2, list):
                        data = d2
            except Exception:
                pass

        if not isinstance(data, list):
            return None

        for section in data:
            if not isinstance(section, dict) or str(section.get("@type") or "") != "Tariff":
                continue
            for bucket in section.get("bucket") or []:
                if not isinstance(bucket, dict):
                    continue
                for bb in bucket.get("bucketBalance") or []:
                    if isinstance(bb, dict) and bb.get("@type") == "Remaining":
                        amt = (bb.get("remainingValue") or {}).get("amount")
                        if isinstance(amt, (int, float)):
                            return float(amt)
        return None

    balance = await asyncio.to_thread(_sync_balance)
    snapshot = {
        "system": system_name,
        "balance": balance,
        "customer_id": jwt_info.get("customer_id") or "—",
        "contract_id": jwt_info.get("contract_id") or "—",
        "contract_status": jwt_info.get("contract_status") or "—",
    }
    QUICK_DASH_CACHE[phone] = (now, snapshot)
    return snapshot


async def get_family_members(
    access_token: str, msisdn: str, slot_id: Optional[int] = None
) -> Dict[str, List[Dict[str, Any]]]:
    fp = get_slot_fingerprint(msisdn, slot_id or 0)
    headers = build_base_headers({
        "Authorization": f"Bearer {_clean_bearer(access_token)}",
        "api-version": "v2",
        "msisdn": msisdn,
        **slot_fingerprint_headers(fp),
    })

    def sync_get():
        return HTTP_SESSION.get(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            params={"type": "Family"},
            headers=headers,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_get)
    if resp.status_code == 404:
        return {"active": [], "pending": []}
    if resp.status_code != 200:
        raise Exception(f"فشل جلب العائلة: {resp.status_code}")

    result = resp.json()
    if not result:
        return {"active": [], "pending": []}

    members = result[0].get("parts", {}).get("member", [])
    active, pending_raw = [], []
    for m in members:
        if m.get("type") == "Owner":
            continue
        phone = next((id_obj.get("value") for id_obj in m.get("id", []) if id_obj.get("schemeName") == "MSISDN"), None)
        if not phone:
            continue
        phone_local = convert_to_local(phone)
        status_code = str(m.get("status"))
        flex_value = next(
            (ch.get("value") for ch in m.get("characteristic", {}).get("characteristicsValue", []) if ch.get("characteristicName") == "flex"),
            None,
        )
        if status_code == "1":
            active.append({"phone": phone_local, "flex": flex_value})
        elif status_code == "5":
            pending_raw.append({"phone": phone_local, "flex": flex_value})

    pending_dict = defaultdict(list)
    for p in pending_raw:
        pending_dict[p["phone"]].append(p["flex"])
    return {
        "active": active,
        "pending": [{"phone": phone, "flex": flexes[0], "count": len(flexes)} for phone, flexes in pending_dict.items()],
    }


async def send_invitation(token: str, owner_msisdn: str, member_phone: str, percentage: int) -> bool:
    headers = build_base_headers({"Authorization": f"Bearer {_clean_bearer(token)}", "msisdn": owner_msisdn})
    json_data = {
        "category": [
            {"listHierarchyId": "PackageID", "value": "523"},
            {"listHierarchyId": "TemplateID", "value": "47"},
            {"listHierarchyId": "TierID", "value": "523"},
        ],
        "parts": {
            "characteristicsValue": {
                "characteristicsValue": [{"characteristicName": "quotaDist1", "type": "percentage", "value": str(percentage)}]
            },
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_msisdn}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_phone}], "type": "Member"},
            ],
        },
        "type": "SendInvitation",
    }

    def sync_post():
        return HTTP_SESSION.post(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=json_data,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_post)
    return resp.status_code in (200, 201)


async def accept_invitation(member_token: str, member_phone: str, owner_msisdn: str) -> bool:
    headers = build_base_headers({"api_id": "APP", "Authorization": f"Bearer {_clean_bearer(member_token)}", "msisdn": member_phone})
    json_data = {
        "category": [{"listHierarchyId": "TemplateID", "value": "47"}],
        "name": "FlexFamily",
        "parts": {
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_msisdn}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_phone}], "type": "Member"},
            ]
        },
        "type": "AcceptInvitation",
    }

    def sync_patch():
        return WEB_HTTP_SESSION.patch(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=json_data,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_patch)
    return resp.status_code in (200, 201)


async def update_quota(token: str, owner_msisdn: str, member_phone: str, percentage: int) -> bool:
    headers = build_base_headers({"Authorization": f"Bearer {_clean_bearer(token)}", "msisdn": owner_msisdn})
    json_data = {
        "category": [{"listHierarchyId": "TemplateID", "value": "47"}],
        "createdBy": {"value": "MobileApp"},
        "parts": {
            "characteristicsValue": {
                "characteristicsValue": [{"characteristicName": "quotaDist1", "type": "percentage", "value": str(percentage)}]
            },
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_msisdn}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_phone}], "type": "Member"},
            ],
        },
        "type": "QuotaRedistribution",
    }

    def sync_patch():
        return WEB_HTTP_SESSION.patch(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=json_data,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_patch)
    return resp.status_code in (200, 201)


async def remove_member(token: str, owner_msisdn: str, member_phone: str) -> bool:
    headers = build_base_headers({"Authorization": f"Bearer {_clean_bearer(token)}", "msisdn": owner_msisdn})
    json_data = {
        "category": [{"listHierarchyId": "TemplateID", "value": "47"}],
        "createdBy": {"value": "MobileApp"},
        "parts": {
            "characteristicsValue": {
                "characteristicsValue": [
                    {"characteristicName": "Disconnect", "value": "0"},
                    {"characteristicName": "LastMemberDeletion", "value": "1"},
                ]
            },
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_msisdn}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_phone}], "type": "Member"},
            ],
        },
        "type": "FamilyRemoveMember",
    }

    def sync_patch():
        return WEB_HTTP_SESSION.patch(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=json_data,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_patch)
    return resp.status_code in (200, 201)


async def cancel_invitation(
    token: str, owner_msisdn: str, member_phone: str, slot_id: Optional[int] = None
) -> bool:
    extra_headers: Dict[str, str] = {"Authorization": f"Bearer {_clean_bearer(token)}", "msisdn": owner_msisdn}
    if slot_id is not None:
        extra_headers.update(slot_fingerprint_headers(get_slot_fingerprint(owner_msisdn, slot_id)))
    headers = build_base_headers(extra_headers)
    json_data = {
        "category": [{"listHierarchyId": "TemplateID", "value": "0"}],
        "createdBy": {"value": "MobileApp"},
        "name": "FlexFamily",
        "parts": {
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": member_phone}], "type": "Member"},
                {"id": [{"schemeName": "MSISDN", "value": owner_msisdn}], "type": "Owner"},
            ]
        },
        "type": "CancelInvitation",
    }

    def sync_patch():
        return WEB_HTTP_SESSION.patch(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=json_data,
            timeout=30,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_patch)
    return resp.status_code in (200, 201)


async def get_owner_remaining(token: str, phone: str) -> Optional[str]:
    headers = build_base_headers({
        "api-host": "usageConsumptionHost",
        "useCase": "aggregated",
        "Authorization": f"Bearer {_clean_bearer(token)}",
        "msisdn": phone,
    })

    def sync_get():
        return HTTP_SESSION.get(
            "https://mobile.vodafone.com.eg/services/dxl/usage/usageConsumptionReport",
            params={"@type": "aggregated", "bucket.product.publicIdentifier": phone},
            headers=headers,
            timeout=15,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_get)
    if resp.status_code != 200:
        return None
    try:
        def find_limit(obj):
            if isinstance(obj, dict):
                if obj.get("usageType") == "limit":
                    for bal in obj.get("bucketBalance", []):
                        if bal.get("@type") == "Remaining":
                            amount = bal.get("remainingValue", {}).get("amount")
                            units = bal.get("remainingValue", {}).get("units")
                            if amount is not None and units is not None:
                                return amount, units
                for v in obj.values():
                    res = find_limit(v)
                    if res:
                        return res
            elif isinstance(obj, list):
                for item in obj:
                    res = find_limit(item)
                    if res:
                        return res

        res = find_limit(resp.json())
        if res:
            amount, units = res
            if isinstance(amount, (int, float)) and float(amount).is_integer():
                amount = int(amount)
            return f"{amount} {units}"
        return None
    except Exception:
        return None


async def get_member_consumption_from_owner(
    owner_token: str, owner_phone: str, member_phone: str
) -> Optional[Dict[str, str]]:
    headers = build_base_headers({
        "api-host": "usageConsumptionHost",
        "useCase": "familyDetailed",
        "Authorization": f"Bearer {_clean_bearer(owner_token)}",
        "msisdn": owner_phone,
    })

    def sync_get():
        return HTTP_SESSION.get(
            "https://mobile.vodafone.com.eg/services/dxl/usage/usageConsumptionReport",
            params={"@type": "familyDetailed", "bucket.product.publicIdentifier": member_phone},
            headers=headers,
            timeout=15,
            verify=False,
        )

    resp = await asyncio.to_thread(sync_get)
    if resp.status_code != 200:
        return None
    try:
        for item in resp.json():
            if item.get("name") == "Flex_Family_Main_Bundle":
                for bucket in item.get("bucket", []):
                    if bucket.get("usageType") == "FLEX":
                        remaining = next(
                            (bal.get("remainingValue", {}) for bal in bucket.get("bucketBalance", []) if bal.get("@type") == "Remaining"),
                            None,
                        )
                        used = next(
                            (counter.get("value", {}) for counter in bucket.get("bucketCounter", []) if counter.get("@type") == "Used" and counter.get("level") == "Local"),
                            None,
                        )
                        return {
                            "remaining": f"{remaining.get('amount', 0)} {remaining.get('units', 'FLEX')}" if remaining else "غير متاح",
                            "used": f"{used.get('amount', 0)} {used.get('units', 'FLEX')}" if used else "غير متاح",
                        }
        return None
    except Exception:
        return None


# ================== 10. إدارة الرسائل، الجلسات، والشاشات الأساسية ==================
user_messages: Dict[int, List[int]] = {}
user_states: Dict[int, Dict[str, Any]] = {}


async def clear_previous_messages(update: Update, user_id: int) -> None:
    if user_id not in user_messages or not update.effective_chat:
        return
    remaining = []
    for msg_id in user_messages[user_id]:
        try:
            await update.effective_bot.delete_message(chat_id=update.effective_chat.id, message_id=msg_id)
        except Exception:
            remaining.append(msg_id)
    user_messages[user_id] = remaining


async def send_message(
    update: Update,
    user_id: int,
    text: str,
    keyboard: Optional[InlineKeyboardMarkup] = None,
    clear_before: bool = False,
    parse_mode: Optional[str] = None,
) -> None:
    if clear_before:
        await clear_previous_messages(update, user_id)
    msg = await update.effective_chat.send_message(text=text, reply_markup=keyboard, parse_mode=parse_mode)
    user_messages.setdefault(user_id, []).append(msg.message_id)


async def query_or_message(update: Update, text: str, parse_mode: Optional[str] = None) -> None:
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, parse_mode=parse_mode)
            return
        except Exception:
            pass
    if update.effective_chat:
        await update.effective_chat.send_message(text, parse_mode=parse_mode)


async def ensure_valid_session(
    update: Update, user_id: int, prompt_login: bool = True
) -> Optional[Dict[str, Any]]:
    """
    يتحقق من صلاحية الجلسة النشطة:
    1) إن كانت صالحة يُرجعها فوراً.
    2) إن اقتربت من الانتهاء يجددها بالـ refresh_token تلقائياً.
    3) إن انتهى الـ refresh يسجل دخول هجين تلقائي بكلمة المرور المحفوظة.
    """
    user = get_user(user_id)
    if not user:
        if prompt_login:
            await show_login_screen(update, user_id, None)
        return None

    now = now_cairo()
    if now < (user["token_expiry"] - timedelta(seconds=90)):
        return user

    # 1) تجديد عبر refresh_token
    ref_tok = user.get("refresh_token") or ""
    ref_exp = user.get("refresh_expiry")
    auth_client = user.get("auth_client") or VF_APP_CLIENT_ID
    if ref_tok and (ref_exp is None or now < ref_exp):
        try:
            token, expiry = await refresh_vodafone_token(user["phone"], ref_tok, auth_client)
            save_user(user_id, user["phone"], token, expiry, user.get("account_name", ""))
            return get_user(user_id)
        except Exception as e:
            log_action(user_id, "TOKEN_REFRESH_FAIL", str(e))

    # 2) تجديد بالدخول الهجين عبر كلمة المرور المحفوظة
    saved_password = get_saved_password(user_id, user["phone"])
    if saved_password:
        try:
            token, expiry = await login_vodafone(user["phone"], saved_password)
            acc_name = await fetch_vodafone_customer_name(token, user["phone"], user.get("account_name", ""))
            save_user(user_id, user["phone"], token, expiry, acc_name)
            return get_user(user_id)
        except Exception as e:
            log_action(user_id, "AUTO_SESSION_REFRESH_FAIL", str(e))

    delete_user(user_id)
    if prompt_login:
        await send_message(update, user_id, "⏰ انتهت صلاحية جلستك. برجاء تسجيل الدخول مجدداً.")
        await show_login_screen(update, user_id, None)
    return None


async def show_login_screen(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    saved_numbers = get_saved_numbers(user_id)
    if saved_numbers:
        keyboard = []
        for num in saved_numbers:
            acc_name = get_saved_account_name(user_id, num)
            label = f"{num} ({acc_name})" if acc_name and acc_name not in GENERIC_ACCOUNT_NAMES else num
            if has_saved_account_credentials(user_id, num):
                label += " 🔑"
            keyboard.append([InlineKeyboardButton(label, callback_data=f"use_num_{num}")])
        keyboard.append([InlineKeyboardButton("📞 إدخال رقم جديد", callback_data="new_manual_login")])
        await send_message(update, user_id, "📱 اختر رقمًا للتبديل السريع أو أدخل رقمًا جديدًا:", InlineKeyboardMarkup(keyboard))
    else:
        await send_message(update, user_id, "يرجى تسجيل الدخول أولاً.\nأرسل رقم هاتفك (مثال: 01012345678)")
        user_states[user_id] = {"state": "login_phone"}


async def show_main_menu(
    update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE], force_refresh: bool = False
) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    await clear_previous_messages(update, user_id)
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    if context and context.user_data.get("rocket_members") is None:
        context.user_data["rocket_members"] = []

    acc_name = (user.get("account_name") or "").strip()
    if force_refresh or acc_name in GENERIC_ACCOUNT_NAMES:
        try:
            fallback_tg = update.effective_user.first_name if update.effective_user and update.effective_user.first_name else "صديقي"
            fresh_name = await fetch_vodafone_customer_name(user["access_token"], user["phone"], fallback_tg)
            if fresh_name and fresh_name != acc_name:
                acc_name = fresh_name
                save_user(user_id, user["phone"], user["access_token"], user["token_expiry"], acc_name)
        except Exception:
            pass

    safe_name = _safe_md(acc_name or "صديقي")
    snap = await get_quick_account_snapshot(user["access_token"], user["phone"], force=force_refresh)
    system_label = _safe_md(snap.get("system") or "غير محدد")
    bal_val = snap.get("balance")
    balance_label = f"{bal_val:,.2f} جنيه" if isinstance(bal_val, (int, float)) else "غير متاح"
    auth_badge = "تطبيق 📱" if (user.get("auth_client") or VF_APP_CLIENT_ID) != "website" else "متصفح 🌐"

    keyboard = [
        [InlineKeyboardButton("🚀 تعليق دعوتين (VIP)", callback_data="sendonly_menu")],
        [InlineKeyboardButton("📅 تزويد يومين", callback_data="add_two_days"), InlineKeyboardButton("🏠 إدارة العائلة", callback_data="show_family")],
        [InlineKeyboardButton("💰 خصم فليكس", callback_data="flex_discount"), InlineKeyboardButton("🪪 بيانات الخط", callback_data="show_line_info")],
        [InlineKeyboardButton("🔄 تحويل انظمه", callback_data="packages_services"), InlineKeyboardButton("📊 نسبة الأونر", callback_data="show_owner_remaining")],
        [InlineKeyboardButton("🌐 باقات نت", callback_data="internet_packages_menu"), InlineKeyboardButton("🔄 تحديث اللوحة", callback_data="refresh_main_menu")],
        [InlineKeyboardButton("🔀 تبديل سريع / حساب آخر", callback_data="another_account"), InlineKeyboardButton("📞 أرقامي المحفوظة", callback_data="show_saved")],
    ]
    text = (
        f"👑 **أهلاً بيك يـ {safe_name} في لوحة التحكم** 👑\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 **اسم الحساب:** `{safe_name}`\n"
        f"📱 **الرقم الحالي:** `{user['phone']}`\n"
        f"🧬 **النظام:** `{system_label}`\n"
        f"💳 **الرصيد المتاح:** `{balance_label}`\n"
        f"🔐 **قناة الجلسة:** {auth_badge} (تجديد تلقائي ✅)\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "اختر الخدمة المطلوبة من الأزرار أدناه 👇🏻:"
    )
    await send_message(update, user_id, text, InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def show_line_info_screen(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return

    await query_or_message(update, "⏳ جاري جلب بيانات حساب أنا فودافون...")
    info, snap, owner_rem = await asyncio.gather(
        get_line_info(user["access_token"], user["phone"]),
        get_quick_account_snapshot(user["access_token"], user["phone"], force=True),
        get_owner_remaining(user["access_token"], user["phone"]),
        return_exceptions=True,
    )
    info = info if isinstance(info, dict) else {}
    snap = snap if isinstance(snap, dict) else {}
    owner_rem = owner_rem if isinstance(owner_rem, str) else None

    full_name = _safe_md(info.get("full_name") or user.get("account_name") or "غير محدد")
    if full_name and full_name not in GENERIC_ACCOUNT_NAMES and full_name != user.get("account_name"):
        save_user(user_id, user["phone"], user["access_token"], user["token_expiry"], full_name)

    bal_val = snap.get("balance")
    balance_label = f"{bal_val:,.2f} جنيه" if isinstance(bal_val, (int, float)) else "غير متاح"
    text = (
        "🪪 **بطاقة بيانات حساب أنا فودافون**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 **الاسم الكامل:** `{full_name}`\n"
        f"📱 **رقم الخط:** `{user['phone']}`\n"
        f"🧬 **النظام:** `{_safe_md(snap.get('system') or 'غير محدد')}`\n"
        f"💰 **الرصيد:** `{balance_label}`\n"
        f"📊 **نسبة الأونر المتبقية:** `{_safe_md(owner_rem or 'غير متاح')}`\n"
        f"🆔 **رقم العميل:** `{_safe_md(snap.get('customer_id') or '—')}`\n"
        f"📄 **رقم العقد:** `{_safe_md(snap.get('contract_id') or '—')}`\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    keyboard = [
        [InlineKeyboardButton("🔄 تحديث البيانات", callback_data="show_line_info")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ]
    await send_message(update, user_id, text, InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def show_family_screen(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    await clear_previous_messages(update, user_id)
    try:
        members = await get_family_members(user["access_token"], user["phone"])
    except Exception as e:
        await send_message(
            update,
            user_id,
            f"❌ خطأ: {str(e)}",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
        )
        return

    active, pending = members.get("active", []), members.get("pending", [])
    filtered_pending = [p for p in pending if p["phone"] not in [a["phone"] for a in active]]
    rocket_list = context.user_data.get("rocket_members", []) if context else []

    for m in active:
        keyboard = [
            [InlineKeyboardButton(f"فلكس {f}", callback_data=f"edit_{m['phone']}_{f}") for f in ["1300", "2600", "5200"] if f != m["flex"]],
            [
                InlineKeyboardButton("📅 تزويد يومين", callback_data=f"add_two_days_member_{m['phone']}"),
                InlineKeyboardButton("🗑️ حذف الفرد", callback_data=f"del_{m['phone']}"),
            ],
        ]
        await send_message(
            update,
            user_id,
            f"📞 الفرد: {m['phone']}{' 🚀' if m['phone'] in rocket_list else ''}\n✅ مفعل\n📊 النسبة: {m['flex']} فلكس\n✏️ تعديل نسبة الفرد",
            InlineKeyboardMarkup(keyboard),
        )

    for p in filtered_pending:
        keyboard = [
            [
                InlineKeyboardButton("قبول الدعوة ✅", callback_data=f"accept_{p['phone']}"),
                InlineKeyboardButton("إلغاء الدعوة ❌", callback_data=f"cancel_{p['phone']}"),
            ],
            [InlineKeyboardButton("🗑️ حذف الفرد", callback_data=f"del_{p['phone']}")],
        ]
        await send_message(
            update,
            user_id,
            f"📞 الفرد: {p['phone']}{' 🚀' if p['count'] >= 2 else ''}\n⏳ بانتظار القبول\n📊 النسبة: {p['flex']} فلكس",
            InlineKeyboardMarkup(keyboard),
        )

    bottom_controls = [
        [InlineKeyboardButton("📊 استهلاك الأعضاء", callback_data="show_consumption"), InlineKeyboardButton("🔄 تحديث", callback_data="refresh_family")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ]
    if len(active) < 2:
        invite_kb = [
            [
                InlineKeyboardButton("فلكس 5200", callback_data="invite_40"),
                InlineKeyboardButton("فلكس 2600", callback_data="invite_20"),
                InlineKeyboardButton("فلكس 1300", callback_data="invite_10"),
            ]
        ] + bottom_controls
        await send_message(update, user_id, "📝 دعوة فرد جديد: اختر نسبة من الأزرار أدناه 📞", InlineKeyboardMarkup(invite_kb))
    else:
        await send_message(update, user_id, "العائلة ممتلئة (2 أعضاء). لا يمكن إضافة المزيد.", InlineKeyboardMarkup(bottom_controls))


async def show_owner_remaining(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    await query_or_message(update, "📊 جاري جلب النسبة المتبقية...")
    try:
        rem = await get_owner_remaining(user["access_token"], user["phone"])
        text = f"📊 نسبة الأونر المتبقية:\n{rem}" if rem else "❌ لم نتمكن من جلب النسبة المتبقية."
    except Exception as e:
        text = f"❌ خطأ: {str(e)}"
    await send_message(update, user_id, text, InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]))


async def show_consumption(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    try:
        active_members = (await get_family_members(user["access_token"], user["phone"])).get("active", [])
        if not active_members:
            await send_message(
                update,
                user_id,
                "ℹ️ لا يوجد أعضاء نشطون في العائلة لعرض استهلاكهم.",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("🏠 العودة للعائلة", callback_data="show_family")],
                    [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
                ]),
            )
            return
    except Exception as e:
        await send_message(update, user_id, f"❌ خطأ: {str(e)}", InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]))
        return

    await query_or_message(update, "📊 جاري جلب استهلاك الأعضاء...")
    results = []
    for member in active_members:
        consumption = await get_member_consumption_from_owner(user["access_token"], user["phone"], member["phone"])
        if consumption:
            results.append(f"📞 {member['phone']}\n✅ المتبقي: {consumption['remaining']}\n📉 المستخدم: {consumption['used']}")
        else:
            results.append(f"📞 {member['phone']}\n❌ لم نتمكن من جلب استهلاكه حالياً.")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🏠 العودة لإدارة العائلة", callback_data="show_family")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ])
    await send_message(update, user_id, "📊 استهلاك الفليكسات للأعضاء:\n\n" + "\n\n".join(results), kb)


async def show_saved_numbers(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    numbers = get_saved_numbers(user_id)
    if not numbers:
        await send_message(
            update,
            user_id,
            "📭 لا توجد أرقام محفوظة. يمكنك إضافة رقم باستخدام /savenumber <رقم>",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
        )
        return
    current_user = get_user(user_id)
    current_phone = current_user["phone"] if current_user else ""
    keyboard = []
    for num in numbers:
        acc_name = get_saved_account_name(user_id, num)
        label = f"{num} ({acc_name})" if acc_name and acc_name not in GENERIC_ACCOUNT_NAMES else num
        if num == current_phone:
            label += " ✅"
        elif has_saved_account_credentials(user_id, num):
            label += " 🔑"
        keyboard.append([
            InlineKeyboardButton(label, callback_data=f"use_num_{num}"),
            InlineKeyboardButton("🗑 حذف", callback_data=f"del_num_{num}"),
        ])
    keyboard.append([InlineKeyboardButton("📞 إضافة رقم جديد", callback_data="new_manual_login")])
    keyboard.append([InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")])
    await send_message(
        update,
        user_id,
        "📞 أرقامي المحفوظة (✅=النشط حالياً | 🔑=تبديل فوري):\nاضغط على أي رقم للتبديل إليه فوراً:",
        InlineKeyboardMarkup(keyboard),
    )


# ================== 11. خدمة تزويد يومين ==================
async def add_two_days(
    update: Update,
    user_id: int,
    context: Optional[ContextTypes.DEFAULT_TYPE],
    target_phone: Optional[str] = None,
) -> None:
    operation_lock = get_user_operation_lock(user_id)
    if operation_lock.locked():
        await send_message(update, user_id, "⏳ فيه عملية أخرى شغالة على الحساب. استنى لحد ما تخلص.")
        return

    async with operation_lock:
        if target_phone:
            resolved = await get_or_refresh_phone_token(user_id, target_phone)
            if not resolved:
                await send_message(
                    update,
                    user_id,
                    f"🔐 لا توجد جلسة صالحة للرقم {target_phone}. سجّل الدخول للرقم واحفظه أولاً، ثم أعد المحاولة.",
                )
                return
            token, _ = resolved
            phone = target_phone
        else:
            user = await ensure_valid_session(update, user_id, prompt_login=True)
            if not user:
                return
            phone = user["phone"]
            token = user["access_token"]

        url = "https://mobile.vodafone.com.eg/services/dxl/pom/productOrder"
        headers = build_base_headers({
            "api-host": "ProductOrderingManagement",
            "useCase": "FlexACPRenewal",
            "Authorization": f"Bearer {_clean_bearer(token)}",
            "api-version": "v2",
            "msisdn": phone,
            "X-Request-ID": f"FLEX_{int(now_cairo().timestamp())}",
        })
        payload = {
            "channel": {"name": "MobileApp"},
            "orderItem": [
                {
                    "action": "insert",
                    "id": "FLEX_ROLLOVER",
                    "product": {
                        "characteristic": [
                            {"name": "PaymentMethod", "value": "ACP"},
                            {"name": "ACP", "value": "True"},
                            {"name": "SMSID", "value": "MUTE_SMS"},
                        ],
                        "encProductId": "8UaJf2TAFkQncd2YduZwRAbXrixRX0FbzsLM/WakGJhTeK0tEE5sc5f4a8TXyo9FYlvdb1bT75cEIo+D1y5rkWQUjSwKtd0EJRxzp9wIrbuKtupFTfAhNLcfTdjt7hDOMkiZSWlblb1Ne9CrZgq2/ptclZCRIlstBSrTme3YLhxCUzhbMrwOuYQoJaMg6uXx/FrIO9Dd3tgz2kTemb36IO5s7N0rSYVzyzPOoHJb5gGC69r3InrZ9JJql/vr5cS+BP33wKGpUNg9P207RLPthMUVyTZSrCnGQMQ+fXXMocCGTEwzOH/D7DRf2GCGg2OHZLL/DfL1cc0Sh6Yoc1hb",
                        "id": "Flex_2021_523",
                        "relatedParty": [{"id": phone, "name": "MSISDN", "role": "Subscriber"}],
                    },
                    "eCode": 0,
                }
            ],
            "@type": "FlexACPRenewal",
        }
        try:
            await query_or_message(update, "⏳ جاري محاولة تزويد الباقة يومين...")
            response = await asyncio.to_thread(lambda: HTTP_SESSION.post(url, headers=headers, json=payload, timeout=30, verify=False))
            if 200 <= response.status_code < 300:
                try:
                    result = response.json()
                except Exception:
                    result = {}
                state = str(result.get("state", "")).strip().lower()
                if state == "completed":
                    msg = "✅ تم تأكيد إضافة يومين لباقة فليكس بنجاح 🎉"
                elif response.status_code == 202 or state in {"pending", "inprogress", "in_progress", "accepted"}:
                    msg = "⏳ تم استلام الطلب، لكن التنفيذ لم يتأكد بعد. راجع حالة الباقة قبل إعادة المحاولة."
                else:
                    msg = "⚠️ الخادم استقبل الطلب، لكنه لم يرسل تأكيد اكتمال."
            elif response.status_code == 400:
                try:
                    error_data = response.json()
                except Exception:
                    error_data = {}
                code = str(error_data.get("code", ""))
                if code == "2037":
                    msg = "⚠️ تم استخدام تزويد اليومين من قبل لهذا الشهر."
                elif code == "1001":
                    msg = "🔒 انتهت صلاحية الجلسة. سجل الدخول مرة أخرى."
                elif code == "1005":
                    msg = "📵 رقم الهاتف غير صالح."
                else:
                    msg = f"❌ لم يتم تزويد اليومين.\nالسبب: {error_data.get('reason', 'الطلب غير متاح حالياً')}"
            elif response.status_code == 401:
                msg = "🔒 الجلسة غير صالحة أو انتهت. سجل الدخول مرة أخرى."
            elif response.status_code == 403:
                msg = "⛔ الخدمة غير متاحة لهذا الحساب حالياً."
            else:
                msg = f"❌ لم يتم تزويد اليومين. كود الخادم: {response.status_code}"
        except requests.exceptions.Timeout:
            msg = "⏰ انتهت مهلة الاتصال. حاول مرة أخرى."
        except Exception as e:
            log_action(user_id, "ADD_TWO_DAYS_FAIL", str(e))
            msg = "❌ حدث خطأ أثناء تنفيذ تزويد اليومين."

        await send_message(
            update,
            user_id,
            msg,
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
        )
# ================== 12. محرك باقات الإنترنت (Plus / Extreme / تقرير / إلغاء) ==================
INTERNET_OFFERING_URL = "https://mobile.vodafone.com.eg/services/dxl/epo/eligibleProductOffering"
INTERNET_ORDER_URL = "https://mobile.vodafone.com.eg/services/dxl/pom/productOrder"
INTERNET_SUBSCRIPTIONS_URL = "https://mobile.vodafone.com.eg/services/dxl/pim/product"


def _internet_api_headers(token: str, phone: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    headers = build_base_headers({
        "Authorization": f"Bearer {_clean_bearer(token)}",
        "api-version": "v2",
        "msisdn": phone,
        "Content-Type": "application/json",
    })
    if extra:
        headers.update(extra)
    return headers


def _internet_parse_offerings(raw_data: Any, package_type: str) -> List[Dict[str, Any]]:
    if isinstance(raw_data, dict):
        raw_data = raw_data.get("data", raw_data.get("items", [raw_data]))
    if not isinstance(raw_data, list):
        return []

    accepted_names = ("بلص", "plus") if package_type == "plus" else ("إكستريم", "اكستريم", "extreme")
    packages: List[Dict[str, Any]] = []

    for item in raw_data:
        if not isinstance(item, dict):
            continue
        parts = item.get("parts") or {}
        offerings = parts.get("productOffering", []) if isinstance(parts, dict) else []
        if isinstance(offerings, dict):
            offerings = [offerings]
        if not isinstance(offerings, list):
            continue

        for offering in offerings:
            if not isinstance(offering, dict):
                continue
            name = str(offering.get("name") or "").strip()
            if not name or not any(term in name.lower() for term in accepted_names):
                continue

            package_id = ""
            enc_product_id = ""
            id_items = offering.get("id", [])
            if isinstance(id_items, dict):
                id_items = [id_items]
            for id_item in id_items if isinstance(id_items, list) else []:
                if not isinstance(id_item, dict):
                    continue
                scheme = str(id_item.get("schemeName", "")).lower()
                value = str(id_item.get("value") or "")
                if scheme == "commercialid":
                    package_id = value
                elif scheme == "encproductid":
                    enc_product_id = value

            price_value = None
            price_items = offering.get("price", [])
            if isinstance(price_items, dict):
                price_items = [price_items]
            for price_item in price_items if isinstance(price_items, list) else []:
                if not isinstance(price_item, dict):
                    continue
                original = price_item.get("originalPrice") or {}
                if isinstance(original, dict) and original.get("value") is not None:
                    price_value = original.get("value")
                    break
            try:
                price = float(price_value)
            except (TypeError, ValueError):
                continue

            quota, duration = "غير محدد", "غير محددة"
            spec = offering.get("specification") or {}
            characteristics = spec.get("characteristicsValue", []) if isinstance(spec, dict) else []
            for char in characteristics if isinstance(characteristics, list) else []:
                if not isinstance(char, dict):
                    continue
                char_name = str(char.get("characteristicName", "")).upper()
                if char_name == "QUOTA":
                    quota = f"{char.get('value', '')} {char.get('type', 'MB')}".strip()
                elif char_name == "DURATION":
                    duration = str(char.get("value", duration))

            if price > 0 and package_id and enc_product_id:
                packages.append({
                    "index": len(packages) + 1,
                    "name": name,
                    "id": package_id,
                    "encProductId": enc_product_id,
                    "price": price,
                    "quota": quota,
                    "duration": duration,
                })
    return packages


def _internet_fetch_packages_sync(token: str, phone: str, package_type: str) -> List[Dict[str, Any]]:
    headers = _internet_api_headers(token, phone, {
        "api-host": "EligibleProductOfferingHost",
        "useCase": "MIProducts",
    })
    response = HTTP_SESSION.get(
        INTERNET_OFFERING_URL,
        params={"customerAccountId": phone, "type": "MIProducts"},
        headers=headers,
        timeout=25,
        verify=False,
    )
    if response.status_code == 401:
        raise PermissionError("انتهت صلاحية جلسة فودافون. أعد تسجيل الدخول.")
    if response.status_code == 403:
        raise PermissionError("هذه الباقات غير متاحة لهذا الخط حالياً.")
    if response.status_code != 200:
        raise RuntimeError(f"فشل جلب الباقات من فودافون (HTTP {response.status_code}).")
    return _internet_parse_offerings(response.json(), package_type)


def _internet_activate_sync(token: str, phone: str, package: Dict[str, Any]) -> Tuple[bool, str]:
    headers = _internet_api_headers(token, phone, {
        "api-host": "ProductOrderingManagement",
        "useCase": "MIProfile",
    })
    payload = {
        "channel": {"name": "MobileApp"},
        "orderItem": [{
            "action": "add",
            "product": {
                "characteristic": [
                    {"name": "LangId", "value": "ar"},
                    {"name": "ExecutionType", "value": "Sync"},
                    {"name": "DropAddons", "value": "False"},
                    {"name": "OneStepMigrationFlag", "value": "Y"},
                    {"name": "Journey", "value": "MI_ELigibility"},
                ],
                "encProductId": package["encProductId"],
                "id": package["id"],
                "relatedParty": [{"id": phone, "name": "MSISDN", "role": "Subscriber"}],
                "@type": "MI",
            },
            "eCode": 0,
        }],
        "@type": "MIProfile",
    }
    response = HTTP_SESSION.post(INTERNET_ORDER_URL, headers=headers, json=payload, timeout=30, verify=False)
    if response.status_code in (200, 201, 202):
        if response.status_code == 202:
            return True, "تم قبول طلب التفعيل وإرساله للمعالجة. راجع تطبيق أنا فودافون للتأكيد النهائي."
        try:
            body = response.json()
            state = str(body.get("state", "")).lower()
            status = str(body.get("status", "")).lower()
            if any(word in f"{state} {status}" for word in ("fail", "reject", "error")):
                return False, "فودافون رفضت طلب التفعيل. راجع تفاصيل الخط وحاول لاحقاً."
        except (ValueError, AttributeError):
            pass
        return True, "تم إرسال طلب التفعيل بنجاح. يُرجى مراجعة تطبيق أنا فودافون للتأكد من ظهور الباقة."
    if response.status_code == 401:
        return False, "انتهت صلاحية جلسة فودافون. أعد تسجيل الدخول ثم حاول مرة أخرى."
    if response.status_code == 403:
        return False, "الباقة غير مؤهلة للتفعيل على هذا الخط حالياً."
    return False, f"فشل طلب التفعيل (HTTP {response.status_code}). لم يتم تأكيد تنفيذ العملية."


def _internet_usage_report_sync(token: str, phone: str) -> str:
    url = "https://mobile.vodafone.com.eg/services/dxl/usage/usageConsumptionReport"
    params = {"@type": "aggregated", "bucket.product.publicIdentifier": phone}
    headers = _internet_api_headers(token, phone, {
        "api-host": "usageConsumptionHost",
        "useCase": "aggregated",
    })
    response = HTTP_SESSION.get(url, params=params, headers=headers, timeout=30, verify=False)
    if response.status_code == 401:
        raise PermissionError("انتهت صلاحية جلسة فودافون. أعد تسجيل الدخول.")
    if response.status_code != 200:
        raise RuntimeError(f"تعذر قراءة تقرير الاستهلاك (HTTP {response.status_code}).")

    data = response.json()
    if isinstance(data, dict):
        data = data.get("data", data.get("items", [data]))
    if not isinstance(data, list):
        return "لم ترجع فودافون بيانات استهلاك قابلة للعرض."

    data_units = {
        "kb", "mb", "gb", "byte", "bytes", "kbyte", "mbyte", "gbyte",
        "kilobyte", "megabyte", "gigabyte", "kilobytes", "megabytes", "gigabytes",
    }
    rows = []
    for item in data:
        if not isinstance(item, dict):
            continue
        item_label = str(item.get("name") or item.get("@type") or "استهلاك")
        buckets = item.get("bucket", [])
        if isinstance(buckets, dict):
            buckets = [buckets]
        for bucket in buckets if isinstance(buckets, list) else []:
            if not isinstance(bucket, dict):
                continue
            bucket_label = str(bucket.get("name") or bucket.get("usageType") or item_label)
            balances = bucket.get("bucketBalance", [])
            if isinstance(balances, dict):
                balances = [balances]
            for balance in balances if isinstance(balances, list) else []:
                if not isinstance(balance, dict) or balance.get("@type") != "Remaining":
                    continue
                value = balance.get("remainingValue") or {}
                if not isinstance(value, dict) or value.get("amount") is None:
                    continue
                amount = value.get("amount")
                unit = str(value.get("units") or value.get("unit") or "")
                usage_key = str(bucket.get("usageType") or "").lower()
                if unit.strip().lower() not in data_units and not any(t in usage_key for t in ("data", "internet", "volume")):
                    continue
                valid_for = balance.get("validFor") or {}
                expiry = valid_for.get("endDateTime") if isinstance(valid_for, dict) else None
                line = f"• {bucket_label}: {amount} {unit}".strip()
                if expiry:
                    line += f" | ينتهي: {str(expiry)[:10]}"
                rows.append(line)

    return "\n".join(rows[:18]) if rows else "لم تتضمن استجابة فودافون أرصدة إنترنت متبقية لهذا الخط."


def _internet_get_subscriptions_sync(token: str, phone: str) -> List[Dict[str, Any]]:
    headers = _internet_api_headers(token, phone, {
        "api-host": "ProductInventoryManagementHost",
        "useCase": "AllInOne",
    })
    params = {
        "relatedParty.id": phone,
        "@type": "AllInOne",
        "relatedParty.name": "SubscriptionManagement",
    }
    response = HTTP_SESSION.get(INTERNET_SUBSCRIPTIONS_URL, params=params, headers=headers, timeout=25, verify=False)
    if response.status_code == 401:
        raise PermissionError("انتهت جلسة فودافون. سجّل الدخول مرة أخرى.")
    if response.status_code != 200:
        raise RuntimeError(f"فشل جلب الاشتراكات (HTTP {response.status_code}).")
    data = response.json()
    if isinstance(data, dict):
        data = data.get("data", data.get("items", [data]))
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _internet_subscription_details(item: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    parts = item.get("parts") if isinstance(item.get("parts"), dict) else {}
    offering = item.get("productOffering") or parts.get("productOffering") or {}
    if isinstance(offering, list):
        offering = offering[0] if offering else {}
    if not isinstance(offering, dict):
        offering = {}

    commercial_id = ""
    enc_id = str(offering.get("encProductId") or item.get("encProductId") or "")
    for source in (item.get("id"), offering.get("id")):
        if isinstance(source, list):
            for entry in source:
                if not isinstance(entry, dict):
                    continue
                scheme = str(entry.get("schemeName") or "").lower()
                value = str(entry.get("value") or "")
                if scheme == "commercialid":
                    commercial_id = value
                elif scheme == "encproductid":
                    enc_id = value
        elif isinstance(source, dict):
            scheme = str(source.get("schemeName") or "").lower()
            if scheme == "commercialid":
                commercial_id = str(source.get("value") or "")
            elif scheme == "encproductid":
                enc_id = str(source.get("value") or "")

    raw_item_id = item.get("id")
    item_id = str(raw_item_id) if isinstance(raw_item_id, (str, int)) else (commercial_id or "")
    if not item_id and isinstance(offering.get("id"), (str, int)):
        item_id = str(offering.get("id"))
    product_type = str(item.get("@type") or offering.get("type") or "")
    status = str(item.get("status") or offering.get("status") or "")
    name = str(offering.get("name") or item.get("name") or "").strip()

    opt_out = ""
    char_sources = [
        item.get("characteristic"),
        offering.get("characteristic"),
        (offering.get("specification") or {}).get("characteristicsValue")
        if isinstance(offering.get("specification"), dict) else None,
    ]
    for source in char_sources:
        if isinstance(source, dict):
            source = source.get("characteristicsValue", [source])
        for ch in source if isinstance(source, list) else []:
            if isinstance(ch, dict) and str(ch.get("name") or ch.get("characteristicName") or "").upper() == "OPT-OUT":
                opt_out = str(ch.get("value") or "").strip().upper()
                break
        if opt_out:
            break

    description = ""
    original_price = 0.0
    due_price = 0.0
    price_items = item.get("productPrice", []) or item.get("price", []) or []
    if isinstance(price_items, dict):
        price_items = [price_items]
    for price_item in price_items if isinstance(price_items, list) else []:
        if not isinstance(price_item, dict):
            continue
        description = description or str(price_item.get("description") or "")
        amount_obj = price_item.get("price") or price_item.get("originalPrice") or {}
        if not isinstance(amount_obj, dict):
            amount_obj = {}
        tax_inc = amount_obj.get("taxIncludedAmount")
        raw_amt = tax_inc.get("value", amount_obj.get("value", 0)) if isinstance(tax_inc, dict) else amount_obj.get("value", 0)
        try:
            amount = float(raw_amt or 0)
        except (TypeError, ValueError):
            amount = 0.0
        if price_item.get("id") == "OPT-IN":
            for ch in price_item.get("priceCharacteristic", []) or []:
                if isinstance(ch, dict) and ch.get("name") == "amountToPay":
                    try:
                        due_price = float(ch.get("value", 0) or 0)
                    except (TypeError, ValueError):
                        pass
        elif amount > 0 and original_price == 0:
            original_price = amount / 100.0 if amount > 100 else amount

    if not name:
        name = description or item_id or "باقة إنترنت"
    is_internet = (
        product_type.upper() == "MI"
        or "MI_" in item_id.upper()
        or "PLUS" in item_id.upper()
        or "EXTREME" in item_id.upper()
        or any(w in name for w in ("إنترنت", "انترنت", "نت"))
    )
    status_active = status.strip().lower() in {"active", "1", "activated"}
    cancelable = bool(is_internet and status_active and item_id and enc_id and opt_out == "Y")

    expiry = ""
    chars = item.get("characteristic", []) or []
    if isinstance(chars, dict):
        chars = chars.get("characteristicsValue", [chars])
    for ch in chars if isinstance(chars, list) else []:
        if isinstance(ch, dict) and (ch.get("name") or ch.get("characteristicName")) in ("PromoExpiryDate", "RenewalDate", "OfferDateFormat"):
            val = str(ch.get("value") or "")
            if val:
                expiry = val.split("T")[0]
                break

    return {
        "id": item_id,
        "enc_product_id": enc_id,
        "name": name,
        "status": status or "غير محدد",
        "price": due_price or original_price,
        "expiry": expiry,
        "is_internet": is_internet,
        "opt_out": opt_out,
        "cancelable": cancelable,
    }


def _internet_cancel_subscription_sync(token: str, phone: str, item_id: str, enc_product_id: str) -> Tuple[bool, str]:
    if not item_id or not enc_product_id:
        return False, "بيانات الباقة غير مكتملة؛ لم يتم إرسال أي طلب."
    headers = _internet_api_headers(token, phone, {
        "api-host": "ProductOrderingManagement",
        "useCase": "MIProfile",
        "Content-Type": "application/json; charset=UTF-8",
    })
    payload = {
        "channel": {"name": "MobileApp"},
        "orderItem": [{
            "action": "delete",
            "product": {
                "characteristic": [
                    {"name": "LangId", "value": "ar"},
                    {"name": "ExecutionType", "value": "Sync"},
                    {"name": "OneStepMigrationFlag", "value": "N"},
                    {"name": "Journey", "value": "MI_AfterBundleOptions"},
                ],
                "encProductId": enc_product_id,
                "id": item_id,
                "relatedParty": [{"id": phone, "name": "MSISDN", "role": "Subscriber"}],
                "@type": "MI",
            },
            "eCode": 0,
        }],
        "@type": "MIProfile",
    }
    response = HTTP_SESSION.post(INTERNET_ORDER_URL, headers=headers, json=payload, timeout=30, verify=False)
    if response.status_code in (200, 201):
        try:
            body = response.json()
        except ValueError:
            body = {}
        state = str(body.get("state") or "").strip().lower() if isinstance(body, dict) else ""
        if state == "completed":
            return True, "اكتمل طلب الإلغاء حسب رد فودافون. حدّث الاشتراكات للتأكد من اختفاء الباقة."
        return False, "استقبلت فودافون الطلب لكن لم ترجع تأكيد Completed."
    if response.status_code == 202:
        return False, "الطلب قيد المعالجة ولم يصل تأكيد نهائي. راجع التطبيق قبل إعادة المحاولة."
    if response.status_code == 401:
        return False, "انتهت جلسة فودافون. سجّل الدخول مرة أخرى."
    return False, f"فودافون لم تؤكد الإلغاء (HTTP {response.status_code})."


async def show_internet_packages_menu(update: Update, user_id: int, context: Optional[ContextTypes.DEFAULT_TYPE]) -> None:
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return

    keyboard = [
        [InlineKeyboardButton("⚡ باقات إكستريم", callback_data="internet_extreme_info"), InlineKeyboardButton("➕ باقات بلص", callback_data="internet_plus_info")],
        [InlineKeyboardButton("👁️ معرفة الباقات الموجودة", callback_data="internet_subscriptions_info")],
        [InlineKeyboardButton("📊 تقرير استهلاك الإنترنت", callback_data="internet_report_info")],
        [InlineKeyboardButton("🗑️ إلغاء الباقات المؤهلة", callback_data="internet_cancel_info")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ]
    menu_text = (
        "🌐 **إدارة باقات الإنترنت**\n\n"
        "اختر نوع الباقات لعرض العروض المؤهلة لرقمك من فودافون.\n"
        "سيظهر لك السعر والسعة والمدة، ولن يتم إرسال طلب تفعيل إلا بعد تأكيدك."
    )
    markup = InlineKeyboardMarkup(keyboard)
    if update.callback_query:
        await update.callback_query.edit_message_text(menu_text, reply_markup=markup, parse_mode="Markdown")
    else:
        await send_message(update, user_id, menu_text, markup, parse_mode="Markdown")


async def _show_live_internet_packages(
    update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE, package_type: str
) -> None:
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    phone, token = user["phone"], user["access_token"]
    title = "باقات Plus" if package_type == "plus" else "باقات إكستريم"
    await query_or_message(update, f"⏳ جاري جلب {title} المؤهلة للرقم `{phone}`...", parse_mode="Markdown")

    try:
        packages = await asyncio.to_thread(_internet_fetch_packages_sync, token, phone, package_type)
    except Exception as exc:
        logger.warning("Internet package lookup failed for user %s (%s): %s", user_id, package_type, exc)
        await send_message(
            update,
            user_id,
            f"❌ تعذر جلب {title}.\n{exc}",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")]]),
        )
        return

    if not packages:
        await send_message(
            update,
            user_id,
            f"ℹ️ لم ترجع فودافون أي باقات {title} مؤهلة لهذا الرقم حالياً.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")]]),
        )
        return

    context.user_data["internet_packages_cache"] = {"type": package_type, "phone": phone, "packages": packages}
    keyboard = []
    package_buttons = []
    for pkg in packages:
        short_name = str(pkg.get("name") or "باقة").replace("باقة", "").strip()
        label = f"{short_name[:22]} | {pkg['price']:g}ج"
        package_buttons.append(InlineKeyboardButton(label[:60], callback_data=f"internet_pkg_select_{package_type}_{pkg['index']}"))
    for i in range(0, len(package_buttons), 2):
        keyboard.append(package_buttons[i : i + 2])
    keyboard.append([InlineKeyboardButton("🔄 تحديث الباقات", callback_data=f"internet_{package_type}_info")])
    keyboard.append([InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")])

    text = (
        f"{'➕' if package_type == 'plus' else '⚡'} **{title} المتاحة حالياً**\n"
        f"📱 الرقم: `{phone}`\n"
        f"📦 عدد الباقات المؤهلة: {len(packages)}\n\n"
        "اختر الباقة لعرض تفاصيلها ومراجعة التفعيل قبل التنفيذ:"
    )
    markup = InlineKeyboardMarkup(keyboard)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode="Markdown")
    else:
        await send_message(update, user_id, text, markup, parse_mode="Markdown")


async def _handle_internet_package_selection(update: Update, context: ContextTypes.DEFAULT_TYPE, confirm: bool = False) -> None:
    query = update.callback_query
    user_id = query.from_user.id
    parts = query.data.split("_")
    if len(parts) != 5 or parts[3] not in ("plus", "extreme") or not parts[4].isdigit():
        await query.edit_message_text("❌ بيانات اختيار الباقة غير صالحة.")
        return
    package_type, index_text = parts[3], parts[4]

    cache = context.user_data.get("internet_packages_cache", {})
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    if cache.get("type") != package_type or cache.get("phone") != user["phone"]:
        context.user_data.pop("internet_packages_cache", None)
        await query.edit_message_text("⌛ انتهت صلاحية قائمة الباقات. ارجع وحدّث القائمة من جديد.")
        return

    selected = next((p for p in cache.get("packages", []) if int(p.get("index", -1)) == int(index_text)), None)
    if not selected:
        await query.edit_message_text("❌ الباقة لم تعد موجودة في القائمة. حدّث الباقات وحاول مجدداً.")
        return

    if not confirm:
        context.user_data["internet_pending_package"] = {"type": package_type, "phone": user["phone"], "package": selected}
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ تأكيد طلب التفعيل", callback_data=f"internet_pkg_confirm_{package_type}_{index_text}")],
            [InlineKeyboardButton("↩️ اختيار باقة أخرى", callback_data=f"internet_{package_type}_info")],
            [InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")],
        ])
        details = (
            f"📦 مراجعة الباقة قبل التفعيل\n\n"
            f"النوع: {'Plus' if package_type == 'plus' else 'Extreme'}\n"
            f"الاسم: {selected['name']}\n"
            f"💰 السعر: {selected['price']:g} جنيه\n"
            f"💾 السعة: {selected['quota']}\n"
            f"⏱️ المدة: {selected['duration']}\n"
            f"📱 الرقم: {user['phone']}\n\n"
            "⚠️ لن يُرسل طلب التفعيل إلا بعد ضغط زر التأكيد."
        )
        await query.edit_message_text(details, reply_markup=keyboard, parse_mode=None)
        return

    pending = context.user_data.pop("internet_pending_package", {})
    if (
        pending.get("type") != package_type
        or pending.get("phone") != user["phone"]
        or (pending.get("package") or {}).get("index") != selected.get("index")
    ):
        await query.edit_message_text("⌛ انتهت صلاحية تأكيد الباقة. اخترها مرة أخرى.")
        return

    lock = get_user_operation_lock(user_id)
    if lock.locked():
        await query.edit_message_text("⏳ توجد عملية أخرى شغالة على الحساب. استنى لحظة وحاول تاني.")
        return

    async with lock:
        await query.edit_message_text("⏳ جارٍ إرسال طلب التفعيل إلى فودافون...", parse_mode=None)
        try:
            success, message = await asyncio.to_thread(_internet_activate_sync, user["access_token"], user["phone"], selected)
            QUICK_DASH_CACHE.pop(user["phone"], None)
            if success:
                log_action(user_id, "INTERNET_PACKAGE_ACTIVATED", f"{package_type}:{selected['name']}")
                result_text = (
                    f"✅ تم إرسال طلب الباقة\n\n"
                    f"📦 {selected['name']}\n"
                    f"💰 {selected['price']:g} جنيه\n"
                    f"📱 الرقم: {user['phone']}\n\n{message}"
                )
            else:
                result_text = f"❌ لم يتم تأكيد التفعيل\n\n{selected['name']}\n{message}"
        except Exception as exc:
            logger.exception("Internet activation error for user %s", user_id)
            result_text = f"❌ حدث خطأ أثناء طلب التفعيل: {exc}"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 عرض باقات الإنترنت", callback_data="internet_packages_menu")],
        [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")],
    ])
    await query.edit_message_text(result_text, reply_markup=keyboard, parse_mode=None)


async def _show_current_internet_subscriptions(
    update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE, cancellation_mode: bool = False
) -> None:
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    phone, token = user["phone"], user["access_token"]
    title = "العناصر المؤهلة للإلغاء" if cancellation_mode else "باقات الإنترنت الموجودة على الخط"
    await query_or_message(update, f"⏳ جاري جلب {title} للرقم {phone}...")

    try:
        raw = await asyncio.to_thread(_internet_get_subscriptions_sync, token, phone)
        items = [d for d in (_internet_subscription_details(it) for it in raw) if d.get("is_internet")]
    except Exception as exc:
        await send_message(
            update,
            user_id,
            f"❌ تعذر جلب اشتراكات الإنترنت.\n{exc}",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")]]),
        )
        return

    if not items:
        await send_message(
            update,
            user_id,
            "ℹ️ لم تُرجع فودافون أي باقات إنترنت مسجلة لهذا الرقم.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")]]),
        )
        return

    context.user_data["internet_subscriptions_cache"] = {"phone": phone, "items": items}
    if cancellation_mode:
        choices = [(i, item) for i, item in enumerate(items) if item.get("cancelable")]
        if not choices:
            body = "📋 لا توجد باقات إنترنت قابلة للإلغاء (OPT-OUT) حالياً على هذا الخط."
            keyboard = [
                [InlineKeyboardButton("👁️ معرفة الباقات الموجودة", callback_data="internet_subscriptions_info")],
                [InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")],
            ]
        else:
            keyboard = []
            cancel_btns = [InlineKeyboardButton(f"🗑️ {item['name'][:24]}", callback_data=f"internet_sub_cancel_{idx}") for idx, item in choices]
            for pos in range(0, len(cancel_btns), 2):
                keyboard.append(cancel_btns[pos : pos + 2])
            keyboard.append([InlineKeyboardButton("🔙 رجوع", callback_data="internet_packages_menu")])
            body = "🗑️ العناصر المؤهلة للإلغاء:\n\n" + "\n".join(
                f"• {item['name']} — الحالة: {item['status']}" for _, item in choices
            )
    else:
        lines = []
        for i, item in enumerate(items, 1):
            price = f" — {item['price']:g} جنيه" if item.get("price") else ""
            expiry = f" — التجديد: {item['expiry']}" if item.get("expiry") else ""
            lines.append(f"{i}. 🌐 {item['name']}\n   الحالة: {item['status']}{price}{expiry}")
        body = "📋 باقات الإنترنت المسجلة على الخط:\n\n" + "\n\n".join(lines)
        keyboard = [
            [InlineKeyboardButton("🗑️ إلغاء عنصر مؤهل", callback_data="internet_cancel_info")],
            [InlineKeyboardButton("🔄 تحديث القائمة", callback_data="internet_subscriptions_info")],
            [InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")],
        ]

    markup = InlineKeyboardMarkup(keyboard)
    if update.callback_query:
        await update.callback_query.edit_message_text(body, reply_markup=markup, parse_mode=None)
    else:
        await send_message(update, user_id, body, markup, parse_mode=None)


async def _handle_internet_subscription_cancel(
    update: Update, context: ContextTypes.DEFAULT_TYPE, confirm: bool = False
) -> None:
    query = update.callback_query
    user_id = query.from_user.id
    index_text = query.data.split("_")[-1]
    if not index_text.isdigit():
        await query.edit_message_text("❌ اختيار الإلغاء غير صالح.")
        return

    cache = context.user_data.get("internet_subscriptions_cache", {})
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user or cache.get("phone") != user["phone"]:
        context.user_data.pop("internet_subscriptions_cache", None)
        await query.edit_message_text("⌛ انتهت صلاحية قائمة الاشتراكات. افتحها من جديد.")
        return

    items = cache.get("items", [])
    idx = int(index_text)
    if idx >= len(items) or not items[idx].get("cancelable"):
        await query.edit_message_text("❌ هذا العنصر غير متاح للإلغاء.")
        return

    item = items[idx]
    if not confirm:
        context.user_data["internet_pending_cancel"] = {"phone": user["phone"], "index": idx}
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("⚠️ تأكيد طلب الإلغاء", callback_data=f"internet_sub_cancel_confirm_{idx}")],
            [InlineKeyboardButton("↩️ رجوع للقائمة", callback_data="internet_cancel_info")],
        ])
        await query.edit_message_text(
            f"⚠️ تأكيد طلب إلغاء عنصر الإنترنت\n\n📦 {item['name']}\n📱 {user['phone']}\n\nاضغط تأكيد للمتابعة.",
            reply_markup=keyboard,
            parse_mode=None,
        )
        return

    pending = context.user_data.pop("internet_pending_cancel", {})
    if pending.get("phone") != user["phone"] or pending.get("index") != idx:
        await query.edit_message_text("⌛ انتهت صلاحية التأكيد. افتح قائمة الإلغاء من جديد.")
        return

    lock = get_user_operation_lock(user_id)
    if lock.locked():
        await query.edit_message_text("⏳ توجد عملية أخرى على الحساب. حاول بعد انتهائها.")
        return

    async with lock:
        await query.edit_message_text("⏳ جارٍ إرسال طلب الإلغاء إلى فودافون...")
        try:
            success, message = await asyncio.to_thread(
                _internet_cancel_subscription_sync,
                user["access_token"],
                user["phone"],
                str(item.get("id") or ""),
                str(item.get("enc_product_id") or ""),
            )
            log_action(user_id, "INTERNET_CANCEL", f"{item['name']}:{success}")
            result = ("✅ " if success else "❌ ") + message + f"\n\n📦 {item['name']}"
        except Exception as exc:
            result = f"❌ تعذر تنفيذ طلب الإلغاء: {exc}"

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 تحديث الاشتراكات", callback_data="internet_subscriptions_info")],
        [InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")],
    ])
    await query.edit_message_text(result, reply_markup=keyboard, parse_mode=None)


async def show_internet_package_info(
    update: Update, user_id: int, section: str, context: Optional[ContextTypes.DEFAULT_TYPE] = None
) -> None:
    if section in ("plus", "extreme"):
        if context is None:
            await query_or_message(update, "❌ تعذر بدء خدمة الباقات.")
            return
        await _show_live_internet_packages(update, user_id, context, section)
        return

    if section == "report":
        user = await ensure_valid_session(update, user_id, prompt_login=True)
        if not user:
            return
        await query_or_message(update, "⏳ جاري قراءة تقرير استهلاك باقات الإنترنت من فودافون...")
        try:
            report = await asyncio.to_thread(_internet_usage_report_sync, user["access_token"], user["phone"])
            body = (
                "📊 تقرير أرصدة الاستخدام المتبقية\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"📱 الرقم: {user['phone']}\n\n"
                f"{report}\n\n"
                "━━━━━━━━━━━━━━━━━━"
            )
        except Exception as exc:
            body = f"❌ تعذر جلب تقرير الإنترنت: {exc}"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 رجوع لباقات النت", callback_data="internet_packages_menu")],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")],
        ])
        if update.callback_query:
            await update.callback_query.edit_message_text(body, reply_markup=keyboard, parse_mode=None)
        else:
            await send_message(update, user_id, body, keyboard, parse_mode=None)
        return

    await _show_current_internet_subscriptions(update, user_id, context, cancellation_mode=True)


# ================== 13. خدمة خصم فليكس (لحظي + حجز تلقائي 12:01 ص) ==================
class FlexDiscountService:
    def __init__(self, token: str, phone: str):
        self.token = _clean_bearer(token)
        self.phone = phone
        self.session = HTTP_SESSION

    def login_for_discount(self, password: str) -> bool:
        """تسجيل دخول هجين (تطبيق ثم متصفح) لخدمة خصم فليكس."""
        if not password:
            return False
        try:
            res = _login_app_sync(self.phone, password)
        except Exception:
            try:
                res = _login_web_sync(self.phone, password)
            except Exception:
                return False
        tok = res.get("access_token")
        if tok:
            self.token = tok
            _cache_auth_result(self.phone, res)
            return True
        return False

    def get_discount_offers(self) -> List[Dict]:
        url = "https://mobile.vodafone.com.eg/services/dxl/epo/eligibleProductOffering"
        params = {
            "customerAccountId": self.phone,
            "parts.customerAccount.type": "Consumer",
            "Accept-Language": "ar",
            "type": "Tarrifs",
        }
        headers = build_base_headers({
            "api-host": "EligibleProductOfferingHost",
            "useCase": "Tarrifs",
            "Authorization": f"Bearer {self.token}",
            "msisdn": self.phone,
        })
        try:
            response = self.session.get(url, params=params, headers=headers, timeout=20, verify=False)
            if response.status_code == 200:
                data = response.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Flex discount offers exception: {e}")
        return []

    @staticmethod
    def extract_price_from_desc(description: str) -> Optional[Dict]:
        patterns = [
            r"جدد ب(\d+) بدل (\d+)",
            r"ب(\d+) بدل (\d+)",
            r"بسعر (\d+) بدل (\d+)",
            r"و جدد ب(\d+) بدل (\d+)",
            r"خصم (\d+) بدل (\d+)",
        ]
        for pattern in patterns:
            match = re.search(pattern, description or "")
            if match:
                discounted, original = int(match.group(1)), int(match.group(2))
                percentage = ((original - discounted) / original * 100) if original > 0 else 0
                return {"original": original, "discounted": discounted, "discount_percentage": percentage}
        return None

    @staticmethod
    def _char_value(line_item: Dict, name: str, default: str = "") -> str:
        values = (line_item.get("characteristic") or {}).get("characteristicsValue", []) or []
        for char in values:
            if isinstance(char, dict) and char.get("characteristicName") == name:
                return str(char.get("value", default))
        return default

    @staticmethod
    def extract_bundle_name(name: str, description: str) -> str:
        for pattern in (r"فليكس (\d+)", r"باقة (\d+)", r"على (\d+)", r"في (\d+)"):
            match = re.search(pattern, description or "")
            if match:
                return f"فليكس {match.group(1)}"
        return name or ("فليكس" if "فليكس" in (description or "") else "الباقة الحالية")

    def extract_all_discount_offers(self, offers_data: List) -> List[Dict]:
        all_offers = []
        for offer_group in offers_data or []:
            if not isinstance(offer_group, dict):
                continue
            products = (offer_group.get("parts") or {}).get("productOffering", []) or []
            for product in products:
                for line_item in product.get("lineItem", []) or []:
                    if not isinstance(line_item, dict):
                        continue
                    offer_type = line_item.get("type", "")
                    description = line_item.get("desc", "")
                    if offer_type not in ("Access fees Discount", "Usage fees Discount"):
                        continue
                    if not any(k in description for k in ("جدد", "خصم", "بدل", "خليك")):
                        continue
                    price = self.extract_price_from_desc(description)
                    if not price:
                        continue
                    tariff_id = self._char_value(line_item, "TariffID")
                    product_id = self._char_value(line_item, "TibcoID")
                    if not tariff_id or not product_id:
                        continue
                    tariff_rank = "1"
                    for cat in line_item.get("category", []) or []:
                        if isinstance(cat, dict) and cat.get("listHierarchyId") == "TariffRank":
                            tariff_rank = str(cat.get("value", "1"))
                            break
                    all_offers.append({
                        "name": line_item.get("name", ""),
                        "bundle_name": self.extract_bundle_name(line_item.get("name", ""), description),
                        "desc": description,
                        "original_price": price["original"],
                        "discounted_price": price["discounted"],
                        "discount_amount": price["original"] - price["discounted"],
                        "discount_percentage": price["discount_percentage"],
                        "type": offer_type,
                        "tariff_id": tariff_id,
                        "product_id": product_id,
                        "tariff_rank": tariff_rank,
                        "offer_rank": self._char_value(line_item, "OfferRank", "1"),
                        "cohort_id": self._char_value(line_item, "CohortId", "30"),
                    })
        return sorted(all_offers, key=lambda x: x["discount_percentage"], reverse=True)

    def purchase_offer(self, offer: Dict) -> Tuple[bool, str]:
        url = "https://mobile.vodafone.com.eg/services/dxl/pom/productOrder"
        payload = {
            "channel": {"name": "MobileApp"},
            "orderItem": [{
                "action": "add",
                "id": offer["product_id"],
                "itemPrice": [
                    {"name": "OriginalPrice", "price": {"taxIncludedAmount": {"unit": "LE", "value": str(offer["discounted_price"])}}},
                    {"name": "MigrationFees", "price": {"taxIncludedAmount": {"unit": "LE", "value": "0.0"}}},
                ],
                "product": {
                    "characteristic": [
                        {"name": "TariffRank", "value": offer.get("tariff_rank", "1")},
                        {"name": "TariffID", "value": offer["tariff_id"]},
                        {"name": "Quota"},
                        {"name": "Validity", "@type": "MONTH", "value": "1"},
                        {"name": "MaxAdjustmentNumber", "value": "1"},
                        {"name": "offerRank", "value": offer.get("offer_rank", "1")},
                        {"name": "MigrationDesc", "value": "Intervention Offer Migration"},
                        {"name": "CohortId", "value": offer.get("cohort_id", "30")},
                    ],
                    "productSpecification": [
                        {"id": "Retention With Offer", "name": "Category"},
                        {"id": "Upon Renewal / Repurchase", "name": "MigrationRule"},
                        {"id": "0", "name": "RatePlanType"},
                        {"id": "Flex Family", "name": "BundleType"},
                    ],
                    "relatedParty": [
                        {"id": self.phone, "name": "MSISDN", "@referredType": "prepaid", "role": "Subscriber"},
                        {"id": offer["tariff_id"], "name": "TariffID", "@referredType": "prepaid", "role": "TariffID"},
                    ],
                },
                "@type": offer.get("type", "Access fees Discount"),
            }],
            "@type": "InterventionTariff",
        }
        headers = build_base_headers({
            "api-host": "ProductOrderingManagement",
            "useCase": "InterventionTariff",
            "Authorization": f"Bearer {self.token}",
            "msisdn": self.phone,
        })
        try:
            response = self.session.post(
                url, data=json.dumps(payload, ensure_ascii=False), headers=headers, timeout=20, verify=False
            )
            try:
                data = response.json()
            except Exception:
                data = {}
            status_value = str(data.get("status", "")).upper() if isinstance(data, dict) else ""
            if response.status_code in (200, 201) or (response.status_code == 400 and data.get("code") == "1008") or status_value == "SUCCESS":
                return True, f"✅ تم تفعيل خصم {offer['discount_amount']} جنيه على {offer['bundle_name']} بنجاح!"
            if data.get("code") == "1001":
                return False, "❌ تمت معالجة الطلب مسبقاً"
            if data.get("code") == "1002":
                return False, "❌ العرض غير متاح حالياً"
            return False, "❌ العرض غير متاح لخطك حالياً"
        except requests.exceptions.Timeout:
            return False, "⏰ انتهت مهلة الاتصال. حاول مرة أخرى."
        except Exception:
            return False, "❌ خطأ في الاتصال بسيرفر فودافون"


def get_next_midnight_one_minute() -> datetime:
    now = now_cairo()
    target = (now + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    if now.hour == 0 and now.minute < 1:
        target = now.replace(hour=0, minute=1, second=0, microsecond=0)
    return target


def save_scheduled_discount(user_id: int, phone: str, offer: Dict, scheduled_dt: datetime) -> None:
    with get_db_connection() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO scheduled_discounts
               (telegram_id, phone, offer_json, scheduled_time, status, created_at)
               VALUES (?, ?, ?, ?, 'pending', ?)""",
            (user_id, phone, json.dumps(offer, ensure_ascii=False), scheduled_dt.isoformat(), now_cairo().isoformat()),
        )
        conn.commit()


def get_user_scheduled_discount(user_id: int, phone: str) -> Optional[Dict[str, Any]]:
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT offer_json, scheduled_time FROM scheduled_discounts WHERE telegram_id = ? AND phone = ? AND status = 'pending'",
            (user_id, phone),
        ).fetchone()
    if row:
        try:
            return {"offer": json.loads(row[0]), "scheduled_time": datetime.fromisoformat(row[1])}
        except Exception:
            pass
    return None


def cancel_user_scheduled_discount(user_id: int, phone: str) -> bool:
    with get_db_connection() as conn:
        cur = conn.execute("DELETE FROM scheduled_discounts WHERE telegram_id = ? AND phone = ?", (user_id, phone))
        conn.commit()
        return cur.rowcount > 0


async def flex_discount_menu(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    await query_or_message(update, "⏳ جاري فحص الخط والبحث عن أفضل عرض خصم فليكس متاح...")
    service = FlexDiscountService(user["access_token"], user["phone"])

    try:
        offers = await asyncio.wait_for(asyncio.to_thread(service.get_discount_offers), timeout=25)
        all_offers = await asyncio.to_thread(service.extract_all_discount_offers, offers)
    except asyncio.TimeoutError:
        await send_message(
            update,
            user_id,
            "⏰ سيرفر عروض الخصم اتأخر في الرد. جرّب تاني بعد لحظات.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
        )
        return
    except Exception as e:
        await send_message(
            update,
            user_id,
            f"❌ حصل خطأ أثناء جلب الخصم: {str(e)[:120]}",
            InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
        )
        return

    existing_schedule = get_user_scheduled_discount(user_id, user["phone"])
    if not all_offers:
        keyboard = []
        if existing_schedule:
            keyboard.append([InlineKeyboardButton("🗑️ إلغاء الحجز الليلي القادم", callback_data="flex_discount_cancel_schedule")])
        keyboard.append([InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")])
        extra_note = "\n\n🕛 لديك حجز مفعل مسبقاً للتنفيذ الساعة 12:01 ص." if existing_schedule else ""
        await send_message(update, user_id, f"❌ لم أجد عروض خصم فليكس متاحة على الخط حالياً.{extra_note}", InlineKeyboardMarkup(keyboard))
        return

    best = all_offers[0]
    context.user_data["flex_discount_token"] = service.token
    context.user_data["flex_discount_offer"] = best

    schedule_note = ""
    if existing_schedule:
        sched_str = existing_schedule["scheduled_time"].strftime("%Y-%m-%d الساعة 12:01 ص")
        schedule_note = f"\n📌 **حالة الحجز:** يوجد حجز مسبق للتنفيذ يوم `{sched_str}`\n"

    text = (
        "💰 **أفضل عرض خصم فليكس متاح لخطك**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📱 **الرقم:** `{user['phone']}`\n"
        f"📦 **الباقة:** {_safe_md(best['bundle_name'])}\n"
        f"💰 **السعر الأصلي:** {best['original_price']} جنيه\n"
        f"💸 **سعر الخصم:** {best['discounted_price']} جنيه (توفير {best['discount_amount']} ج)\n"
        f"✨ **نسبة الخصم:** {best['discount_percentage']:.1f}%\n"
        f"📝 **الوصف:** {_safe_md(best['desc'])}\n"
        f"{schedule_note}"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "👇 **اختر طريقة تفعيل الخصم:**\n"
        "• **تفعيل لحظي:** يفعل العرض الآن فوراً.\n"
        "• **حجز تفعيل:** يحجز العرض ويفعله تلقائياً الساعة **12:01 منتصف الليل**."
    )
    keyboard = [[
        InlineKeyboardButton("⚡ تفعيل لحظي", callback_data="flex_discount_confirm"),
        InlineKeyboardButton("🕛 حجز تفعيل (12:01 ص)", callback_data="flex_discount_schedule"),
    ]]
    if existing_schedule:
        keyboard.append([InlineKeyboardButton("🗑️ إلغاء الحجز الليلي الحالي", callback_data="flex_discount_cancel_schedule")])
    keyboard.append([InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")])
    await send_message(update, user_id, text, InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def flex_discount_confirm(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    offer = context.user_data.get("flex_discount_offer")
    if not offer:
        await query_or_message(update, "⚠️ بيانات العرض انتهت. افتح خصم فليكس من جديد.")
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    lock = get_user_operation_lock(user_id)
    if lock.locked():
        await query_or_message(update, "⏳ فيه عملية أخرى شغالة على الحساب. استنى لحد ما تخلص.")
        return

    async with lock:
        await query_or_message(update, "⚡ جاري التفعيل اللحظي لعرض خصم فليكس...")
        discount_token = context.user_data.get("flex_discount_token") or user["access_token"]
        service = FlexDiscountService(discount_token, user["phone"])
        success, message = await asyncio.to_thread(service.purchase_offer, offer)

    context.user_data.pop("flex_discount_offer", None)
    context.user_data.pop("flex_discount_token", None)
    await send_message(update, user_id, message, InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]))


async def flex_discount_schedule_handler(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    offer = context.user_data.get("flex_discount_offer")
    if not offer:
        await query_or_message(update, "⚠️ بيانات العرض انتهت. افتح خصم فليكس من جديد.")
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    saved_pass = get_saved_password(user_id, user["phone"])
    if not saved_pass:
        await query_or_message(update, "⚠️ لحجز التفعيل الليلي، يرجى تسجيل الدخول بالرقم مرة أخرى لحفظ جلسة التجديد التلقائي.")
        return

    save_password(user_id, user["phone"], saved_pass, expiry_hours=PASSWORD_SAVE_HOURS)
    target_dt = get_next_midnight_one_minute()
    save_scheduled_discount(user_id, user["phone"], offer, target_dt)
    context.user_data.pop("flex_discount_offer", None)
    context.user_data.pop("flex_discount_token", None)

    keyboard = [
        [InlineKeyboardButton("🗑️ إلغاء الحجز", callback_data="flex_discount_cancel_schedule")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ]
    msg = (
        "🕛 **تم حجز تفعيل خصم فليكس بنجاح!** ✅\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📱 **الرقم:** `{user['phone']}`\n"
        f"📦 **الباقة:** {_safe_md(offer['bundle_name'])}\n"
        f"💸 **السعر بعد الخصم:** {offer['discounted_price']} جنيه (بدلاً من {offer['original_price']} ج)\n"
        f"⏰ **موعد التنفيذ التلقائي:** `{target_dt.strftime('%Y-%m-%d')}` الساعة **12:01 منتصف الليل**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔔 سيقوم البوت تلقائياً بتفعيل العرض في الموعد المحدد وإرسال رسالة تأكيد لك هنا."
    )
    await send_message(update, user_id, msg, InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def flex_discount_cancel_schedule_handler(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = get_user(user_id)
    if not user:
        await query_or_message(update, "⚠️ يجب تسجيل الدخول أولاً.")
        return
    removed = cancel_user_scheduled_discount(user_id, user["phone"])
    text = "✅ تم إلغاء حجز التفعيل الليلي للرقم بنجاح." if removed else "ℹ️ لا يوجد حجز نشط لهذا الرقم حالياً."
    await send_message(update, user_id, text, InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]))


async def midnight_discount_scheduler_loop(app: Application) -> None:
    """محرك خلفي ينفذ حجوزات خصم فليكس الساعة 12:01 منتصف الليل تلقائياً."""
    logger.info("🕛 Midnight Flex Discount Scheduler started (Cairo Time).")
    while True:
        try:
            now = now_cairo()
            with get_db_connection() as conn:
                rows = conn.execute(
                    "SELECT telegram_id, phone, offer_json, scheduled_time FROM scheduled_discounts WHERE status = 'pending' AND scheduled_time <= ?",
                    (now.isoformat(),),
                ).fetchall()

            for uid, phone, offer_json_str, _ in rows:
                with get_db_connection() as conn:
                    conn.execute(
                        "UPDATE scheduled_discounts SET status = 'processing' WHERE telegram_id = ? AND phone = ?",
                        (uid, phone),
                    )
                    conn.commit()
                try:
                    offer = json.loads(offer_json_str)
                    resolved = await get_or_refresh_phone_token(uid, phone)
                    tok = resolved[0] if resolved else ""
                    service = FlexDiscountService(tok, phone)
                    if not tok:
                        pwd = get_saved_password(uid, phone)
                        if pwd:
                            await asyncio.to_thread(service.login_for_discount, pwd)

                    success, result_msg = await asyncio.to_thread(service.purchase_offer, offer)
                    if not success:
                        await asyncio.sleep(3)
                        pwd = get_saved_password(uid, phone)
                        if pwd:
                            await asyncio.to_thread(service.login_for_discount, pwd)
                        success, result_msg = await asyncio.to_thread(service.purchase_offer, offer)

                    with get_db_connection() as conn:
                        conn.execute("DELETE FROM scheduled_discounts WHERE telegram_id = ? AND phone = ?", (uid, phone))
                        conn.commit()

                    notify_text = (
                        f"🕛 **تقرير الحجز التلقائي (12:01 منتصف الليل)**\n"
                        f"━━━━━━━━━━━━━━━━━━━━\n"
                        f"📱 **الرقم:** `{phone}`\n"
                        f"📦 **العرض:** {_safe_md(offer.get('bundle_name', 'فليكس'))}\n"
                        f"📊 **النتيجة:** {_safe_md(result_msg)}"
                    )
                    await app.bot.send_message(chat_id=uid, text=notify_text, parse_mode="Markdown")
                    log_action(uid, f"MIDNIGHT_DISCOUNT_{'COMPLETED' if success else 'FAILED'}", f"{phone}: {result_msg}")
                except Exception as ex:
                    logger.error(f"Error executing scheduled discount for {phone}: {ex}")
                    with get_db_connection() as conn:
                        conn.execute("DELETE FROM scheduled_discounts WHERE telegram_id = ? AND phone = ?", (uid, phone))
                        conn.commit()
                    try:
                        await app.bot.send_message(
                            chat_id=uid,
                            text=f"⚠️ تعذر تنفيذ حجز خصم فليكس للرقم `{phone}` الساعة 12:01 ص: {_safe_md(str(ex)[:80])}",
                            parse_mode="Markdown",
                        )
                    except Exception:
                        pass
        except Exception as loop_err:
            logger.error(f"Scheduler loop error: {loop_err}")
        await asyncio.sleep(15)


# ================== 14. خدمات تحويل الأنظمة (باقات فليكس + 14 قرش) ==================
FLEX_BUNDLES = [
    {"number": str(i), "name": n, "id": id_, "price": p}
    for i, (n, id_, p) in enumerate(
        [
            ("فليكس 40", "Flex_2021_511", 40), ("فليكس 45", "Flex_2024_627", 45),
            ("فليكس 60", "Flex_2021_513", 60), ("فليكس 70", "Flex_2024_629", 70),
            ("فليكس 90", "Flex_2021_515", 90), ("فليكس 100", "Flex_2024_631", 100),
            ("فليكس 130", "Flex_2021_517", 130), ("فليكس 150", "Flex_2024_633", 150),
            ("فليكس 260", "Flex_2021_523", 260), ("فليكس 300", "Flex_2024_637", 300),
        ],
        1,
    )
]
FLEX_ACP_ENC_PRODUCT_ID = (
    "SBWbw/gsvm1cU1nPBj7HCg6MNEaAfyY56Kxz53nXBwpe6Z4c2t1DgiO2OM2hZwGVJaztwhZu7DWZiE2Ic5evFLqZfV/"
    "QaAOWQcS3m8bZCVD/wmRvbEvtfv16FTwgzWMjUQErPqXuYIMnePuK3H+MwQ8iFKqpvQ1d7qrPz05JlpUXKn2GM14uKA=="
)


def get_flex_bundle_by_number(number: str) -> Optional[Dict[str, Any]]:
    return next((b for b in FLEX_BUNDLES if b["number"] == str(number)), None)


async def packages_services_menu(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await ensure_valid_session(update, user_id, prompt_login=True):
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("⚡ باقات فليكس", callback_data="packages_flex")],
        [InlineKeyboardButton("🔄 تحويل 14 قرش", callback_data="packages_convert14")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ])
    text = "🔄 **تحويل الأنظمة**\n\nاختر الخدمة المطلوبة:"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard, parse_mode="Markdown")
    else:
        await send_message(update, user_id, text, keyboard, parse_mode="Markdown")


async def flex_bundles_menu(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await ensure_valid_session(update, user_id, prompt_login=True):
        return
    bundle_2021 = [b for b in FLEX_BUNDLES if "2021" in b["id"]]
    bundle_2024 = [b for b in FLEX_BUNDLES if "2024" in b["id"]]
    keyboard = [[
        InlineKeyboardButton("⚡ نظام 2021", callback_data="packages_ignore"),
        InlineKeyboardButton("🆕 نظام 2024", callback_data="packages_ignore"),
    ]]
    for i in range(max(len(bundle_2021), len(bundle_2024))):
        row = []
        if i < len(bundle_2021):
            row.append(InlineKeyboardButton(f"{bundle_2021[i]['name']} - {bundle_2021[i]['price']}ج", callback_data=f"packages_flex_{bundle_2021[i]['number']}"))
        if i < len(bundle_2024):
            row.append(InlineKeyboardButton(f"{bundle_2024[i]['name']} - {bundle_2024[i]['price']}ج", callback_data=f"packages_flex_{bundle_2024[i]['number']}"))
        keyboard.append(row)
    keyboard.append([InlineKeyboardButton("🔙 تحويل انظمه", callback_data="packages_services")])
    markup = InlineKeyboardMarkup(keyboard)
    if update.callback_query:
        await update.callback_query.edit_message_text("⚡ باقات فليكس — اختر الباقة المناسبة:", reply_markup=markup)
    else:
        await send_message(update, user_id, "⚡ باقات فليكس — اختر الباقة المناسبة:", markup)


async def flex_bundle_confirm_screen(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE, bundle_number: str) -> None:
    bundle = get_flex_bundle_by_number(bundle_number)
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user or not bundle:
        await query_or_message(update, "❌ حدث خطأ في اختيار الباقة.")
        return
    context.user_data["packages_pending_flex"] = bundle_number
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأكيد التفعيل", callback_data=f"packages_flex_confirm_{bundle_number}"),
        InlineKeyboardButton("❌ إلغاء", callback_data="packages_services"),
    ]])
    text = (
        f"⚡ تأكيد تفعيل الباقة\n\n"
        f"📱 الرقم: {user['phone']}\n"
        f"📦 الباقة: {bundle['name']}\n"
        f"💰 السعر: {bundle['price']} جنيه\n\n"
        "هل تريد تفعيل هذه الباقة؟"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await send_message(update, user_id, text, keyboard)


async def execute_flex_bundle_service(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE, bundle_number: str) -> None:
    bundle = get_flex_bundle_by_number(bundle_number)
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user or not bundle:
        await query_or_message(update, "❌ بيانات الباقة غير متاحة.")
        return
    lock = get_user_operation_lock(user_id)
    if lock.locked():
        await query_or_message(update, "⏳ فيه عملية أخرى شغالة على الحساب. استنى لحد ما تخلص.")
        return

    async with lock:
        await query_or_message(update, f"⏳ جاري تفعيل {bundle['name']}...")
        payload = {
            "channel": {"name": "MobileApp"},
            "orderItem": [{
                "action": "insert",
                "id": bundle["id"],
                "product": {
                    "characteristic": [
                        {"name": "PaymentMethod", "value": "ACP"},
                        {"name": "ACP", "value": "True"},
                        {"name": "SMSID", "value": "MUTE_SMS"},
                        {"name": "LangId", "value": "en"},
                        {"name": "ExecutionType", "value": "Sync"},
                    ],
                    "encProductId": FLEX_ACP_ENC_PRODUCT_ID,
                    "id": bundle["id"],
                    "relatedParty": [{"id": user["phone"], "name": "MSISDN", "role": "Subscriber"}],
                },
                "eCode": 0,
            }],
            "@type": "FlexACPRenewal",
        }
        headers = build_base_headers({
            "api-host": "ProductOrderingManagement",
            "useCase": "FlexACPRenewal",
            "Authorization": f"Bearer {_clean_bearer(user['access_token'])}",
            "api-version": "v2",
            "msisdn": user["phone"],
        })
        try:
            response = await asyncio.to_thread(
                lambda: HTTP_SESSION.post("https://mobile.vodafone.com.eg/services/dxl/pom/productOrder", headers=headers, json=payload, timeout=30, verify=False)
            )
            try:
                result = response.json()
            except Exception:
                result = {}
            code = str(result.get("code", "")) if isinstance(result, dict) else ""
            if response.status_code in (200, 201) or code == "3999":
                QUICK_DASH_CACHE.pop(user["phone"], None)
                msg = (
                    f"✅ تم تحويل {bundle['name']} بنجاح!\n\n"
                    f"📱 الرقم: {user['phone']}\n💰 السعر: {bundle['price']} جنيه"
                    + ("\n\n✅ برجاء التحقق من اشتراكاتك للتأكيد" if code == "3999" else "")
                )
            else:
                reason = result.get("reason", "الطلب غير متاح حالياً") if isinstance(result, dict) else "الطلب غير متاح حالياً"
                msg = f"❌ فشل تحويل {bundle['name']}\nكود الحالة: {response.status_code}\nالسبب: {reason}"
        except requests.exceptions.Timeout:
            msg = "⏰ انتهت مهلة الاتصال. حاول مرة أخرى."
        except Exception as e:
            log_action(user_id, "FLEX_BUNDLE_FAIL", str(e))
            msg = "❌ حدث خطأ أثناء تفعيل الباقة."

    context.user_data.pop("packages_pending_flex", None)
    await send_message(
        update,
        user_id,
        msg,
        InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 تحويل انظمه", callback_data="packages_services")],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")],
        ]),
    )


async def convert14_confirm_screen(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    context.user_data["packages_convert14_confirm"] = True
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأكيد التحويل", callback_data="packages_convert14_confirm"),
        InlineKeyboardButton("❌ إلغاء", callback_data="packages_services"),
    ]])
    text = f"🔄 تحويل 14 قرش\n\n📱 الرقم: {user['phone']}\n📦 الباقة: ريح بالك كله ب14 قرش\n\n⚠️ هل تريد تنفيذ عملية التحويل؟"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await send_message(update, user_id, text, keyboard)


async def execute_convert14_service(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.user_data.get("packages_convert14_confirm"):
        await query_or_message(update, "⚠️ بيانات العملية انتهت. افتح الخدمة من جديد.")
        return
    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return
    lock = get_user_operation_lock(user_id)
    if lock.locked():
        await query_or_message(update, "⏳ فيه عملية أخرى شغالة على الحساب. استنى لحد ما تخلص.")
        return

    async with lock:
        await query_or_message(update, "⏳ جاري تحويل الرقم إلى باقة 14 قرش...")
        phone, token = user["phone"], _clean_bearer(user["access_token"])
        headers = build_base_headers({
            "api-host": "EligibleProductOfferingHost",
            "useCase": "Tarrifs",
            "Authorization": f"Bearer {token}",
            "api-version": "v2",
            "msisdn": phone,
        })
        try:
            r = await asyncio.to_thread(
                lambda: HTTP_SESSION.get(
                    "https://mobile.vodafone.com.eg/services/dxl/epo/eligibleProductOffering",
                    params={"customerAccountId": phone, "parts.customerAccount.type": "Consumer", "Accept-Language": "ar", "type": "Tarrifs"},
                    headers=headers,
                    timeout=30,
                    verify=False,
                )
            )
            if r.status_code != 200:
                raise RuntimeError(f"EPO status {r.status_code}")

            enc_product_id = tibco_id = tariff_id = rank = None
            raw_list = r.json()
            for item in raw_list if isinstance(raw_list, list) else []:
                for product in (item.get("parts") or {}).get("productOffering", []) or []:
                    if product.get("name") != "ريح بالك كله ب14 قرش":
                        continue
                    for id_item in product.get("id", []) or []:
                        if id_item.get("schemeName") == "EncProductID":
                            enc_product_id = id_item.get("value")
                        elif id_item.get("schemeID") == "ProductID":
                            tibco_id = id_item.get("value")
                        elif id_item.get("schemeID") == "TariffID":
                            tariff_id = id_item.get("value")
                    for ch in (product.get("specification") or {}).get("characteristicsValue", []) or []:
                        if ch.get("characteristicName") == "Rank":
                            rank = ch.get("value")
                    break
                if enc_product_id:
                    break

            if not enc_product_id:
                msg = "❌ باقة ريح بالك كله ب14 قرش غير متاحة على الخط حالياً."
            else:
                payload = {
                    "channel": {"name": "MobileApp"},
                    "orderItem": [{
                        "action": "add",
                        "id": tibco_id,
                        "itemPrice": [{"name": "OriginalPrice", "price": {"taxIncludedAmount": {"unit": "LE", "value": "0"}}}],
                        "product": {
                            "characteristic": [
                                {"name": "TariffRank", "value": str(rank or "1")},
                                {"name": "TariffID", "value": tariff_id or ""},
                                {"name": "Quota", "value": ""},
                                {"name": "Validity", "@type": "MONTH", "value": ""},
                                {"name": "InterventionFlag", "value": "0"},
                                {"name": "DestNoOfSeats", "value": ""},
                            ],
                            "encProductId": enc_product_id,
                            "productSpecification": [
                                {"id": "ConsumerType", "name": "Category"},
                                {"id": "0", "name": "RatePlanType"},
                                {"id": "Other", "name": "BundleType"},
                            ],
                            "relatedParty": [
                                {"id": phone, "name": "MSISDN", "@referredType": "prepaid", "role": "Subscriber"},
                                {"id": tariff_id or "470", "name": "TariffID", "@referredType": "prepaid", "role": "TariffID"},
                            ],
                        },
                        "eCode": 0,
                    }],
                    "@type": "Tariff",
                }
                post_headers = build_base_headers({
                    "api-host": "ProductOrderingManagement",
                    "useCase": "Tariff",
                    "Authorization": f"Bearer {token}",
                    "api-version": "v2",
                    "msisdn": phone,
                })
                rp = await asyncio.to_thread(
                    lambda: HTTP_SESSION.post("https://mobile.vodafone.com.eg/services/dxl/pom/productOrder", headers=post_headers, json=payload, timeout=30, verify=False)
                )
                if rp.status_code in (200, 201, 400):
                    QUICK_DASH_CACHE.pop(phone, None)
                    msg = f"✅ تم إرسال طلب التحويل إلى باقة 14 قرش بنجاح!\n\n📱 الرقم: {phone}\n📦 الباقة: ريح بالك كله ب14 قرش"
                else:
                    msg = f"❌ فشل التحويل - كود الخادم: {rp.status_code}"
        except requests.exceptions.Timeout:
            msg = "⏰ انتهت مهلة الاتصال. حاول مرة أخرى."
        except Exception as e:
            log_action(user_id, "CONVERT14_FAIL", str(e))
            msg = "❌ فشل في جلب أو تنفيذ تحويل 14 قرش."

    context.user_data.pop("packages_convert14_confirm", None)
    await send_message(
        update,
        user_id,
        msg,
        InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 تحويل انظمه", callback_data="packages_services")],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")],
        ]),
    )
# ================== 15. محرك تعليق دعوتين الخارق (VIP Anti-Ban + Mobile Only) ==================
sendonly_stats = {"total_success": 0, "total_attempts": 0, "user_logs": {}}
SENDONLY_STATS_FILE = os.path.join(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "."), "sendonly_stats.json")
# كل عنصر: (التوكن، وقت الانتهاء، رقم الـ Slot الحقيقي لبصمة الجهاز اللي اتسجل بيه التوكن)
SENDONLY_TOKEN_POOL: Dict[str, List[Tuple[str, datetime, int]]] = defaultdict(list)

# ترتيب أولوية البصمات: عائلات الأجهزة المُثبت نجاحها في سجلات النجاح أولاً ثم الباقي
# (slot 0 = البصمة الأساسية للرقم، slot 1+ = أجهزة إضافية)
SENDONLY_PROVEN_EXACT_MODELS = (
    "Realme RMX3630",
    "Vivo V2202",
    "OPPO CPH2473",
    "Infinix X6833B",
    "OPPO CPH2581",
    "Realme RMX3851",
    "Infinix X6851",
)
SENDONLY_PROVEN_BRANDS = ("OPPO", "Realme", "Infinix", "Vivo")
SENDONLY_SECONDARY_BRANDS = ("HONOR", "Xiaomi", "Google", "OnePlus", "Motorola", "Nokia")
SENDONLY_SLOT_SCAN_LIMIT = 64
SENDONLY_SLOT_IDS_CACHE: Dict[str, List[int]] = {}


def load_sendonly_stats() -> None:
    global sendonly_stats
    if os.path.exists(SENDONLY_STATS_FILE):
        try:
            with open(SENDONLY_STATS_FILE, "r", encoding="utf-8") as f:
                sendonly_stats = json.load(f)
        except Exception:
            pass


def save_sendonly_stats() -> None:
    try:
        with open(SENDONLY_STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(sendonly_stats, f, indent=4, ensure_ascii=False)
    except Exception:
        pass


load_sendonly_stats()

(
    SENDONLY_SELECT_OWNER,
    SENDONLY_OWNER_PASSWORD,
    SENDONLY_OWNER_NUM,
    SENDONLY_OWNER_PASS,
    SENDONLY_MEMBER_NUM,
    SENDONLY_PERCENTAGE,
    SENDONLY_COUNT,
    SENDONLY_MAX_ATTEMPTS,
) = range(20, 28)


def sendonly_slot_priority(model: str) -> int:
    """أولوية الموديل: الموديلات المُثبت نجاحها بالاسم ثم عائلاتها ثم الباقي (Samsung آخراً)."""
    name = (model or "").strip()
    if name in SENDONLY_PROVEN_EXACT_MODELS:
        return 0
    brand = name.split(" ", 1)[0] if name else ""
    if brand in SENDONLY_PROVEN_BRANDS:
        return 1
    if brand in SENDONLY_SECONDARY_BRANDS:
        return 2
    if brand == "Samsung":
        return 3
    return 4


def sendonly_slot_ids(owner_number: str) -> List[int]:
    """ترتيب Slotات البصمة لكل مالك حسب الأولوية (بدون تغيير رقم الـ Slot الحقيقي)."""
    cached = SENDONLY_SLOT_IDS_CACHE.get(owner_number)
    if cached is not None:
        return cached
    scored: List[Tuple[int, int]] = []
    for slot in range(SENDONLY_SLOT_SCAN_LIMIT):
        model = get_slot_fingerprint(owner_number, slot)["device_model"]
        scored.append((sendonly_slot_priority(model), slot))
    scored.sort(key=lambda item: (item[0], item[1]))
    ordered = [slot for _, slot in scored]
    SENDONLY_SLOT_IDS_CACHE[owner_number] = ordered
    return ordered


def sendonly_slot_id(owner_number: str, logical_index: int) -> int:
    """يحوّل الترتيب المنطقي (الأولوية) إلى رقم Slot حقيقي يُستخدم في الدخول والدعوة معاً."""
    ids = sendonly_slot_ids(owner_number)
    if not ids:
        return 0
    if 0 <= logical_index < len(ids):
        return ids[logical_index]
    return ids[logical_index % len(ids)]


def get_authorization_sendonly(
    number: str, password: str, slot_index: int = 0, cache_refresh: Optional[bool] = None
) -> dict:
    """
    تسجيل دخول تطبيق فقط ببصمة ثابتة للـ Slot (بدون Web Fallback) لضمان توافق التوكن مع بصمة الدعوة.
    - slot 0 هو البصمة الأساسية للرقم: توكنه هو اللي يتخزن في قاعدة البيانات (Refresh + باسورد + اسم).
    - باقي الـ Slots توكناتها للتعليق فقط ولا تلمس كاش الـ Refresh الأساسي للرقم.
    """
    slot_num = int(slot_index or 0)
    try:
        js = _login_app_sync(number, password, slot_num)
    except Exception as app_err:
        err_s = str(app_err)
        if ":429:" in err_s or ":403:" in err_s:
            return {"status": "rate_limit", "message": "حظر مؤقت من السيرفر"}
        if ":401:" in err_s or "invalid_grant" in err_s.lower():
            return {"status": "error", "message": "رقم الهاتف أو كلمة المرور غير صحيحة"}
        return {"status": "error", "message": err_s}

    token = js.get("access_token")
    exp_sec = int(js.get("expires_in", 900))
    if token:
        should_cache = (slot_num == 0) if cache_refresh is None else bool(cache_refresh)
        if should_cache:
            try:
                _cache_auth_result(number, js)  # حفظ الـ Refresh Token الأساسي لـ Slot 0
            except Exception:
                pass
        return {
            "status": "success",
            "token": "Bearer " + token,
            "expiry": now_cairo() + timedelta(seconds=max(60, exp_sec - 90)),
            "slot_id": slot_num,
        }
    return {"status": "error", "message": "لم يتم استلام التوكن"}


def sendonly_merge_pool(owner_number: str, new_entries: List[Tuple[str, datetime, int]]) -> None:
    """يدمج التوكنات الجديدة مع المخزن (مع استبعاد المنتهي وتكرار نفس الـ Slot) ويرتبها حسب أولوية الجهاز."""
    now = now_cairo()
    merged: Dict[int, Tuple[str, datetime, int]] = {}
    for tok, exp, sid in list(SENDONLY_TOKEN_POOL.get(owner_number, [])) + list(new_entries):
        if not tok or exp <= now:
            continue
        sid = int(sid or 0)
        if sid not in merged or exp > merged[sid][1]:
            merged[sid] = (tok, exp, sid)
    ordered = sorted(
        merged.values(),
        key=lambda item: (
            sendonly_slot_priority(get_slot_fingerprint(owner_number, item[2])["device_model"]),
            item[2],
        ),
    )
    SENDONLY_TOKEN_POOL[owner_number] = ordered


async def get_multiple_tokens_sendonly(
    owner_number: str, owner_password: str, count: int
) -> List[Tuple[str, int]]:
    """
    الدرع الذكي لمنع الحظر:
    1. يعيد استخدام التوكنات الصالحة المخزنة في الذاكرة بدلاً من تسجيل الدخول في كل محاولة.
    2. يكتفي بـ 3 إلى 4 توكنات قوية فقط مهما كان عدد الدعوات لتجنب Rate Limit على سيرفر Auth.
    3. كل توكن مربوط برقم الـ Slot الحقيقي اللي اتسجل بيه (موديلات السجلات الناجحة أولاً).
    """
    now = now_cairo()
    valid_cached = sorted(
        [(tok, exp, int(sid or 0)) for tok, exp, sid in SENDONLY_TOKEN_POOL.get(owner_number, []) if exp > now],
        key=lambda item: (
            sendonly_slot_priority(get_slot_fingerprint(owner_number, item[2])["device_model"]),
            item[2],
        ),
    )
    SENDONLY_TOKEN_POOL[owner_number] = valid_cached

    target_pool_size = min(max(3, count // 10), 4)
    if len(valid_cached) >= target_pool_size or not owner_password:
        return [(tok, sid) for tok, _, sid in valid_cached[:target_pool_size]]

    needed = target_pool_size - len(valid_cached)
    used_slots = {sid for _, _, sid in valid_cached}
    candidate_slots = [sid for sid in sendonly_slot_ids(owner_number) if sid not in used_slots]
    new_entries: List[Tuple[str, datetime, int]] = []
    attempts = 0
    max_attempts = min(len(candidate_slots), needed + 3)
    while len(new_entries) < needed and attempts < max_attempts:
        slot_id = candidate_slots[attempts]
        attempts += 1
        await asyncio.sleep(random.uniform(1.1, 1.8))  # فاصل آمن بين تسجيلات الدخول
        result = await asyncio.to_thread(get_authorization_sendonly, owner_number, owner_password, slot_id, False)
        if result["status"] == "success":
            new_entries.append((_clean_bearer(result["token"]), result["expiry"], slot_id))
        elif result["status"] == "rate_limit":
            break

    sendonly_merge_pool(owner_number, new_entries)
    return [(tok, sid) for tok, _, sid in SENDONLY_TOKEN_POOL[owner_number][:target_pool_size]]


async def send_invitation_mobile_aiohttp(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    owner_number: str,
    member_number: str,
    token: str,
    percentage: int,
    slot_idx: int,
    jitter_delay: float,
) -> dict:
    if jitter_delay > 0:
        await asyncio.sleep(jitter_delay)
    fp = get_slot_fingerprint(owner_number, slot_idx)
    # بصمة الجهاز كاملة من نفس الـ Slot اللي اتسجل بيه التوكن (نفس نجاح السجلات)
    headers = build_base_headers({
        "Authorization": f"Bearer {_clean_bearer(token)}",
        "msisdn": owner_number,
        **slot_fingerprint_headers(fp),
    })
    json_data = {
        "category": [
            {"listHierarchyId": "PackageID", "value": "523"},
            {"listHierarchyId": "TemplateID", "value": "47"},
            {"listHierarchyId": "TierID", "value": "523"},
        ],
        "parts": {
            "characteristicsValue": {
                "characteristicsValue": [{"characteristicName": "quotaDist1", "type": "percentage", "value": str(percentage)}]
            },
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_number}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_number}], "type": "Member"},
            ],
        },
        "type": "SendInvitation",
    }
    async with sem:
        try:
            async with session.post(
                "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
                headers=headers,
                json=json_data,
                proxy=PROXY_URL if PROXY_URL else None,
                timeout=14,
            ) as resp:
                return {
                    "success": resp.status in (200, 201),
                    "status_code": resp.status,
                    "source": "mobile",
                    "slot_id": slot_idx,
                }
        except Exception as e:
            return {
                "success": False,
                "status_code": 0,
                "source": "mobile",
                "slot_id": slot_idx,
                "error": str(e),
            }


async def send_invites_batch(
    owner_number: str, member_number: str, tokens: List[Tuple[str, int]], percentage: int, count: int
) -> List[dict]:
    """
    كل الطلبات (100%) عبر سيرفر تطبيق الموبايل بنفس البيلود والهيدرز الناجحة في السجلات:
    - tokens: قائمة (توكن، رقم Slot الحقيقي) لضمان تطابق البصمة مع التوكن.
    - أول موجة (طلب لكل Slot مختلف) تنطلق فوراً بفارق 0ms، وكل موجة إضافية تتأخر 20ms
      لتقليل تصادم الـ WAF مع الحفاظ على السرعة والتوازي (سقف 16 طلب متزامن).
    """
    if not tokens:
        return []
    session = await get_aiohttp_session()
    sem = asyncio.Semaphore(16)
    tasks = []
    pool_len = len(tokens)
    for i in range(count):
        token, fingerprint_slot = tokens[i % pool_len]
        wave = i // pool_len
        jitter = wave * 0.02
        tasks.append(
            send_invitation_mobile_aiohttp(
                session, sem, owner_number, member_number, token, percentage, fingerprint_slot, jitter
            )
        )
    results = await asyncio.gather(*tasks, return_exceptions=True)
    return [{"success": False, "status_code": 0, "error": str(r)} if isinstance(r, Exception) else r for r in results]


def remove_member_sendonly(
    owner_number: str, token: str, member_number: str, slot_id: int = 0
) -> bool:
    fp = get_slot_fingerprint(owner_number, slot_id or 0)
    headers = build_base_headers({
        "Authorization": f"Bearer {_clean_bearer(token)}",
        "msisdn": owner_number,
        **slot_fingerprint_headers(fp),
    })
    payload = {
        "category": [{"listHierarchyId": "TemplateID", "value": "47"}],
        "createdBy": {"value": "MobileApp"},
        "parts": {
            "characteristicsValue": {
                "characteristicsValue": [
                    {"characteristicName": "Disconnect", "value": "0"},
                    {"characteristicName": "LastMemberDeletion", "value": "1"},
                ]
            },
            "member": [
                {"id": [{"schemeName": "MSISDN", "value": owner_number}], "type": "Owner"},
                {"id": [{"schemeName": "MSISDN", "value": member_number}], "type": "Member"},
            ],
        },
        "type": "FamilyRemoveMember",
    }
    try:
        r = WEB_HTTP_SESSION.patch(
            "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
            headers=headers,
            json=payload,
            timeout=15,
            verify=False,
        )
        if r.status_code in (200, 201):
            return True
        return (
            HTTP_SESSION.post(
                "https://mobile.vodafone.com.eg/services/dxl/cg/customerGroupAPI/customerGroup",
                headers=headers,
                json=payload,
                timeout=15,
                verify=False,
            ).status_code
            in (200, 201)
        )
    except Exception:
        return False


async def _sendonly_cleanup_member(
    owner_number: str, member_number: str, tokens: List[Tuple[str, int]]
) -> bool:
    """تنظيف الدعوة الفردية/المعلقة باستخدام أول توكن صالح (مع تجربة أكثر من Slot عند الفشل)."""
    for token, slot_id in tokens[:3]:
        try:
            if await asyncio.to_thread(remove_member_sendonly, owner_number, token, member_number, slot_id):
                return True
        except Exception:
            pass
        try:
            if await cancel_invitation(_clean_bearer(token), owner_number, member_number, slot_id=slot_id):
                return True
        except Exception:
            pass
    return False


async def persist_sendonly_account(
    user_id: int,
    owner: str,
    token: str,
    expiry: datetime,
    password: Optional[str] = None,
) -> str:
    """يحفظ الحساب كاملاً في قاعدة البيانات (توكن + Refresh + باسورد + رقم + اسم) ويرجع اسم الحساب."""
    fallback = get_saved_account_name(user_id, owner) or "صديقي"
    acc_name = fallback
    try:
        acc_name = await fetch_vodafone_customer_name(token, owner, fallback)
    except Exception:
        pass
    save_account_credentials(
        user_id, owner, token, expiry, password=password, account_name=acc_name, make_active=False
    )
    return acc_name


async def _ensure_canonical_slot0_session(
    user_id: int, owner: str, saved_pass: Optional[str]
) -> Tuple[Optional[Tuple[str, datetime, int]], str, bool]:
    """
    يضمن وجود جلسة تطبيق صالحة للـ Slot 0 (البصمة الأساسية للرقم) محفوظة في قاعدة البيانات:
    1) توكن تطبيق صالح محفوظ → يُستخدم كما هو.
    2) Refresh Token صالح → تجديد تلقائي.
    3) كلمة المرور المحفوظة → دخول تطبيق مباشر على Slot 0 وحفظ الحساب كاملاً.
    يرجع (seed, status, fresh_login) حيث fresh_login=True لو تم تسجيل دخول جديد الآن.
    """
    now = now_cairo()
    rec = get_token_record(user_id, owner) or {}
    app_client = rec.get("auth_client") or VF_APP_CLIENT_ID

    # 1) توكن تطبيق صالح محفوظ (Slot 0)
    if (
        rec.get("token")
        and rec.get("expiry")
        and rec["expiry"] > now + timedelta(seconds=30)
        and app_client != "website"
    ):
        return (_clean_bearer(rec["token"]), rec["expiry"], 0), "ready", False

    # 2) تجديد بالـ Refresh Token المحفوظ (بدون تحويل لويب)
    if rec.get("refresh_token") and app_client != "website":
        r_exp = rec.get("refresh_expiry")
        if r_exp is None or now < r_exp:
            try:
                tok, exp = await refresh_vodafone_token(owner, rec["refresh_token"], app_client)
                save_token(user_id, owner, tok, exp)
                save_number(user_id, owner, get_saved_account_name(user_id, owner))
                return (_clean_bearer(tok), exp, 0), "ready", False
            except Exception as e:
                log_action(user_id, "SENDONLY_REFRESH_FAIL", f"{owner}: {e}")

    # 3) دخول تطبيق تلقائي بكلمة المرور المحفوظة على Slot 0 (لحفظ الـ Refresh الأساسي)
    if saved_pass:
        res = await asyncio.to_thread(get_authorization_sendonly, owner, saved_pass, 0)
        if res["status"] == "success":
            tok, exp = _clean_bearer(res["token"]), res["expiry"]
            await persist_sendonly_account(user_id, owner, tok, exp, password=None)
            save_password(user_id, owner, saved_pass, PASSWORD_SAVE_HOURS)
            return (tok, exp, 0), "ready", True
        if res["status"] == "rate_limit":
            return None, "rate_limit", False
        return None, "need_password", False

    return None, "need_password", False


async def prepare_sendonly_owner_session(user_id: int, owner: str) -> Tuple[bool, str]:
    """
    يجهّز جلسة المالك لتعليق الدعوتين بدون طلب كلمة مرور لو الحساب محفوظ:
    1) يضمن جلسة Slot 0 الصالحة في قاعدة البيانات (توكن / Refresh / كلمة مرور محفوظة) للدخول التلقائي.
    2) يبدأ مخزن التوكنات بأعلى Slot أولوية (الموديلات المُثبت نجاحها) مع الحفاظ على ربط كل توكن بالـ Slot بتاعه.
    يرجع (ready, reason) و reason واحدة من: ready / need_password / rate_limit
    """
    saved_pass = get_saved_password(user_id, owner)
    canonical, status, fresh_login = await _ensure_canonical_slot0_session(user_id, owner, saved_pass)
    if status == "rate_limit":
        return False, "rate_limit"
    if canonical is None:
        return False, "need_password"

    top_slot = sendonly_slot_id(owner, 0)
    pool_seed: Tuple[str, datetime, int] = canonical
    if saved_pass:
        save_password(user_id, owner, saved_pass, PASSWORD_SAVE_HOURS)  # تجديد مدة حفظ الباسورد
        if top_slot == 0:
            pool_seed = canonical
        else:
            if fresh_login:
                await asyncio.sleep(random.uniform(1.1, 1.8))  # فاصل آمن بعد دخول Slot 0
            res = await asyncio.to_thread(get_authorization_sendonly, owner, saved_pass, top_slot, False)
            if res["status"] == "success":
                pool_seed = (_clean_bearer(res["token"]), res["expiry"], top_slot)
            else:
                # فشل تسجيل Slot إضافي مؤقتاً (Rate Limit أو غيره): نكمل بجلسة Slot 0 الصالحة
                pool_seed = canonical

    sendonly_merge_pool(owner, [pool_seed])
    return True, "ready"


async def sendonly_login_with_password(user_id: int, owner: str, password: str) -> Tuple[str, str]:
    """
    تسجيل الدخول الموحد عند إدخال كلمة المرور (مرة واحدة فقط):
    1) دخول Slot 0 (البصمة الأساسية) وحفظ الحساب كاملاً: توكن + Refresh + باسورد + رقم + اسم.
    2) دخول أعلى Slot أولوية (موديلات النجاح) لبدء مخزن التوكنات مباشرة.
    """
    slot0 = await asyncio.to_thread(get_authorization_sendonly, owner, password, 0)
    if slot0["status"] != "success":
        return slot0["status"], slot0.get("message", "فشل تسجيل الدخول")

    tok0 = _clean_bearer(slot0["token"])
    exp0 = slot0["expiry"]
    await persist_sendonly_account(user_id, owner, tok0, exp0, password=password)

    top_slot = sendonly_slot_id(owner, 0)
    seeds: List[Tuple[str, datetime, int]] = []
    if top_slot == 0:
        seeds.append((tok0, exp0, 0))
    else:
        await asyncio.sleep(random.uniform(1.1, 1.8))
        top_res = await asyncio.to_thread(get_authorization_sendonly, owner, password, top_slot, False)
        if top_res["status"] == "success":
            seeds.append((_clean_bearer(top_res["token"]), top_res["expiry"], top_slot))
        else:
            seeds.append((tok0, exp0, 0))
    sendonly_merge_pool(owner, seeds)
    return "success", ""


async def sendonly_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    is_cb = update.callback_query is not None
    if not await require_subscription_or_free(update, context, is_callback=is_cb, query=update.callback_query if is_cb else None):
        return ConversationHandler.END

    keyboard = []
    current = get_user(user_id)
    if current:
        curr_name = current.get("account_name", "")
        curr_label = f"📱 الجلسة الحالية: {current['phone']}"
        if curr_name and curr_name not in GENERIC_ACCOUNT_NAMES:
            curr_label += f" ({curr_name})"
        keyboard.append([InlineKeyboardButton(curr_label, callback_data="sendonly_use_current")])

    for num in get_saved_numbers(user_id):
        if not current or num != current["phone"]:
            acc_name = get_saved_account_name(user_id, num)
            lbl = f"📞 {num}" + (f" ({acc_name})" if acc_name and acc_name not in GENERIC_ACCOUNT_NAMES else "")
            if has_saved_account_credentials(user_id, num):
                lbl += " 🔑"
            keyboard.append([InlineKeyboardButton(lbl, callback_data=f"sendonly_owner_{num}")])

    keyboard.append([InlineKeyboardButton("➕ إدخال رقم جديد يدوياً", callback_data="sendonly_manual")])
    keyboard.append([InlineKeyboardButton("🔙 العودة للقائمة الرئيسية", callback_data="main_menu")])

    text = (
        "🚀 **نظام تعليق الدعوتين الخارق (VIP Anti-Ban)** 🚀\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🛡️ **المميزات الهندسية:**\n"
        "• كل الدعوات عبر سيرفر تطبيق الموبايل فقط (بدون ويب)\n"
        "• تسجيل دخول التطبيق ببصمة Slot ثابتة ومطابقة للتوكن\n"
        "• بصمة جهاز محدثة وتوزيع ذكي للطلبات (Micro-Jitter)\n"
        f"• تحكم كامل في عدد المحاولات (من 1 حتى {MAX_SENDONLY_ATTEMPTS} محاولة)\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🔐 **أولاً: اختر رقم المالك:**"
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
    else:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
    return SENDONLY_SELECT_OWNER


async def sendonly_back_to_main(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
    await show_main_menu(update, update.effective_user.id, context)
    return ConversationHandler.END


async def sendonly_select_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    data, user_id = query.data, query.from_user.id

    if data == "sendonly_use_current":
        current = get_user(user_id)
        if not current:
            await query.edit_message_text("❌ لا توجد جلسة نشطة.", parse_mode=None)
            return await sendonly_menu(update, context)
        owner = current["phone"]
        context.user_data["sendonly_owner"] = owner
        context.user_data.pop("sendonly_owner_password", None)
        await query.edit_message_text(f"🔄 جاري تجهيز جلسة الرقم {owner} تلقائياً...", parse_mode=None)
        ready, reason = await prepare_sendonly_owner_session(user_id, owner)
        if ready:
            saved_pass = get_saved_password(user_id, owner)
            if saved_pass:
                context.user_data["sendonly_owner_password"] = saved_pass
            await query.edit_message_text(
                f"✅ تم استخدام الجلسة الحالية للرقم {owner} (دخول تلقائي بدون باسورد)\n📱 أرسل رقم العضو:",
                parse_mode=None,
            )
            return SENDONLY_MEMBER_NUM
        if reason == "rate_limit":
            await query.edit_message_text(
                "⏳ السيرفر رافض تسجيل الدخول مؤقتاً (Rate Limit). استنى دقيقة وجرب تاني من /sendonly.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
                parse_mode=None,
            )
            return ConversationHandler.END
        await query.edit_message_text(f"🔐 أدخل كلمة مرور الرقم {owner} (مرة واحدة فقط، وهنحفظ الحساب للدخول التلقائي بعد كده):", parse_mode=None)
        return SENDONLY_OWNER_PASSWORD

    if data.startswith("sendonly_owner_"):
        phone = data[len("sendonly_owner_") :]
        context.user_data["sendonly_owner"] = phone
        context.user_data.pop("sendonly_owner_password", None)
        await query.edit_message_text(f"🔄 جاري التحقق من الحساب المحفوظ للرقم {phone}...", parse_mode=None)
        ready, reason = await prepare_sendonly_owner_session(user_id, phone)
        if ready:
            saved_pass = get_saved_password(user_id, phone)
            if saved_pass:
                context.user_data["sendonly_owner_password"] = saved_pass
            await query.edit_message_text(
                f"✅ تم اختيار الرقم {phone} (دخول تلقائي بدون باسورد)\n📱 أرسل رقم العضو:",
                parse_mode=None,
            )
            return SENDONLY_MEMBER_NUM
        if reason == "rate_limit":
            await query.edit_message_text(
                "⏳ السيرفر رافض تسجيل الدخول مؤقتاً (Rate Limit). استنى دقيقة وجرب تاني من /sendonly.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]]),
                parse_mode=None,
            )
            return ConversationHandler.END
        await query.edit_message_text(f"🔐 أدخل كلمة مرور الرقم {phone} (مرة واحدة فقط، وهنحفظ الحساب للدخول التلقائي بعد كده):", parse_mode=None)
        return SENDONLY_OWNER_PASSWORD

    if data == "sendonly_manual":
        await query.edit_message_text("📱 أرسل رقم المالك (مثال: 01012345678):", parse_mode=None)
        return SENDONLY_OWNER_NUM

    return SENDONLY_SELECT_OWNER


async def sendonly_owner_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    password = update.message.text.strip()
    owner, user_id = context.user_data["sendonly_owner"], update.effective_user.id
    await safe_delete_message(update.message)
    status, err_msg = await sendonly_login_with_password(user_id, owner, password)
    if status != "success":
        if status == "rate_limit":
            await update.effective_chat.send_message("⏳ السيرفر رافض تسجيل الدخول مؤقتاً (Rate Limit). استنى دقيقة وجرب تاني من /sendonly.")
            return ConversationHandler.END
        await update.effective_chat.send_message("❌ فشل تسجيل الدخول. راجع كلمة المرور وحاول مرة أخرى.")
        return await sendonly_menu(update, context)
    context.user_data["sendonly_owner_password"] = password
    await update.effective_chat.send_message(
        "✅ تم تسجيل الدخول وحفظ الحساب في قاعدة البيانات (دخول تلقائي بعد كده بدون باسورد).\n📱 الآن أرسل رقم العضو:"
    )
    return SENDONLY_MEMBER_NUM


async def sendonly_owner_num_manual(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = _normalize_arabic_digits(update.message.text)
    valid, msg = validate_phone(text)
    if not valid:
        await update.message.reply_text(f"{msg}\nأعد إرسال رقم المالك:", parse_mode=None)
        return SENDONLY_OWNER_NUM
    user_id = update.effective_user.id
    context.user_data["sendonly_owner"] = text
    context.user_data.pop("sendonly_owner_password", None)
    status_msg = await update.message.reply_text("🔄 جاري فحص الحساب المحفوظ...", parse_mode=None)
    ready, reason = await prepare_sendonly_owner_session(user_id, text)
    if ready:
        saved_pass = get_saved_password(user_id, text)
        if saved_pass:
            context.user_data["sendonly_owner_password"] = saved_pass
        ready_text = (
            f"✅ تم التعرف على الرقم {text} وتسجيل الدخول تلقائياً بدون باسورد.\n"
            f"📱 الآن أرسل رقم العضو:"
        )
        try:
            await status_msg.edit_text(ready_text, parse_mode=None)
        except Exception:
            await update.effective_chat.send_message(ready_text, parse_mode=None)
        return SENDONLY_MEMBER_NUM
    if reason == "rate_limit":
        rate_text = "⏳ السيرفر رافض تسجيل الدخول مؤقتاً (Rate Limit). استنى دقيقة وجرب تاني من /sendonly."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")]])
        try:
            await status_msg.edit_text(rate_text, reply_markup=kb, parse_mode=None)
        except Exception:
            await update.effective_chat.send_message(rate_text, reply_markup=kb, parse_mode=None)
        return ConversationHandler.END
    prompt_text = "🔐 أدخل كلمة مرور المالك (مرة واحدة فقط، وهنحفظ الحساب للدخول التلقائي بعد كده):"
    try:
        await status_msg.edit_text(prompt_text, parse_mode=None)
    except Exception:
        await update.effective_chat.send_message(prompt_text, parse_mode=None)
    return SENDONLY_OWNER_PASS


async def sendonly_owner_pass_manual(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    password = update.message.text.strip()
    owner, user_id = context.user_data["sendonly_owner"], update.effective_user.id
    await safe_delete_message(update.message)
    status, err_msg = await sendonly_login_with_password(user_id, owner, password)
    if status != "success":
        if status == "rate_limit":
            await update.effective_chat.send_message("⏳ السيرفر رافض تسجيل الدخول مؤقتاً (Rate Limit). استنى دقيقة وجرب تاني من /sendonly.")
        else:
            await update.effective_chat.send_message("❌ فشل تسجيل الدخول. حاول مرة أخرى عبر /sendonly.")
        return ConversationHandler.END
    context.user_data["sendonly_owner_password"] = password
    await update.effective_chat.send_message(
        "✅ تم تسجيل الدخول وحفظ الحساب في قاعدة البيانات (دخول تلقائي بعد كده بدون باسورد).\n📱 الآن أرسل رقم العضو:"
    )
    return SENDONLY_MEMBER_NUM


async def sendonly_member_number(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = _normalize_arabic_digits(update.message.text)
    valid, msg = validate_phone(text)
    if not valid:
        await update.message.reply_text(f"{msg}\nأعد إرسال رقم العضو:", parse_mode=None)
        return SENDONLY_MEMBER_NUM
    if text == context.user_data.get("sendonly_owner"):
        await update.message.reply_text("❌ رقم العضو لا يمكن أن يساوي رقم المالك. أرسل رقماً آخر:", parse_mode=None)
        return SENDONLY_MEMBER_NUM
    context.user_data["sendonly_member"] = text
    await update.message.reply_text(
        "📊 اختر نسبة الدعوة:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("10% (1300 فليكس)", callback_data="sendonly_perc_10")],
            [InlineKeyboardButton("20% (2600 فليكس)", callback_data="sendonly_perc_20")],
            [InlineKeyboardButton("40% (5200 فليكس)", callback_data="sendonly_perc_40")],
            [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
        ]),
        parse_mode=None,
    )
    return SENDONLY_PERCENTAGE


async def sendonly_percentage_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["sendonly_percentage"] = 10 if query.data == "sendonly_perc_10" else 20 if query.data == "sendonly_perc_20" else 40
    await query.edit_message_text(
        "⚡ اختر عدد الدعوات في كل محاولة (يُنصح بـ 10 أو 20 لأعلى سرعة وأمان):",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("10 دعوات (آمن وسريع)", callback_data="sendonly_cnt_10"),
                InlineKeyboardButton("20 دعوة (موصى به 🔥)", callback_data="sendonly_cnt_20"),
            ],
            [
                InlineKeyboardButton("30 دعوة", callback_data="sendonly_cnt_30"),
                InlineKeyboardButton("50 دعوة", callback_data="sendonly_cnt_50"),
            ],
            [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
        ]),
        parse_mode=None,
    )
    return SENDONLY_COUNT


async def sendonly_count_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    context.user_data["sendonly_count"] = int(query.data.split("_")[-1])
    await query.edit_message_text(
        f"🔢 اختر عدد المحاولات المطلوبة (الحد الأقصى {MAX_SENDONLY_ATTEMPTS} محاولة):\n"
        f"• اختر من الأزرار السريعة أدناه، أو اكتب أي رقم يدوياً من 1 إلى {MAX_SENDONLY_ATTEMPTS}.",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("3 محاولات", callback_data="sendonly_att_3"),
                InlineKeyboardButton("5 محاولات (موصى به ⚡)", callback_data="sendonly_att_5"),
            ],
            [
                InlineKeyboardButton("10 محاولات", callback_data="sendonly_att_10"),
                InlineKeyboardButton(f"{MAX_SENDONLY_ATTEMPTS} محاولة (الحد الأقصى 🔥)", callback_data=f"sendonly_att_{MAX_SENDONLY_ATTEMPTS}"),
            ],
            [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
        ]),
        parse_mode=None,
    )
    return SENDONLY_MAX_ATTEMPTS


async def _launch_sendonly_task(update: Update, context: ContextTypes.DEFAULT_TYPE, max_attempts: int) -> int:
    max_attempts = max(1, min(int(max_attempts), MAX_SENDONLY_ATTEMPTS))
    user_id = update.effective_user.id
    owner_number = context.user_data.get("sendonly_owner")
    owner_password = (context.user_data.get("sendonly_owner_password") or "").strip()
    if not owner_password and owner_number:
        owner_password = get_saved_password(user_id, owner_number) or ""
    member_number = context.user_data.get("sendonly_member")
    percentage = context.user_data.get("sendonly_percentage", 10)
    count = context.user_data.get("sendonly_count", 20)
    chat_id = update.effective_chat.id

    now = now_cairo()
    has_valid_pool = bool(
        owner_number and any(exp > now for _, exp, _ in SENDONLY_TOKEN_POOL.get(owner_number, []))
    )
    if not owner_number or not member_number or (not owner_password and not has_valid_pool):
        msg = "❌ بيانات العملية غير مكتملة. أعد المحاولة من /sendonly."
        if update.callback_query:
            await update.callback_query.edit_message_text(msg, parse_mode=None)
        else:
            await update.message.reply_text(msg, parse_mode=None)
        return ConversationHandler.END

    context.user_data["sendonly_owner_password"] = owner_password
    prev_stop = context.user_data.get("sendonly_stop_event")
    if prev_stop and not prev_stop.is_set():
        prev_stop.set()

    start_text = (
        f"✅ تم تفعيل الدرع المضاد للحظر (Anti-Ban).\n"
        f"🚀 بدء تعليق الدعوتين للرقم {member_number}\n"
        f"📊 النسبة: {percentage}% | الدفعة: {count} دعوة | الحد الأقصى: {max_attempts} محاولة"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(start_text, parse_mode=None)
    else:
        await update.message.reply_text(start_text, parse_mode=None)

    await context.bot.send_message(
        chat_id=chat_id,
        text="يمكنك إيقاف العملية في أي لحظة بالضغط على الزر أدناه.",
        reply_markup=ReplyKeyboardMarkup([[KeyboardButton("⏹️ إيقاف العملية")]], resize_keyboard=True),
    )
    asyncio.create_task(
        run_sendonly_process(update, context, owner_number, owner_password, member_number, percentage, count, max_attempts)
    )
    return ConversationHandler.END


async def sendonly_attempts_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    return await _launch_sendonly_task(update, context, int(query.data.split("_")[-1]))


async def sendonly_attempts_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = _normalize_arabic_digits(update.message.text)
    if not raw.isdigit() or not (1 <= int(raw) <= MAX_SENDONLY_ATTEMPTS):
        await update.message.reply_text(f"⚠️ أرسل رقماً صحيحاً بين 1 و {MAX_SENDONLY_ATTEMPTS}:", parse_mode=None)
        return SENDONLY_MAX_ATTEMPTS
    return await _launch_sendonly_task(update, context, int(raw))


async def run_sendonly_process(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    owner_number: str,
    owner_password: str,
    member_number: str,
    percentage: int,
    count: int,
    max_attempts: int = MAX_SENDONLY_ATTEMPTS,
) -> None:
    user_id = update.effective_user.id
    max_attempts = max(1, min(int(max_attempts), MAX_SENDONLY_ATTEMPTS))
    stop_event = asyncio.Event()
    context.user_data["sendonly_stop_event"] = stop_event
    chat_id = update.effective_chat.id

    stop_inline_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏹️ إيقاف فوري", callback_data="sendonly_stop_btn")]])
    status_msg = await context.bot.send_message(
        chat_id=chat_id,
        text=f"🔄 جاري تهيئة مخزن التوكنات الذكي... (الحد الأقصى: {max_attempts} محاولة)",
        reply_markup=stop_inline_kb,
        parse_mode=None,
    )

    async def update_status(text: str, reply_markup: Optional[InlineKeyboardMarkup] = stop_inline_kb):
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=status_msg.message_id, text=text, reply_markup=reply_markup, parse_mode=None
            )
        except Exception:
            pass

    attempt = 1
    succeeded = False
    aborted_no_session = False

    while attempt <= max_attempts and not stop_event.is_set():
        bar = progress_bar(attempt, max_attempts)
        await update_status(f"🔄 المحاولة {attempt} من {max_attempts}\n📈 التقدم: {bar}\n🛡️ تجهيز التوكنات المحمية...")
        if not owner_password:
            owner_password = get_saved_password(user_id, owner_number) or ""
        tokens = await get_multiple_tokens_sendonly(owner_number, owner_password, count)
        if not tokens:
            if not owner_password:
                aborted_no_session = True
                break
            await update_status(f"⚠️ المحاولة {attempt} من {max_attempts}: تهدئة استباقية لحماية الخط...\n⏳ انتظار 10 ثوانٍ...")
            await asyncio.sleep(10)
            attempt += 1
            continue

        await update_status(
            f"🔄 المحاولة {attempt} من {max_attempts}\n📈 التقدم: {bar}\n"
            f"✅ التوكنات جاهزة ({len(tokens)} جلسات موثوقة)\n📡 إطلاق {count} دعوة تطبيق متزامنة بنسبة {percentage}%..."
        )
        results = await send_invites_batch(owner_number, member_number, tokens, percentage, count)
        successful = sum(1 for r in results if r.get("success"))
        rate_limited_hits = sum(1 for r in results if r.get("status_code") in (429, 403))

        if any(r.get("status_code") == 401 for r in results):
            SENDONLY_TOKEN_POOL.pop(owner_number, None)

        # التحقق الفعلي من وجود دعوتين معلقتين: بجميع التوكنات (مع بصمة كل Slot) + محاولتي فحص
        is_verified = False
        for probe_wait in (1.2, 1.6):
            try:
                await asyncio.sleep(probe_wait)
                for tok, slot_id in tokens[:4]:
                    try:
                        member_data = await get_family_members(_clean_bearer(tok), owner_number, slot_id=slot_id)
                    except Exception:
                        continue
                    pending_for_member = [p for p in member_data.get("pending", []) if p["phone"] == member_number]
                    if pending_for_member and pending_for_member[0].get("count", 0) >= 2:
                        is_verified = True
                        break
            except Exception:
                pass
            if is_verified:
                break

        if is_verified:
            succeeded = True
            if context and context.user_data is not None:
                rm = context.user_data.setdefault("rocket_members", [])
                if member_number not in rm:
                    rm.append(member_number)
            success_message = (
                f"🎉 تم تعليق الدعوتين بنجاح للرقم {member_number} في المحاولة {attempt} من {max_attempts}! 🚀\n"
                f"✅ الفحص الفعلي للعائلة أكد وجود دعوتين معلقتين جاهزتين.\n\n"
            )
            for i, r in enumerate(results[:6]):
                src = "📱 سيرفر تطبيق"
                success_message += f"{src} {i + 1} ➡️ {'✅' if r.get('success') else '❌'}\n"
            done_kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 إدارة العائلة", callback_data="show_family")],
                [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
            ])
            await update_status(success_message, reply_markup=done_kb)
            sendonly_stats["total_success"] += 1
            sendonly_stats["total_attempts"] += 1
            sendonly_stats["user_logs"].setdefault(str(user_id), {"success": 0, "attempts": 0})["success"] += 1
            sendonly_stats["user_logs"][str(user_id)]["attempts"] += 1
            save_sendonly_stats()
            break

        if attempt >= max_attempts:
            if tokens:
                await asyncio.sleep(1.5)
                await _sendonly_cleanup_member(owner_number, member_number, tokens)
            attempt += 1
            break

        await update_status(
            f"📊 نتائج المحاولة {attempt} من {max_attempts}: استجابت {successful}/{count} دعوات.\n"
            f"📈 التقدم: {bar}\n🧹 جاري تنظيف الدعوة الفردية والاستعداد للمحاولة التالية..."
        )
        if tokens:
            for delay in (2.5, 4.0):
                if stop_event.is_set():
                    break
                await asyncio.sleep(delay)
                if await _sendonly_cleanup_member(owner_number, member_number, tokens):
                    break

        await asyncio.sleep(8 if rate_limited_hits > 0 else 4)
        attempt += 1

    final_kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔁 محاولة جديدة", callback_data="sendonly_menu")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="main_menu")],
    ])
    if stop_event.is_set() and not succeeded:
        await update_status(f"⏹️ تم إيقاف العملية بعد المحاولة {min(attempt, max_attempts)} من {max_attempts}.", reply_markup=final_kb)
        sendonly_stats["total_attempts"] += 1
        save_sendonly_stats()
    elif aborted_no_session and not succeeded:
        await update_status(
            f"❌ لا توجد جلسة صالحة محفوظة للرقم {owner_number}. أعد تسجيل الدخول من /sendonly لحفظ الحساب.",
            reply_markup=final_kb,
        )
        sendonly_stats["total_attempts"] += 1
        save_sendonly_stats()
    elif not succeeded:
        await update_status(
            f"⏱️ اكتمل العدد المحدد ({max_attempts} محاولة) للرقم {member_number} دون تأكيد تعليق الدعوتين.\n"
            f"🧹 تم تنظيف الدعوة الفردية تلقائياً.",
            reply_markup=final_kb,
        )
        sendonly_stats["total_attempts"] += 1
        save_sendonly_stats()

    await context.bot.send_message(chat_id=chat_id, text="ℹ️ انتهت عملية تعليق الدعوتين.", reply_markup=ReplyKeyboardRemove())
    context.user_data.pop("sendonly_stop_event", None)


async def stop_sendonly_process(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    stop_event = context.user_data.get("sendonly_stop_event")
    if stop_event and not stop_event.is_set():
        stop_event.set()
        await update.message.reply_text("⏹️ تم إرسال طلب إيقاف العملية...", reply_markup=ReplyKeyboardRemove())
    else:
        await update.message.reply_text("ℹ️ لا توجد عملية 'تعليق دعوتين' جارية حالياً.", reply_markup=ReplyKeyboardRemove())


async def sendonly_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    await update.message.reply_text(
        f"📊 إحصائيات تعليق دعوتين\n\n✅ عمليات ناجحة: {sendonly_stats['total_success']}\n🔄 إجمالي المحاولات: {sendonly_stats['total_attempts']}"
    )


async def reset_sendonly_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    global sendonly_stats
    sendonly_stats = {"total_success": 0, "total_attempts": 0, "user_logs": {}}
    save_sendonly_stats()
    await update.message.reply_text("✅ تم تصفير إحصائيات تعليق دعوتين.")


# ================== 16. لوحة تحكم الأدمن ==================
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not is_admin(user_id):
        if update.message:
            await update.message.reply_text("⛔ غير مصرح.")
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 إحصائيات البوت", callback_data="admin_stats")],
        [InlineKeyboardButton("👥 قائمة المستخدمين", callback_data="admin_users")],
        [InlineKeyboardButton("📢 بث رسالة جماعية", callback_data="admin_broadcast")],
        [InlineKeyboardButton("🎟️ إدارة الاشتراكات", callback_data="admin_subs_menu")],
        [InlineKeyboardButton("👑 إدارة الأدمن", callback_data="admin_manage_admins")],
        [InlineKeyboardButton("🔧 إعدادات البوت", callback_data="admin_settings")],
        [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="main_menu")],
    ])
    text = "👑 **لوحة تحكم الأدمن الرئيسية** 👑\n━━━━━━━━━━━━━━━━━━━━\nأهلاً بك يا هندسة. اختر القسم:"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard, parse_mode="Markdown")
    else:
        await update.message.reply_text(text, reply_markup=keyboard, parse_mode="Markdown")


async def admin_subs_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id if query else update.effective_user.id):
        return
    mode_status = "مجاني 🔓" if is_free_mode() else "مدفوع 🔒"
    text = f"🎟️ **إدارة الاشتراكات**\n━━━━━━━━━━━━━━━━━━━━\n📌 وضع البوت الحالي: {mode_status}"
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ إضافة اشتراك", callback_data="admin_add_sub")],
        [InlineKeyboardButton("➖ إلغاء اشتراك", callback_data="admin_remove_sub")],
        [InlineKeyboardButton("📋 المشتركون النشطون", callback_data="admin_list_subs")],
        [InlineKeyboardButton(f"⚙️ تبديل الوضع (الحالي: {mode_status})", callback_data="admin_toggle_mode")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="admin_back")],
    ])
    if query:
        try:
            await query.edit_message_text(text, reply_markup=keyboard, parse_mode="Markdown")
        except Exception as e:
            if "Message is not modified" not in str(e):
                raise
    else:
        await update.message.reply_text(text, reply_markup=keyboard, parse_mode="Markdown")


async def admin_manage_admins(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ إضافة أدمن", callback_data="admin_add_admin")],
        [InlineKeyboardButton("➖ إزالة أدمن", callback_data="admin_remove_admin")],
        [InlineKeyboardButton("📋 قائمة الأدمن", callback_data="admin_list_admins")],
        [InlineKeyboardButton("🔙 رجوع", callback_data="admin_back")],
    ])
    await query.edit_message_text("👑 **إدارة الأدمن**", reply_markup=keyboard, parse_mode="Markdown")


async def admin_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    await query.edit_message_text(
        f"🔧 **إعدادات البوت**\n"
        f"🔐 محرك الدخول: هجين (تطبيق AnaVF + بديل متصفح PKCE)\n"
        f"🔄 التجديد التلقائي للتوكن: مفعل كل 4 دقائق\n"
        f"🕛 جدولة خصم فليكس 12:01 ص: مفعلة\n"
        f"🚀 حد محاولات تعليق الدعوتين: {MAX_SENDONLY_ATTEMPTS} محاولة",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_back")]]),
        parse_mode="Markdown",
    )


async def admin_stats_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    st = get_stats()
    text = (
        f"📊 إحصائيات البوت الشاملة\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 إجمالي المستخدمين: {st['total_users']}\n"
        f"🔐 جلسات نشطة حالياً: {st['active_sessions']}\n"
        f"📞 أرقام محفوظة: {st['saved_numbers']}\n"
        f"🎟️ اشتراكات نشطة: {st['active_subs']}\n"
        f"🕛 حجوزات خصم فليكس (12:01 ص): {st['scheduled_cnt']}\n"
        f"⚙️ وضع التشغيل: {'مجاني 🔓' if is_free_mode() else 'مدفوع 🔒'}"
    )
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_back")]]))


async def admin_users_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    await query.edit_message_text(
        f"👥 إجمالي المستخدمين المسجلين: {len(get_all_users())}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_back")]]),
    )


async def admin_broadcast_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    context.user_data["awaiting_broadcast"] = True
    await query.edit_message_text(
        "📢 أرسل الرسالة التي تريد بثها لجميع المستخدمين:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 إلغاء", callback_data="admin_back")]]),
    )


async def admin_toggle_mode_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    set_free_mode(not is_free_mode())
    await admin_subs_menu(update, context)


async def admin_add_sub_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    context.user_data["awaiting_add_sub"] = True
    await query.edit_message_text("➕ أرسل معرف المستخدم وعدد الأيام (مثال: `123456789 30`):", parse_mode="Markdown")


async def admin_remove_sub_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    context.user_data["awaiting_remove_sub"] = True
    await query.edit_message_text("➖ أرسل معرف المستخدم لإلغاء اشتراكه:", parse_mode="Markdown")


async def admin_list_subs_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    subs = list_active_subscriptions()
    await query.edit_message_text(
        f"✅ المشتركون النشطون حالياً: {len(subs)}",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_subs_menu")]]),
    )


async def admin_add_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        return
    context.user_data["awaiting_add_admin"] = True
    await query.edit_message_text("➕ أرسل معرف المستخدم لإضافته كأدمن مساعد:", parse_mode="Markdown")


async def admin_remove_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        return
    context.user_data["awaiting_remove_admin"] = True
    await query.edit_message_text("➖ أرسل معرف المستخدم لإزالة صلاحيات الأدمن:", parse_mode="Markdown")


async def admin_list_admins_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_admin(query.from_user.id):
        return
    text = "👑 قائمة الأدمن:\n" + "\n".join(f"👤 {aid}" for aid in list_admins())
    await query.edit_message_text(
        text, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_manage_admins")]])
    )


async def admin_back(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.callback_query.from_user.id):
        return
    for key in ("awaiting_broadcast", "awaiting_add_sub", "awaiting_remove_sub", "awaiting_add_admin", "awaiting_remove_admin"):
        context.user_data.pop(key, None)
    await admin_panel(update, context)


# ================== 17. التبديل السلس بين الحسابات + الأوامر ومعالجات الرسائل والأزرار ==================
async def show_quick_account_switcher(update: Update, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    """شاشة تبديل فوري بين الحسابات دون حذف الجلسة الحالية إلا عند الطلب الصريح."""
    current = get_user(user_id)
    current_phone = current["phone"] if current else ""
    saved_numbers = get_saved_numbers(user_id)

    keyboard = []
    for num in saved_numbers:
        acc_name = get_saved_account_name(user_id, num)
        label = f"{num} ({acc_name})" if acc_name and acc_name not in GENERIC_ACCOUNT_NAMES else num
        if num == current_phone:
            label += " ✅ (النشط)"
        elif has_saved_account_credentials(user_id, num):
            label += " 🔑"
        keyboard.append([InlineKeyboardButton(label, callback_data=f"use_num_{num}")])

    keyboard.append([InlineKeyboardButton("➕ تسجيل دخول رقم جديد", callback_data="new_manual_login")])
    if current:
        keyboard.append([InlineKeyboardButton("🚪 تسجيل خروج من الحساب الحالي", callback_data="logout_current")])
        keyboard.append([InlineKeyboardButton("🔙 رجوع للوحة التحكم", callback_data="main_menu")])

    text = (
        "🔀 **التبديل السريع بين الحسابات**\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "اضغط على أي رقم للتبديل إليه فوراً بدون إعادة كتابة كلمة المرور (🔑):\n"
    )
    markup = InlineKeyboardMarkup(keyboard)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=markup, parse_mode="Markdown")
    else:
        await send_message(update, user_id, text, markup, parse_mode="Markdown")


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    user_states.pop(user_id, None)
    stop_ev = context.user_data.get("sendonly_stop_event")
    if stop_ev and not stop_ev.is_set():
        stop_ev.set()
    context.user_data.clear()
    await update.message.reply_text("✅ تم إلغاء العملية الحالية.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "🔹 الأوامر المتاحة:\n"
        "/start - بدء البوت ولوحة التحكم\n"
        "/savenumber <رقم> - حفظ رقم في قائمتك\n"
        "/sendonly - تعليق دعوتين (VIP Anti-Ban)\n"
        "/cancel - إلغاء العملية الحالية"
    )


async def save_number_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if len(context.args) != 1:
        await update.message.reply_text("الاستخدام: /savenumber <رقم الهاتف>")
        return
    number = _normalize_arabic_digits(context.args[0])
    valid, msg = validate_phone(number)
    if not valid:
        await update.message.reply_text(msg)
        return
    save_number(user_id, number)
    await update.message.reply_text(f"✅ تم حفظ الرقم {number}.")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if MAINTENANCE_MODE and not is_admin(user_id):
        await update.message.reply_text("🛠️ البوت في وضع الصيانة حالياً.")
        return
    record_user_activity(user_id)
    if is_user_banned(user_id):
        await update.message.reply_text("🚫 أنت محظور من استخدام البوت.")
        return
    user_states.pop(user_id, None)
    if get_user(user_id):
        await show_main_menu(update, user_id, context)
    else:
        tg_name = (
            f"@{update.effective_user.username}"
            if update.effective_user and update.effective_user.username
            else update.effective_user.first_name
        )
        await send_message(
            update,
            user_id,
            f"🔹حـوت الـمـجـال | HOT ALMGAL 🐋\n\n🔹 اهـلا بيك يــ ✨{tg_name}✨\n\n🔹 يـلا يا وحش المجال سجل دخول ⬇️",
        )
        await show_login_screen(update, user_id, context)


async def handle_login_phone_entry(
    update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int, phone_clean: str
) -> None:
    """
    نقطة موحدة لكل إدخال رقم في الشاشة الرئيسية أو شاشة الدخول:
    - لو الرقم محفوظ في قاعدة البيانات (توكن صالح / Refresh / كلمة مرور) يدخل تلقائياً بدون باسورد (ويبدّل الحساب النشط لو لازم).
    - لو جديد أو انتهت بياناته يطلب كلمة المرور مرة واحدة ثم يحفظ الحساب كاملاً للدخول التلقائي بعد كده.
    """
    if has_saved_account_credentials(user_id, phone_clean):
        wait_msg = await update.message.reply_text("🔄 جاري التحقق من الحساب المحفوظ وتسجيل الدخول تلقائياً...")
        auto = None
        try:
            auto = await try_auto_login_saved_account(user_id, phone_clean)
        except Exception as e:
            log_action(user_id, "AUTO_LOGIN_SAVED_FAIL", f"{phone_clean}: {e}")
        if auto:
            token, exp_dt, acc_name = auto
            fallback_name = update.effective_user.first_name if update.effective_user and update.effective_user.first_name else "صديقي"
            if not acc_name or acc_name in GENERIC_ACCOUNT_NAMES:
                try:
                    acc_name = await fetch_vodafone_customer_name(token, phone_clean, fallback_name)
                except Exception:
                    acc_name = acc_name or fallback_name
            save_account_credentials(user_id, phone_clean, token, exp_dt, account_name=acc_name, make_active=True)
            QUICK_DASH_CACHE.pop(phone_clean, None)
            user_states.pop(user_id, None)
            try:
                await wait_msg.edit_text(
                    f"✅ أهلاً بيك يـ {acc_name}، تم تسجيل الدخول تلقائياً للرقم {phone_clean} بدون كلمة مرور 🎉"
                )
            except Exception:
                pass
            await show_main_menu(update, user_id, context, force_refresh=True)
            return
        user_states[user_id] = {"state": "login_password", "phone": phone_clean}
        try:
            await wait_msg.edit_text("🔑 أدخل كلمة المرور (مرة واحدة فقط، وهنحفظ الحساب للدخول التلقائي بعد كده):")
        except Exception:
            await update.effective_chat.send_message("🔑 أدخل كلمة المرور:")
        return
    user_states[user_id] = {"state": "login_password", "phone": phone_clean}
    await update.message.reply_text("🔑 أدخل كلمة المرور (مرة واحدة فقط، وهنحفظ الحساب للدخول التلقائي بعد كده):")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if MAINTENANCE_MODE and not is_admin(user_id):
        return
    if is_user_banned(user_id):
        return
    record_user_activity(user_id)
    text = (update.message.text or "").strip()

    # معالجة أوامر الأدمن التفاعلية
    if context.user_data.get("awaiting_broadcast"):
        context.user_data.pop("awaiting_broadcast", None)
        if not is_admin(user_id):
            return
        sent = 0
        for uid, _, _ in get_all_users():
            try:
                await context.bot.send_message(chat_id=uid, text=f"📢 إشعار من الإدارة:\n{text}")
                sent += 1
                await asyncio.sleep(0.04)
            except Exception:
                pass
        await update.message.reply_text(f"✅ تم إرسال الإشعار إلى {sent} مستخدم.")
        return

    if context.user_data.get("awaiting_add_sub"):
        context.user_data.pop("awaiting_add_sub", None)
        if not is_admin(user_id):
            return
        parts = _normalize_arabic_digits(text).split()
        if len(parts) != 2:
            await update.message.reply_text("⚠️ أرسل المعرف والأيام مسافة بينهما.")
            return
        try:
            exp = add_subscription(int(parts[0]), int(parts[1]))
            await update.message.reply_text(f"✅ تم إضافة اشتراك للمستخدم {parts[0]} ينتهي في {exp.strftime('%Y-%m-%d')}")
        except Exception:
            await update.message.reply_text("❌ بيانات غير صالحة.")
        return

    if context.user_data.get("awaiting_remove_sub"):
        context.user_data.pop("awaiting_remove_sub", None)
        if not is_admin(user_id):
            return
        try:
            uid = int(_normalize_arabic_digits(text))
            res = remove_subscription(uid)
            await update.message.reply_text(f"✅ تم إلغاء اشتراك {uid}" if res else f"⚠️ لا يوجد اشتراك نشط لـ {uid}")
        except Exception:
            await update.message.reply_text("❌ معرف غير صالح.")
        return

    if context.user_data.get("awaiting_add_admin"):
        context.user_data.pop("awaiting_add_admin", None)
        if user_id != ADMIN_ID:
            return
        try:
            new_adm = int(_normalize_arabic_digits(text))
            await update.message.reply_text(f"✅ تم ترقية {new_adm} إلى أدمن." if add_admin(new_adm) else "⚠️ المستخدم أدمن بالفعل.")
        except Exception:
            await update.message.reply_text("❌ معرف غير صالح.")
        return

    if context.user_data.get("awaiting_remove_admin"):
        context.user_data.pop("awaiting_remove_admin", None)
        if user_id != ADMIN_ID:
            return
        try:
            rem_adm = int(_normalize_arabic_digits(text))
            await update.message.reply_text(f"✅ تم إزالة الأدمن {rem_adm}." if remove_admin(rem_adm) else "⚠️ لا يمكن إزالة هذا المعرف.")
        except Exception:
            await update.message.reply_text("❌ معرف غير صالح.")
        return

    if user_id not in user_states:
        candidate = _normalize_arabic_digits(text)
        valid_candidate, _ = validate_phone(candidate)
        current_user = get_user(user_id)
        if valid_candidate and (not current_user or candidate != current_user["phone"]):
            await handle_login_phone_entry(update, context, user_id, candidate)
            return
        if current_user:
            await show_main_menu(update, user_id, context)
        else:
            await show_login_screen(update, user_id, context)
        return

    state_data = user_states[user_id]
    state = state_data.get("state")

    if state == "add_two_days_member_password":
        member_phone, password = state_data.get("member_phone"), text
        await safe_delete_message(update.message)
        try:
            member_token, expiry = await login_vodafone(member_phone, password)
            fallback_name = get_saved_account_name(user_id, member_phone) or (
                update.effective_user.first_name if update.effective_user and update.effective_user.first_name else "صديقي"
            )
            try:
                acc_name = await fetch_vodafone_customer_name(member_token, member_phone, fallback_name)
            except Exception:
                acc_name = fallback_name
            save_account_credentials(
                user_id, member_phone, member_token, expiry, password=password, account_name=acc_name, make_active=False
            )
        except Exception:
            user_states.pop(user_id, None)
            await update.effective_chat.send_message("❌ فشل تسجيل الدخول للرقم. راجع كلمة المرور.")
            return
        user_states.pop(user_id, None)
        await add_two_days(update, user_id, context, target_phone=member_phone)
        return

    if state == "login_phone":
        phone_clean = _normalize_arabic_digits(text)
        valid, msg = validate_phone(phone_clean)
        if not valid:
            await update.message.reply_text(f"{msg}\nأرسل رقم الهاتف الصحيح:")
            return
        await handle_login_phone_entry(update, context, user_id, phone_clean)
        return

    if state in ("login_password", "switch_account_ask"):
        phone = state_data.get("phone") if state == "login_password" else state_data.get("new_phone")
        password = text
        await safe_delete_message(update.message)
        wait_msg = await update.effective_chat.send_message("🔄 جاري تسجيل الدخول (التطبيق + بديل المتصفح) وجلب بيانات الحساب...")
        try:
            token, expiry = await login_vodafone(phone, password)
            fallback_name = update.effective_user.first_name if update.effective_user and update.effective_user.first_name else "صديقي"
            acc_name = await fetch_vodafone_customer_name(token, phone, fallback_name)
            save_account_credentials(user_id, phone, token, expiry, password=password, account_name=acc_name, make_active=True)
            QUICK_DASH_CACHE.pop(phone, None)
            try:
                await wait_msg.edit_text(f"✅ أهلاً بيك يـ {acc_name}، تم تسجيل الدخول للرقم {phone} بنجاح 🎉")
            except Exception:
                pass
            user_states.pop(user_id, None)
            await show_main_menu(update, user_id, context, force_refresh=True)
        except Exception as e:
            try:
                await wait_msg.edit_text(f"❌ فشل تسجيل الدخول: {str(e)}")
            except Exception:
                await update.effective_chat.send_message(f"❌ فشل تسجيل الدخول: {str(e)}")
            user_states.pop(user_id, None)
        return

    if state == "accept_password":
        member_phone, password = state_data.get("member_phone"), text
        await safe_delete_message(update.message)
        owner = get_user(user_id)
        if not owner:
            user_states.pop(user_id, None)
            await show_login_screen(update, user_id, context)
            return
        try:
            member_token, exp = await login_vodafone(member_phone, password)
            fallback_name = get_saved_account_name(user_id, member_phone) or "صديقي"
            try:
                acc_name = await fetch_vodafone_customer_name(member_token, member_phone, fallback_name)
            except Exception:
                acc_name = fallback_name
            save_account_credentials(
                user_id, member_phone, member_token, exp, password=password, account_name=acc_name, make_active=False
            )
            if await accept_invitation(member_token, member_phone, owner["phone"]):
                await update.effective_chat.send_message(f"✅ تم قبول الدعوة بنجاح للرقم {member_phone}")
                await show_family_screen(update, user_id, context)
            else:
                await update.effective_chat.send_message("❌ فشل قبول الدعوة.")
        except Exception as e:
            await update.effective_chat.send_message(f"❌ خطأ: {str(e)}")
        user_states.pop(user_id, None)
        return

    if state == "invite_phone":
        member_phone = _normalize_arabic_digits(text)
        percentage = state_data.get("percentage")
        valid, msg = validate_phone(member_phone)
        if not valid:
            await update.message.reply_text(f"{msg}\nأعد إرسال رقم العضو الصحيح:")
            return
        owner = await ensure_valid_session(update, user_id, prompt_login=True)
        if not owner:
            user_states.pop(user_id, None)
            return
        ok = await send_invitation(owner["access_token"], owner["phone"], member_phone, percentage)
        await update.message.reply_text(f"✅ تم إرسال الدعوة إلى {member_phone}" if ok else "❌ فشل إرسال الدعوة")
        user_states.pop(user_id, None)
        await show_family_screen(update, user_id, context)
        return

    user_states.pop(user_id, None)
    await send_message(update, user_id, "حدث خطأ. استخدم /start للبدء من جديد.")


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data, user_id = query.data, query.from_user.id

    if data == "admin_toggle_mode" and is_admin(user_id):
        new_mode_text = "مدفوع 🔒" if is_free_mode() else "مجاني 🔓"
        await query.answer(f"✅ تم التبديل إلى الوضع: {new_mode_text}", show_alert=True)
        await admin_toggle_mode_callback(update, context)
        return

    await query.answer()

    if MAINTENANCE_MODE and not is_admin(user_id):
        await query.edit_message_text("🛠️ البوت في وضع الصيانة.")
        return
    if is_user_banned(user_id):
        await query.edit_message_text("🚫 محظور.")
        return
    record_user_activity(user_id)

    if data == "sendonly_stop_btn":
        stop_event = context.user_data.get("sendonly_stop_event")
        if stop_event and not stop_event.is_set():
            stop_event.set()
            await query.message.reply_text("⏹️ جاري إيقاف عملية تعليق الدعوتين فوراً...", reply_markup=ReplyKeyboardRemove())
        return

    if data.startswith("admin_"):
        if not is_admin(user_id):
            return
        admin_routes = {
            "admin_stats": admin_stats_callback,
            "admin_users": admin_users_callback,
            "admin_broadcast": admin_broadcast_start,
            "admin_subs_menu": admin_subs_menu,
            "admin_add_sub": admin_add_sub_start,
            "admin_remove_sub": admin_remove_sub_start,
            "admin_list_subs": admin_list_subs_callback,
            "admin_manage_admins": admin_manage_admins,
            "admin_add_admin": admin_add_admin_start,
            "admin_remove_admin": admin_remove_admin_start,
            "admin_list_admins": admin_list_admins_callback,
            "admin_settings": admin_settings,
            "admin_back": admin_back,
        }
        handler = admin_routes.get(data)
        if handler:
            await handler(update, context)
        return

    # التبديل السلس بين الحسابات
    if data == "another_account":
        await show_quick_account_switcher(update, user_id, context)
        return

    if data == "logout_current":
        current_u = get_user(user_id)
        if current_u:
            QUICK_DASH_CACHE.pop(current_u["phone"], None)
        delete_user(user_id)
        user_states.pop(user_id, None)
        for key in ("rocket_members", "flex_discount_offer", "flex_discount_token", "packages_pending_flex", "packages_convert14_confirm"):
            context.user_data.pop(key, None)
        await clear_previous_messages(update, user_id)
        await query.edit_message_text("✅ تم تسجيل الخروج من الحساب الحالي. أرقامك المحفوظة ما زالت موجودة.")
        await show_login_screen(update, user_id, context)
        return

    if data == "main_menu":
        user_states.pop(user_id, None)
        context.user_data.pop("flex_discount_offer", None)
        context.user_data.pop("flex_discount_token", None)
        await show_main_menu(update, user_id, context)
        return

    if data == "refresh_main_menu":
        user_states.pop(user_id, None)
        await show_main_menu(update, user_id, context, force_refresh=True)
        return

    if data == "show_line_info":
        await show_line_info_screen(update, user_id, context)
        return

    if data == "refresh_family":
        try:
            await query.delete_message()
        except Exception:
            pass
        await clear_previous_messages(update, user_id)
        await show_family_screen(update, user_id, context)
        return

    if data == "new_manual_login":
        user_states[user_id] = {"state": "login_phone"}
        await query.edit_message_text("📱 أرسل رقم هاتفك (مثال: 01012345678):")
        return

    if data.startswith("use_num_"):
        num = data[8:]
        if num not in get_saved_numbers(user_id):
            await query.edit_message_text("❌ هذا الرقم غير موجود ضمن أرقامك المحفوظة.")
            return

        lock = get_user_operation_lock(user_id)
        if lock.locked():
            await query.edit_message_text("⏳ جاري تنفيذ عملية أخرى حالياً، انتظر لحظة.")
            return

        async with lock:
            await query.edit_message_text(f"🔄 جاري التبديل السريع إلى الرقم {num}...")
            resolved = await get_or_refresh_phone_token(user_id, num)
            if resolved:
                token, exp_dt = resolved
                acc_name = get_saved_account_name(user_id, num)
                if not acc_name or acc_name in GENERIC_ACCOUNT_NAMES:
                    fallback_name = query.from_user.first_name if query.from_user and query.from_user.first_name else "صديقي"
                    acc_name = await fetch_vodafone_customer_name(token, num, fallback_name)
                save_user(user_id, num, token, exp_dt, acc_name)
                user_states.pop(user_id, None)
                for key in ("flex_discount_offer", "flex_discount_token", "internet_packages_cache", "internet_subscriptions_cache"):
                    context.user_data.pop(key, None)
                QUICK_DASH_CACHE.pop(num, None)
                await query.edit_message_text(f"✅ أهلاً بيك يـ {acc_name}، تم التبديل إلى {num} بنجاح!")
                await show_main_menu(update, user_id, context, force_refresh=True)
            else:
                user_states[user_id] = {"state": "switch_account_ask", "new_phone": num}
                await query.edit_message_text(f"🔐 أدخل كلمة مرور الرقم {num}:")
        return

    if data.startswith("del_num_"):
        num = data[8:]
        current_u = get_user(user_id)
        delete_saved_number(user_id, num)
        if current_u and current_u["phone"] == num:
            delete_user(user_id)
        await query.edit_message_text(f"✅ تم حذف الرقم {num}")
        await show_saved_numbers(update, user_id, context)
        return

    # باقات الإنترنت
    if data == "internet_packages_menu":
        await show_internet_packages_menu(update, user_id, context)
        return
    if data == "internet_subscriptions_info":
        if await require_subscription_or_free(update, context, is_callback=True, query=query):
            await _show_current_internet_subscriptions(update, user_id, context, cancellation_mode=False)
        return
    if data in {"internet_extreme_info", "internet_plus_info", "internet_report_info", "internet_cancel_info"}:
        if await require_subscription_or_free(update, context, is_callback=True, query=query):
            section = {
                "internet_extreme_info": "extreme",
                "internet_plus_info": "plus",
                "internet_report_info": "report",
                "internet_cancel_info": "cancel",
            }[data]
            await show_internet_package_info(update, user_id, section, context)
        return
    if data.startswith("internet_sub_cancel_confirm_"):
        await _handle_internet_subscription_cancel(update, context, confirm=True)
        return
    if data.startswith("internet_sub_cancel_"):
        await _handle_internet_subscription_cancel(update, context, confirm=False)
        return
    if data.startswith("internet_pkg_select_"):
        await _handle_internet_package_selection(update, context, confirm=False)
        return
    if data.startswith("internet_pkg_confirm_"):
        await _handle_internet_package_selection(update, context, confirm=True)
        return

    # تأكيدات العيلة
    if data == "confirm_yes":
        confirm_data = user_states.pop(user_id, {})
        action = confirm_data.get("confirm_action")
        user = await ensure_valid_session(update, user_id, prompt_login=True)
        if not user:
            return
        if action == "edit":
            ok = await update_quota(user["access_token"], user["phone"], confirm_data.get("member_phone"), confirm_data.get("percent"))
            await query.edit_message_text("✅ تم تعديل النسبة بنجاح" if ok else "❌ فشل تعديل النسبة")
            if ok:
                await show_family_screen(update, user_id, context)
        elif action == "delete":
            ok = await remove_member(user["access_token"], user["phone"], confirm_data.get("member_phone"))
            await query.edit_message_text("✅ تم حذف الفرد بنجاح" if ok else "❌ فشل حذف الفرد")
            if ok:
                await show_family_screen(update, user_id, context)
        elif action == "cancel_invite":
            ok = await cancel_invitation(user["access_token"], user["phone"], confirm_data.get("member_phone"))
            await query.edit_message_text("✅ تم إلغاء الدعوة بنجاح" if ok else "❌ فشل إلغاء الدعوة")
            if ok:
                await show_family_screen(update, user_id, context)
        return

    if data == "confirm_no":
        user_states.pop(user_id, None)
        await query.edit_message_text("❌ تم إلغاء العملية.")
        await show_family_screen(update, user_id, context)
        return

    if not await require_subscription_or_free(update, context, is_callback=True, query=query):
        return

    # خدمات الباقات والخصم وتزويد اليومين
    if data == "packages_services":
        await packages_services_menu(update, user_id, context); return
    if data == "packages_flex":
        await flex_bundles_menu(update, user_id, context); return
    if data == "packages_ignore":
        return
    if data.startswith("packages_flex_confirm_"):
        await execute_flex_bundle_service(update, user_id, context, data.rsplit("_", 1)[-1]); return
    if data.startswith("packages_flex_"):
        await flex_bundle_confirm_screen(update, user_id, context, data.rsplit("_", 1)[-1]); return
    if data == "packages_convert14":
        await convert14_confirm_screen(update, user_id, context); return
    if data == "packages_convert14_confirm":
        await execute_convert14_service(update, user_id, context); return
    if data == "flex_discount":
        await flex_discount_menu(update, user_id, context); return
    if data == "flex_discount_confirm":
        await flex_discount_confirm(update, user_id, context); return
    if data == "flex_discount_schedule":
        await flex_discount_schedule_handler(update, user_id, context); return
    if data == "flex_discount_cancel_schedule":
        await flex_discount_cancel_schedule_handler(update, user_id, context); return
    if data == "add_two_days":
        await add_two_days(update, user_id, context); return
    if data.startswith("add_two_days_member_"):
        member_phone = data[len("add_two_days_member_") :]
        if not re.fullmatch(r"01\d{9}", member_phone):
            await query.edit_message_text("❌ رقم غير صالح")
            return
        if has_saved_account_credentials(user_id, member_phone):
            await add_two_days(update, user_id, context, target_phone=member_phone)
            return
        user_states[user_id] = {"state": "add_two_days_member_password", "member_phone": member_phone}
        await query.edit_message_text(f"🔐 أدخل كلمة مرور الفرد {member_phone}:")
        return

    # باقي خدمات العيلة والأرقام
    if data == "show_consumption":
        await show_consumption(update, user_id, context); return
    if data == "show_family":
        await show_family_screen(update, user_id, context); return
    if data == "show_owner_remaining":
        await show_owner_remaining(update, user_id, context); return
    if data == "show_saved":
        await show_saved_numbers(update, user_id, context); return

    user = await ensure_valid_session(update, user_id, prompt_login=True)
    if not user:
        return

    if data.startswith("edit_"):
        parts = data.split("_")
        if len(parts) == 3:
            member_phone, new_flex = parts[1], parts[2]
            percent = 10 if new_flex == "1300" else 20 if new_flex == "2600" else 40
            user_states[user_id] = {"confirm_action": "edit", "member_phone": member_phone, "new_flex": new_flex, "percent": percent}
            await query.edit_message_text(
                f"⚠️ تأكيد تعديل نسبة {member_phone} إلى {new_flex} فليكس؟",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ نعم", callback_data="confirm_yes"), InlineKeyboardButton("❌ لا", callback_data="confirm_no")]]),
            )
    elif data.startswith("del_"):
        user_states[user_id] = {"confirm_action": "delete", "member_phone": data[4:]}
        await query.edit_message_text(
            f"⚠️ تأكيد حذف الفرد {data[4:]}؟",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ نعم", callback_data="confirm_yes"), InlineKeyboardButton("❌ لا", callback_data="confirm_no")]]),
        )
    elif data.startswith("cancel_"):
        user_states[user_id] = {"confirm_action": "cancel_invite", "member_phone": data[7:]}
        await query.edit_message_text(
            f"⚠️ تأكيد إلغاء دعوة {data[7:]}؟",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ نعم", callback_data="confirm_yes"), InlineKeyboardButton("❌ لا", callback_data="confirm_no")]]),
        )
    elif data.startswith("accept_"):
        member_phone = data[7:]
        resolved = await get_or_refresh_phone_token(user_id, member_phone)
        if resolved:
            if await accept_invitation(resolved[0], member_phone, user["phone"]):
                await query.edit_message_text(f"✅ تم قبول الدعوة للرقم {member_phone} تلقائياً!")
                await show_family_screen(update, user_id, context)
                return
        user_states[user_id] = {"state": "accept_password", "member_phone": member_phone}
        await query.edit_message_text(f"🔐 أدخل كلمة مرور العضو {member_phone}:")
    elif data.startswith("invite_"):
        user_states[user_id] = {"state": "invite_phone", "percentage": int(data.split("_")[1])}
        await query.edit_message_text("📞 أدخل رقم العضو المراد دعوته:")


# ================== 18. محرك التجديد التلقائي للتوكنات + معالج الأخطاء + التشغيل ==================
async def token_auto_refresh_loop(app: Application) -> None:
    """يجدد التوكنات تلقائياً في الخلفية كل 4 دقائق للحفاظ على الحسابات مسجلة دخول بدون انقطاع."""
    logger.info("🔄 Background Auto Token Refresh loop started.")
    while True:
        try:
            now = now_cairo()
            threshold = now + timedelta(seconds=TOKEN_REFRESH_THRESHOLD)
            with get_db_connection() as conn:
                rows = conn.execute(
                    """SELECT telegram_id, phone, token_expiry, account_name,
                              refresh_token, refresh_expiry, auth_client
                       FROM users"""
                ).fetchall()

            for uid, phone, exp_str, acc_name, r_tok, r_exp_str, client in rows:
                try:
                    exp_dt = datetime.fromisoformat(exp_str)
                except Exception:
                    continue
                if exp_dt > threshold:
                    continue

                refreshed = False
                if r_tok:
                    try:
                        r_exp_dt = datetime.fromisoformat(r_exp_str) if r_exp_str else None
                        if r_exp_dt is None or now < r_exp_dt:
                            new_tok, new_exp = await refresh_vodafone_token(phone, r_tok, client or VF_APP_CLIENT_ID)
                            save_user(uid, phone, new_tok, new_exp, acc_name or "")
                            refreshed = True
                    except Exception:
                        pass

                if not refreshed:
                    saved_pass = get_saved_password(uid, phone)
                    if saved_pass:
                        try:
                            new_tok, new_exp = await login_vodafone(phone, saved_pass)
                            save_user(uid, phone, new_tok, new_exp, acc_name or "")
                        except Exception as e:
                            logger.warning(f"Background relogin failed for {phone}: {e}")

                await asyncio.sleep(0.5)
        except Exception as loop_err:
            logger.error(f"Auto refresh loop error: {loop_err}")
        await asyncio.sleep(240)


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled exception in update %s: %s", update, context.error, exc_info=context.error)


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("start", "بدء البوت ولوحة التحكم"),
        BotCommand("savenumber", "حفظ رقم"),
        BotCommand("sendonly", "تعليق دعوتين (VIP)"),
        BotCommand("cancel", "إلغاء العملية"),
        BotCommand("help", "مساعدة"),
        BotCommand("admin", "لوحة الأدمن"),
    ])
    asyncio.create_task(midnight_discount_scheduler_loop(app))
    asyncio.create_task(token_auto_refresh_loop(app))


async def post_shutdown(app: Application) -> None:
    global GLOBAL_AIOHTTP_SESSION
    if GLOBAL_AIOHTTP_SESSION and not GLOBAL_AIOHTTP_SESSION.closed:
        await GLOBAL_AIOHTTP_SESSION.close()


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("لم يتم ضبط BOT_TOKEN. أضف توكن البوت في متغيرات البيئة.")
    init_db()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    sendonly_conv = ConversationHandler(
        entry_points=[
            CommandHandler("sendonly", sendonly_menu),
            CallbackQueryHandler(sendonly_menu, pattern="^sendonly_menu$"),
        ],
        states={
            SENDONLY_SELECT_OWNER: [
                CallbackQueryHandler(sendonly_select_owner, pattern=r"^(sendonly_use_current|sendonly_owner_\d+|sendonly_manual)$")
            ],
            SENDONLY_OWNER_PASSWORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, sendonly_owner_password)],
            SENDONLY_OWNER_NUM: [MessageHandler(filters.TEXT & ~filters.COMMAND, sendonly_owner_num_manual)],
            SENDONLY_OWNER_PASS: [MessageHandler(filters.TEXT & ~filters.COMMAND, sendonly_owner_pass_manual)],
            SENDONLY_MEMBER_NUM: [MessageHandler(filters.TEXT & ~filters.COMMAND, sendonly_member_number)],
            SENDONLY_PERCENTAGE: [CallbackQueryHandler(sendonly_percentage_callback, pattern="^sendonly_perc_")],
            SENDONLY_COUNT: [CallbackQueryHandler(sendonly_count_callback, pattern="^sendonly_cnt_")],
            SENDONLY_MAX_ATTEMPTS: [
                CallbackQueryHandler(sendonly_attempts_callback, pattern="^sendonly_att_"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, sendonly_attempts_text),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(sendonly_back_to_main, pattern="^main_menu$"),
        ],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("savenumber", save_number_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("sendonly_stats", sendonly_stats_command))
    app.add_handler(CommandHandler("reset_sendonly_stats", reset_sendonly_stats))
    app.add_handler(sendonly_conv)
    app.add_handler(MessageHandler(filters.Text("⏹️ إيقاف العملية"), stop_sendonly_process))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_error_handler(global_error_handler)

    print("✅ البوت يعمل بنجاح - النسخة الاحترافية المحدثة (Hybrid App+Web Login + Auto-Refresh + Quick Switch)")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
