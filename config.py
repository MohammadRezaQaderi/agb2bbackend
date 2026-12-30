import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent

# Load the repository-local environment before evaluating any settings. Explicit
# process/service environment always wins over values in the local .env file.
def load_local_environment(project_dir: Path = PROJECT_DIR) -> bool:
    return load_dotenv(dotenv_path=project_dir / ".env", override=False)


load_local_environment()

"""
Central configuration for paths and tokens used across the backend.

Values can be overridden via environment variables to adapt to different
deployment environments without changing code.
"""

APP_ENV = os.getenv("AG_ENV", os.getenv("ENV", os.getenv("NODE_ENV", "development"))).strip().lower()
IS_PRODUCTION = APP_ENV in {"prod", "production"}
ENV_IS_EXPLICIT = bool(os.getenv("AG_ENV", "").strip())


def _env(name: str, default: str = "", *, required_in_prod: bool = False) -> str:
    value = os.getenv(name)
    placeholder_prefixes = ("SET_", "REPLACE_", "CHANGE_ME", "<")
    if required_in_prod and IS_PRODUCTION and (
        value is None or not value.strip() or value.strip().upper().startswith(placeholder_prefixes)
    ):
        raise RuntimeError(f"{name} must be set when AG_ENV={APP_ENV}")
    return value if value is not None else default


def _env_int(name: str, default: int, *, required_in_prod: bool = False) -> int:
    return int(_env(name, str(default), required_in_prod=required_in_prod))


# Base path for all file storage
BASE_PATH = _env("AG_BASE_PATH", "D:/WebSites/TestProjects")

# Media / file storage directories
INS_PIC_DIR = _env("AG_INS_PIC_DIR", os.path.join(BASE_PATH, "Media", "InsPic"))
VOICES_DIR = _env("AG_VOICES_DIR", os.path.join(BASE_PATH, "Voices"))
REPORTS_DIR = _env("AG_REPORTS_DIR", os.path.join(BASE_PATH, "Reports"))

PICS_INFO_DIR = _env("AG_PICS_INFO_DIR", os.path.join(BASE_PATH, "Pics", "Info"))
PICS_REPORT_DIR = _env("AG_PICS_REPORT_DIR", os.path.join(BASE_PATH, "Pics", "Report"))
PICS_QUIZ_DIR = _env("AG_PICS_QUIZ_DIR", os.path.join(BASE_PATH, "Pics", "Quiz"))
PICS_FIELD_DIR = _env("AG_PICS_FIELD_DIR", os.path.join(BASE_PATH, "Pics", "Field"))
PICS_WORD_SCL_DIR = _env("AG_PICS_WORD_SCL_DIR", os.path.join(BASE_PATH, "Pics", "Word"))


QUIZ_PIC_DIR = _env("AG_QUIZ_PIC_DIR", os.path.join(BASE_PATH, "Quiz"))

# Default reports
DEFAULT_REPORT_PATH = _env(
    "AG_DEFAULT_REPORT_PATH",
    os.path.join(REPORTS_DIR, "default"),
)
DEFAULT_REPORT2_PATH = _env(
    "AG_DEFAULT_REPORT2_PATH",
    os.path.join(REPORTS_DIR, "default", "Report2.pdf"),
)

