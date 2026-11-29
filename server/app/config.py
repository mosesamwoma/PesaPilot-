import base64
import os
import re
from dataclasses import dataclass
from pathlib import Path

_PLACEHOLDER_RE = re.compile(r"change[-_ ]?me|changeme|example|password|secret|your[-_ ]|xxxx|todo|^$", re.IGNORECASE)


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default if default is not None else ""
    return value.strip()


def _required(name: str, min_length: int = 1) -> str:
    value = _env(name)
    if not value or _PLACEHOLDER_RE.search(value) or len(value) < min_length:
        raise ConfigError(f"{name} is missing, too short, or still a placeholder")
    return value


_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::\d{2,5})?$")


def _required_plain(name: str) -> str:
    value = _env(name)
    if not value:
        raise ConfigError(f"{name} is missing")
    return value


def _random_secret(name: str, min_length: int) -> str:
    value = _env(name)
    if len(value) < min_length or len(set(value)) < 12:
        raise ConfigError(f"{name} is missing, too short, or not random enough")
    return value


def _key(name: str) -> bytes:
    raw = _env(name)
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise ConfigError(f"{name} must be base64") from exc
    if len(key) != 32:
        raise ConfigError(f"{name} must decode to exactly 32 bytes")
    if len(set(key)) < 8:
        raise ConfigError(f"{name} is not random enough")
    return key