# Report templates used by the background scheduler.
REPORT1_TEMPLATE_PATH = Path(
    _env("AG_REPORT1_TEMPLATE_PATH", str(PROJECT_DIR / "report_templates" / "ag" / "Report1.docx"))
)
DEFAULT_REPORT_LOGO_PATH = Path(_env("AG_DEFAULT_REPORT_LOGO_PATH", "")) if _env(
    "AG_DEFAULT_REPORT_LOGO_PATH", ""
) else None
REPORT2_TEMPLATE_PATH = Path(
    _env("AG_REPORT2_TEMPLATE_PATH", str(PROJECT_DIR / "report_templates" / "ag" / "Report2.docx"))
)
# Second-cycle AG Report2 templates, one <track>/Report2.docx per academic track.
AG_HIGH_SCHOOL_TEMPLATE_DIR = Path(
    _env("AG_HIGH_SCHOOL_TEMPLATE_DIR", str(PROJECT_DIR / "report_templates" / "ag" / "high_school"))
)
SCL_TEMPLATE_DIR = Path(_env("AG_SCL_TEMPLATE_DIR", str(PROJECT_DIR / "report_templates" / "scl")))
SCL_REPORT3_TEMPLATE_PATH = Path(
    _env("AG_REPORT3_TEMPLATE_PATH", str(SCL_TEMPLATE_DIR / "Report3.docx"))
)
SCL_PSSHI_TEMPLATE_PATH = Path(
    _env("AG_SCL_PSSHI_TEMPLATE_PATH", str(SCL_TEMPLATE_DIR / "Report4.docx"))
)
SCL_ASSET_DIR = Path(_env("AG_SCL_ASSET_DIR", PICS_WORD_SCL_DIR))
# Keep the legacy exported name and AG_REPORT3_TEMPLATE_PATH override intact.
REPORT3_TEMPLATE_PATH = SCL_REPORT3_TEMPLATE_PATH
REPORT5_TEMPLATE_PATH = Path(
    _env("AG_REPORT5_TEMPLATE_PATH", str(SCL_TEMPLATE_DIR / "Report5.docx"))
)
REPORT6_TEMPLATE_PATH = Path(
    _env("AG_REPORT6_TEMPLATE_PATH", str(SCL_TEMPLATE_DIR / "Report6.docx"))
)
OCD_TEMPLATE_PATH = Path(
    _env("AG_OCD_TEMPLATE_PATH", str(Path(BASE_PATH) / "FileAG" / "ocd.docx"))
)
ANX_TEMPLATE_PATH = Path(
    _env("AG_ANX_TEMPLATE_PATH", str(Path(BASE_PATH) / "FileAG" / "anx.docx"))
)
DEP_TEMPLATE_PATH = Path(
    _env("AG_DEP_TEMPLATE_PATH", str(Path(BASE_PATH) / "FileAG" / "dep.docx"))
)
BRAIN_EXCEL_PATH = Path(
    _env("AG_BRAIN_EXCEL_PATH", str(Path(BASE_PATH) / "FileAG" / "Brain.xlsx"))
)

LIBREOFFICE_PATH = _env(
    "AG_LIBREOFFICE_PATH",
    r"D:\Program Files\LibreOffice\program\soffice.exe" if os.name == "nt" else "soffice",
)
LIBREOFFICE_TIMEOUT_SECONDS = _env_int("AG_LIBREOFFICE_TIMEOUT_SECONDS", 180)
LIBREOFFICE_CONVERSION_ATTEMPTS = _env_int("AG_LIBREOFFICE_CONVERSION_ATTEMPTS", 2)
LIBREOFFICE_RETRY_DELAY_SECONDS = float(_env("AG_LIBREOFFICE_RETRY_DELAY_SECONDS", "1"))

#! Security-sensitive configuration

# Kavenegar SMS API configuration
KAVENEGAR_API_KEY = _env(
    "AG_KAVENEGAR_API_KEY",
    "",
    required_in_prod=True,
)
KAVENEGAR_OTP_TEMPLATE = _env("AG_KAVENEGAR_OTP_TEMPLATE", "AGOTP")

# Symmetric key used to encrypt/decrypt stored passwords.
# IMPORTANT: In production, override this with a strong, random 32-byte base64 key via env:
#   AG_PASSWORD_SECRET_KEY=$(python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
PASSWORD_SECRET_KEY = _env(
    "AG_PASSWORD_SECRET_KEY",
    "",
    required_in_prod=True,
)

# Report generation configuration
REPORT_OUTPUT_DIR = _env("AG_REPORT_OUTPUT_DIR", os.path.join(BASE_PATH, "Reports", "exports"))
REPORT_DEFAULT_INS_ID = _env_int("AG_REPORT_DEFAULT_INS_ID", 7017)
REPORT_DEFAULT_CON_ID = _env_int("AG_REPORT_DEFAULT_CON_ID", 11359)


# Redis Configuration
REDIS_HOST = _env("AG_REDIS_HOST", "127.0.0.1")
REDIS_PORT = _env_int("AG_REDIS_PORT", 6379)
REDIS_PASSWORD = _env("AG_REDIS_PASSWORD", "")
REDIS_DB = _env_int("AG_REDIS_DB", 1)
REDIS_CACHE_OTP = str(_env("AG_REDIS_CACHE_OTP", "verify_cache_AG"))
OTP_TTL_SECONDS = _env_int("AG_OTP_TTL_SECONDS", 300)
if OTP_TTL_SECONDS <= 0:
    raise RuntimeError("AG_OTP_TTL_SECONDS must be positive")
REDIS_QUEUE_NAME = _env("AG_REDIS_QUEUE_NAME", "userAGB2BCOPYReport")

# Database Configuration
DB_DRIVER = _env("AG_DB_DRIVER", "ODBC Driver 17 for SQL Server")
DB_SERVER = _env("AG_DB_SERVER", "localhost,1433")
DB_DATABASE = _env("AG_DB_DATABASE", "AGB2B_COPY")
DB_UID = _env("AG_DB_UID", "", required_in_prod=True)
DB_PWD = _env("AG_DB_PWD", "", required_in_prod=True)
DB_TRUST_CERT = _env("AG_DB_TRUST_CERT", "yes")

# Database Connection String
DB_CONN_STRING = (
    f'DRIVER={{{DB_DRIVER}}};'
    f'SERVER={DB_SERVER};'
    f'DATABASE={DB_DATABASE};'
    f'UID={DB_UID};'
    f'PWD={DB_PWD};'
    f'TrustServerCertificate={DB_TRUST_CERT}'
)