def _int(name: str, default: int, low: int, high: int) -> int:
    raw = _env(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = _env(name, "true" if default else "false").lower()
    if raw not in ("true", "false", "1", "0", "yes", "no"):
        raise ConfigError(f"{name} must be true or false")
    return raw in ("true", "1", "yes")


@dataclass(frozen=True)
class DbSettings:
    host: str
    port: int
    name: str
    user: str
    password: str
    sslmode: str

    def conninfo(self) -> str:
        return (
            f"host={self.host} port={self.port} dbname={self.name} user={self.user} "
            f"password={_quote(self.password)} sslmode={self.sslmode} connect_timeout=5 "
            f"application_name=pesapilot"
        )


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _db(user: str, password_env: str) -> DbSettings:
    sslmode = _env("PP_DB_SSLMODE", "prefer")
    if sslmode not in ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"):
        raise ConfigError("PP_DB_SSLMODE is invalid")
    return DbSettings(
        host=_env("PP_DB_HOST", "db"),
        port=_int("PP_DB_PORT", 5432, 1, 65535),
        name=_env("PP_DB_NAME", "pesapilot-_db"),
        user=user,
        password=_random_secret(password_env, 24),
        sslmode=sslmode,
    )


@dataclass(frozen=True)
class Limits:
    max_batch_messages: int = 500
    max_batch_bytes: int = 400_000
    max_import_messages: int = 200_000
    max_imports_per_day: int = 5
    max_open_imports: int = 2
    max_users: int = 500
    link_ttl_seconds: int = 900
    session_ttl_seconds: int = 1800
    max_export_rows: int = 500_000
    max_transactions_per_user: int = 100_000


@dataclass(frozen=True)
class PublicSettings:
    db: DbSettings
    allowed_hosts: tuple[str, ...]
    public_base_url: str
    limits: Limits
    rate_per_minute: int
    exchange_per_minute: int
    web_dir: str


@dataclass(frozen=True)
class InternalSettings:
    db: DbSettings
    encryption_key: bytes
    hmac_key: bytes
    internal_token: str
    public_base_url: str
    limits: Limits
    signups_open: bool
    consent_version: str
    support_contact: str
    groq_api_key: str
    llm_model: str
    llm_daily_limit: int


@dataclass(frozen=True)
class WorkerSettings:
    db: DbSettings
    limits: Limits
    poll_seconds: int
    summary_jitter_minutes: int


def _limits() -> Limits:
    return Limits(
        max_batch_messages=_int("PP_MAX_BATCH_MESSAGES", 500, 1, 2000),
        max_batch_bytes=_int("PP_MAX_BATCH_BYTES", 400_000, 10_000, 2_000_000),
        max_import_messages=_int("PP_MAX_IMPORT_MESSAGES", 200_000, 100, 2_000_000),
        max_imports_per_day=_int("PP_MAX_IMPORTS_PER_DAY", 5, 1, 100),
        max_open_imports=_int("PP_MAX_OPEN_IMPORTS", 2, 1, 10),
        max_users=_int("PP_MAX_USERS", 500, 1, 1_000_000),
        link_ttl_seconds=_int("PP_LINK_TTL_SECONDS", 900, 60, 3600),
        session_ttl_seconds=_int("PP_SESSION_TTL_SECONDS", 1800, 60, 7200),
        max_export_rows=_int("PP_MAX_EXPORT_ROWS", 500_000, 100, 5_000_000),
        max_transactions_per_user=_int("PP_MAX_TRANSACTIONS_PER_USER", 100_000, 100, 5_000_000),
    )


def _base_url() -> str:
    url = _required_plain("PP_PUBLIC_BASE_URL").rstrip("/")
    if not re.match(r"^https://[A-Za-z0-9.-]+(:\d{2,5})?$", url) and not re.match(r"^http://(localhost|127\.0\.0\.1)(:\d{2,5})?$", url):
        raise ConfigError("PP_PUBLIC_BASE_URL must be https://host (http is allowed only for localhost)")
    return url


def _default_web_dir() -> str:
    configured = _env("PP_WEB_DIR")
    if configured:
        return configured
    if os.path.isdir("/app/web_dist"):
        return "/app/web_dist"
    local_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
    if local_dist.is_dir():
        return str(local_dist)
    return "/app/web_dist"


def load_public() -> PublicSettings:
    hosts = tuple(h.strip().lower() for h in _required_plain("PP_ALLOWED_HOSTS").split(",") if h.strip())
    if not hosts or any(not _HOST_RE.fullmatch(h) for h in hosts):
        raise ConfigError("PP_ALLOWED_HOSTS must list explicit hostnames")
    return PublicSettings(
        db=_db("pp_api", "PP_API_DB_PASSWORD"),
        allowed_hosts=hosts,
        public_base_url=_base_url(),
        limits=_limits(),
        rate_per_minute=_int("PP_RATE_PER_MINUTE", 120, 10, 10_000),
        exchange_per_minute=_int("PP_EXCHANGE_PER_MINUTE", 20, 1, 1000),
        web_dir=_default_web_dir(),
    )


def load_internal() -> InternalSettings:
    encryption_key = _key("PP_ENCRYPTION_KEY")
    hmac_key = _key("PP_HMAC_KEY")
    if encryption_key == hmac_key:
        raise ConfigError("PP_ENCRYPTION_KEY and PP_HMAC_KEY must be different")
    return InternalSettings(
        db=_db("pp_worker", "PP_WORKER_DB_PASSWORD"),
        encryption_key=encryption_key,
        hmac_key=hmac_key,
        internal_token=_random_secret("PP_INTERNAL_TOKEN", 32),
        public_base_url=_base_url(),
        limits=_limits(),
        signups_open=_bool("PP_SIGNUPS_OPEN", True),
        consent_version=_env("PP_CONSENT_VERSION", "2026-11-v1"),
        support_contact=_env("PP_SUPPORT_CONTACT", "the PesaPilot- operator"),
        groq_api_key=_env("GROQ_API_KEY", ""),
        llm_model=_env("PP_LLM_MODEL", "openai/gpt-oss-20b"),
        llm_daily_limit=_int("PP_LLM_DAILY_LIMIT", 20, 0, 1000),
    )


def load_worker() -> WorkerSettings:
    return WorkerSettings(
        db=_db("pp_worker", "PP_WORKER_DB_PASSWORD"),
        limits=_limits(),
        poll_seconds=_int("PP_WORKER_POLL_SECONDS", 2, 1, 60),
        summary_jitter_minutes=_int("PP_SUMMARY_JITTER_MINUTES", 90, 0, 600),
    )


def summary(settings) -> dict[str, str]:
    return {"db_host": settings.db.host, "db_user": settings.db.user}