# Bank Mellat checkout. Disabled unless explicitly enabled by deployment config.
# Credentials are never given source-code defaults.
MELLAT_ENABLED = _env("AG_MELLAT_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
MELLAT_USERNAME = _env("AG_MELLAT_USERNAME", "", required_in_prod=MELLAT_ENABLED)
MELLAT_PASSWORD = _env("AG_MELLAT_PASSWORD", "", required_in_prod=MELLAT_ENABLED)
MELLAT_TERMINAL_ID = _env("AG_MELLAT_TERMINAL_ID", "", required_in_prod=MELLAT_ENABLED)
MELLAT_WSDL_URL = _env(
    "AG_MELLAT_WSDL_URL",
    "https://bpm.shaparak.ir/pgwchannel/services/pgw?wsdl",
)
MELLAT_PAYMENT_URL = _env(
    "AG_MELLAT_PAYMENT_URL",
    "https://bpm.shaparak.ir/pgwchannel/result.mellat?RefId=",
)
MELLAT_CALLBACK_URL = _env(
    "AGB2B_MELLAT_CALLBACK_URL",
    "",
    required_in_prod=MELLAT_ENABLED,
)
MELLAT_RETURN_URL = _env(
    "AGB2B_MELLAT_RETURN_URL",
    "",
    required_in_prod=MELLAT_ENABLED,
)

# Restricted real-payment test on the test site (helper/mellat_test_mode.py). The raw values are checked
# there; anything missing or invalid keeps payment closed. Never log or print the phone numbers.
MELLAT_TEST_MODE = _env("AG_MELLAT_TEST_MODE", "")
MELLAT_TEST_PHONES = _env("AG_MELLAT_TEST_PHONES", "")
MELLAT_TEST_QUANTITY = _env("AG_MELLAT_TEST_QUANTITY", "")

# NAMA unified product. Off until the coordinated cutover: the NAMA tables may exist, but
# signup, access changes, purchases and the NAMA actions keep the legacy behaviour until
# AG_NAMA_ENABLED is set to 1 on every API and scheduler process at the same time.
NAMA_ENABLED = _env("AG_NAMA_ENABLED", "0").strip().lower() in {"1", "true", "on", "yes"}


# Student games. Off until the game_ tables are installed (docs/GAMES.md).
GAMES_ENABLED = _env("AG_GAMES_ENABLED", "0").strip().lower() in {"1", "true", "on", "yes"}
GAMES_PAYWALL = _env("AG_GAMES_PAYWALL", "0").strip().lower() in {"1", "true", "on", "yes"}
# Test shortcuts (short waits, stage jumps) can never be switched on in production.
GAMES_TEST_MODE = not IS_PRODUCTION and _env("AG_GAMES_TEST_MODE", "0").strip().lower() in {"1", "true", "on", "yes"}
# JSON list such as [{"name": "...", "phone": "..."}]. No number is shown until the owner sets verified ones.
GAMES_HELP_CONTACTS = _env("AG_GAMES_HELP_CONTACTS", "")
GAMES_SEASON = _env("AG_GAMES_SEASON", "").strip().lower()


def _nama_unit_price(raw: str) -> int | None:
    """Toman per NAMA unit; anything but a positive whole number keeps checkout closed."""
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    value = int(raw)
    return value if 0 < value <= 2_000_000_000 else None


# Paid NAMA checkout opens only when the owner sets a valid price. Admin charges and the
# signup grant never need a price. No price is assumed anywhere.
NAMA_UNIT_PRICE_TOMAN = _nama_unit_price(_env("AG_NAMA_UNIT_PRICE_TOMAN", ""))
NAMA_MAX_PURCHASE_QUANTITY = 100_000
NAMA_MAX_PRICE_TIERS = 5


def _nama_price_tiers(raw: str) -> tuple[tuple[tuple[int, int], ...] | None, bool]:
    """Parse ``AG_NAMA_PRICE_TIERS`` = ``"min:price,min:price,..."`` (toman per unit).

    1 to 5 tiers; the first starts at quantity 1; minimums strictly increase; every price is
    a positive whole number. Returns ``(tiers, invalid)``: unset gives ``(None, False)``; any
    malformed value gives ``(None, True)`` and keeps checkout closed (no silent fallback).
    """
    raw = (raw or "").strip()
    if not raw:
        return None, False
    tiers = []
    for part in raw.split(","):
        bits = part.strip().split(":")
        if len(bits) != 2 or not bits[0].strip().isdigit() or not bits[1].strip().isdigit():
            return None, True
        minimum, price = int(bits[0]), int(bits[1])
        if not (1 <= minimum <= NAMA_MAX_PURCHASE_QUANTITY and 0 < price <= 2_000_000_000):
            return None, True
        tiers.append((minimum, price))
    if not 1 <= len(tiers) <= NAMA_MAX_PRICE_TIERS or tiers[0][0] != 1:
        return None, True
    if any(later[0] <= earlier[0] for earlier, later in zip(tiers, tiers[1:])):
        return None, True
    return tuple(tiers), False


# Quantity tiers take precedence over the single unit price. Neither value is assumed: with
# nothing configured (or anything invalid) NAMA checkout stays closed.
NAMA_PRICE_TIERS, NAMA_PRICE_TIERS_INVALID = _nama_price_tiers(_env("AG_NAMA_PRICE_TIERS", ""))


def _admin_session_hours(raw: str) -> int:
    raw = (raw or "").strip()
    return min(max(int(raw), 1), 24) if raw.isdigit() else 8


# Admin panel sessions (NAMA-07): lifetime in hours, 1..24, default 8.
ADMIN_SESSION_HOURS = _admin_session_hours(_env("AG_ADMIN_SESSION_HOURS", "8"))

# Static personal admin tokens on /ag_api/admin_request (pre-NAMA-07 operator tools). While
# enabled they reach only the legacy operator actions (routers.actions.ADMIN_STATIC_TOKEN_ACTIONS);
# the panel's actions always require an expiring session. Set AG_ADMIN_LEGACY_TOKENS=0 at the
# coordinated cutover, once operator scripts sign in instead.
ADMIN_LEGACY_TOKENS = _env("AG_ADMIN_LEGACY_TOKENS", "1").strip().lower() in {"1", "true", "on", "yes"}

# Admin sign-in throttling: after this many failures for one admin name (or one client address
# per process) within the window, further sign-ins are refused until the window passes.
ADMIN_SIGNIN_MAX_FAILURES = 5
ADMIN_SIGNIN_CLIENT_MAX_FAILURES = 20
ADMIN_SIGNIN_WINDOW_MINUTES = 15
