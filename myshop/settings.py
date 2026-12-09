"""
Django settings for MY-SHOP employee portal.

Most local vs hosted values auto-detect so .env only needs DB credentials
(and optional overrides).
"""

import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv

from myshop.auto_env import (
    detect_debug,
    detect_is_hosted,
    resolve_allowed_hosts,
    resolve_bool,
    resolve_csrf_trusted_origins,
    resolve_mysql_host,
    resolve_secret_key,
)

BASE_DIR = Path(__file__).resolve().parent.parent

# On hosted installs, .env must override cPanel-injected MYSQL_* placeholders.
load_dotenv(BASE_DIR / ".env", override=detect_is_hosted(BASE_DIR))

IS_HOSTED = detect_is_hosted(BASE_DIR)
DEBUG = detect_debug(BASE_DIR)
SECRET_KEY = resolve_secret_key(BASE_DIR)

ALLOWED_HOSTS = resolve_allowed_hosts(debug=DEBUG)

# Trust proxy headers (cPanel / nginx / Cloudflare / ngrok).
USE_X_FORWARDED_HOST = resolve_bool("DJANGO_USE_X_FORWARDED_HOST", default=True)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CSRF_TRUSTED_ORIGINS = resolve_csrf_trusted_origins()
CSRF_FAILURE_VIEW = "myshop.csrf.csrf_failure"
# Long-lived so shop-floor pages left open do not hit CSRF "Page expired".
CSRF_COOKIE_AGE = int(os.getenv("CSRF_COOKIE_AGE", str(60 * 60 * 24 * 365 * 10)))

# Bulk-management forms (e.g. per-shop product prices) post one field per
# catalog row; the default 1000 rejects them with a bare 400. The products
# page already collapses rows into a single JSON field — this is a safeguard
# for any remaining wide forms.
DATA_UPLOAD_MAX_NUMBER_FIELDS = int(
    os.getenv("DATA_UPLOAD_MAX_NUMBER_FIELDS", "10000")
)

# Optional override; otherwise auto from request / ngrok.
DARAJA_CALLBACK_BASE_URL = os.getenv("DARAJA_CALLBACK_BASE_URL", "").strip()
# Hosted production site URL (https://your-domain.com) when callbacks cannot be inferred from requests.
PUBLIC_SITE_URL = os.getenv("PUBLIC_SITE_URL", "").strip().rstrip("/")
DARAJA_NGROK_API_URL = os.getenv(
    "DARAJA_NGROK_API_URL", "http://127.0.0.1:4040/api/tunnels"
).strip()
NEXUS_STK_URL = os.getenv(
    "NEXUS_STK_URL", "https://fin.richcom.co.ke/api/v1/collections/stk/"
).strip()
# x-api-key (default) or bearer
NEXUS_STK_AUTH = (os.getenv("NEXUS_STK_AUTH", "x-api-key") or "x-api-key").strip().lower()

# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "employees",
    "items",
    "shops.apps.ShopsConfig",
    "pos",
    "communications.apps.CommunicationsConfig",
    "chat",
]

MIDDLEWARE = [
    "core.middleware.RequestDurationLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "shops.middleware.RotatedSessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "employees.middleware.EmployeeIdleTimeoutMiddleware",
    "shops.middleware.ShopFloorSessionMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.AutoHostMiddleware",
    "core.middleware.NoCacheHtmlMiddleware",
    "employees.middleware.CashierSessionBlockMiddleware",
]

ROOT_URLCONF = "myshop.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "employees.context_processors.employee_workspace",
            ],
        },
    },
]

WSGI_APPLICATION = "myshop.wsgi.application"

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

MYSQL_ENABLED = resolve_bool("MYSQL_ENABLED", default=True)

if MYSQL_ENABLED:
    _mysql_options: dict = {
        "charset": "utf8mb4",
        "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        # Fail fast when MariaDB/XAMPP is down or wedged (handshake/query hangs).
        "connect_timeout": int(os.getenv("MYSQL_CONNECT_TIMEOUT", "5")),
        "read_timeout": int(os.getenv("MYSQL_READ_TIMEOUT", "30")),
        "write_timeout": int(os.getenv("MYSQL_WRITE_TIMEOUT", "30")),
    }
    _mysql_unix_socket = (os.getenv("MYSQL_UNIX_SOCKET") or "").strip()
    if _mysql_unix_socket:
        _mysql_options["unix_socket"] = _mysql_unix_socket

    DATABASES = {
        "default": {
            # Custom backend: supports MariaDB 10.4+ (XAMPP) — Django default requires 10.11+
            "ENGINE": "myshop.db_backends.mysql",
            "NAME": os.getenv("MYSQL_DATABASE", "myshop"),
            "USER": os.getenv("MYSQL_USER", "root"),
            "PASSWORD": os.getenv("MYSQL_PASSWORD", ""),
            "HOST": resolve_mysql_host(is_hosted=IS_HOSTED),
            "PORT": os.getenv("MYSQL_PORT", "3306"),
            "OPTIONS": _mysql_options,
            "CONN_MAX_AGE": int(
                os.getenv(
                    "MYSQL_CONN_MAX_AGE",
                    "60" if IS_HOSTED or not DEBUG else "120",
                )
            ),
            "CONN_HEALTH_CHECKS": True,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
    if not DEBUG and "test" not in sys.argv:
        warnings.warn(
            "SQLite is not suitable for production multi-user workloads. "
            "Set MYSQL_ENABLED=True in your environment.",
            stacklevel=1,
        )

# ---------------------------------------------------------------------------
# Cache & sessions (Redis when available, LocMem fallback for local / cPanel)
# ---------------------------------------------------------------------------

REDIS_URL = os.getenv("REDIS_URL", "").strip()
REDIS_ENABLED = bool(REDIS_URL)

if REDIS_ENABLED:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
                "SOCKET_CONNECT_TIMEOUT": 5,
                "SOCKET_TIMEOUT": 5,
                "IGNORE_EXCEPTIONS": True,
            },
            "TIMEOUT": int(os.getenv("CACHE_TIMEOUT", "300")),
        }
    }
    SESSION_ENGINE = "myshop.session_store.cached_db"
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "myshop-cache",
            "TIMEOUT": int(os.getenv("CACHE_TIMEOUT", "300")),
        }
    }
    # Windows serving is always single-process (waitress/runserver), so
    # caching session reads in-process is safe and skips a DB hit per request.
    # Hosted multi-worker servers stay on the plain DB store unless Redis
    # shares the cache between workers.
    SESSION_ENGINE = (
        "myshop.session_store.cached_db"
        if sys.platform == "win32"
        else "myshop.session_store.db"
    )

SESSION_CACHE_ALIAS = "default"
SESSION_COOKIE_AGE = int(os.getenv("SESSION_COOKIE_AGE", str(60 * 60 * 24 * 14)))
SESSION_SAVE_EVERY_REQUEST = False
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
# Employee sessions sign out after this many seconds without user interaction
# (tracked client-side; background polling does not extend the window).
EMPLOYEE_IDLE_TIMEOUT_SECONDS = int(
    os.getenv("EMPLOYEE_IDLE_TIMEOUT_SECONDS", str(60 * 60 * 2))
)

# Prefer Argon2 for new hashes; keep PBKDF2 so existing passwords still verify
# and upgrade on next successful login.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

RATE_LIMITS = {
    "login": {
        "max": int(os.getenv("RATE_LIMIT_LOGIN_MAX", "10")),
        "window": int(os.getenv("RATE_LIMIT_LOGIN_WINDOW", "60")),
    },
    "check_employee_id": {
        "max": int(os.getenv("RATE_LIMIT_CHECK_ID_MAX", "30")),
        "window": int(os.getenv("RATE_LIMIT_CHECK_ID_WINDOW", "60")),
    },
    "register": {
        "max": int(os.getenv("RATE_LIMIT_REGISTER_MAX", "5")),
        "window": int(os.getenv("RATE_LIMIT_REGISTER_WINDOW", "300")),
    },
    "sync": {
        "max": int(os.getenv("RATE_LIMIT_SYNC_MAX", "30")),
        "window": int(os.getenv("RATE_LIMIT_SYNC_WINDOW", "60")),
    },
    "pos_sale": {
        "max": int(os.getenv("RATE_LIMIT_POS_SALE_MAX", "120")),
        "window": int(os.getenv("RATE_LIMIT_POS_SALE_WINDOW", "60")),
    },
    "web_push_subscribe": {
        "max": int(os.getenv("RATE_LIMIT_WEB_PUSH_MAX", "30")),
        "window": int(os.getenv("RATE_LIMIT_WEB_PUSH_WINDOW", "60")),
    },
}

EMPLOYEE_LIST_PAGE_SIZE = int(os.getenv("EMPLOYEE_LIST_PAGE_SIZE", "25"))

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL or "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Africa/Nairobi"
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "300"))

WHATSAPP_MEDIA_MAX_BYTES = int(os.getenv("WHATSAPP_MEDIA_MAX_BYTES", str(4 * 1024 * 1024)))

# Chatbot app (mounted at /chatbot/) — separate session keys from portal/employee auth
CHAT_ATTACHMENT_MAX_BYTES = int(
    os.getenv("CHAT_ATTACHMENT_MAX_BYTES", str(4 * 1024 * 1024))
)
CHAT_MESSAGE_MAX_LENGTH = int(os.getenv("CHAT_MESSAGE_MAX_LENGTH", "4000"))
CHAT_POLL_ONLINE_SECONDS = int(os.getenv("CHAT_POLL_ONLINE_SECONDS", "25"))

# auto | celery | inline | cron — see communications.campaigns.enqueue_campaign
COMMS_SEND_MODE = (os.getenv("COMMS_SEND_MODE", "auto") or "auto").strip().lower()
COMMS_INLINE_SEND = (os.getenv("COMMS_INLINE_SEND", "") or "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
COMMS_CRON_BATCH_SIZE = int(os.getenv("COMMS_CRON_BATCH_SIZE", "15"))

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "employees:login"
LOGIN_REDIRECT_URL = "employees:dashboard"
LOGOUT_REDIRECT_URL = "core:landing"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

# WhiteNoise default Cache-Control is max-age=60, so browsers revalidate the
# shop floor's ~850KB of deferred JS/CSS every minute. All asset URLs carry
# ?v= busts on change, so a day of real caching is safe.
WHITENOISE_MAX_AGE = int(os.getenv("WHITENOISE_MAX_AGE", "86400"))

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Google Maps Places (storefront delivery location search).
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()

# Web Push (PWA device notifications). Prefer env; otherwise keys auto-generate
# into .vapid_keys.json for local/dev.
WEB_PUSH_VAPID_PUBLIC_KEY = os.getenv("WEB_PUSH_VAPID_PUBLIC_KEY", "").strip()
WEB_PUSH_VAPID_PRIVATE_KEY = os.getenv("WEB_PUSH_VAPID_PRIVATE_KEY", "").strip()
WEB_PUSH_VAPID_ADMIN_EMAIL = (
    os.getenv("WEB_PUSH_VAPID_ADMIN_EMAIL", "") or "mailto:admin@localhost"
).strip()

# SMTP (hosted .env only — used when EMAIL_HOST is set)
_email_host = (os.getenv("EMAIL_HOST") or "").strip()
if _email_host:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = _email_host
    EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = (os.getenv("EMAIL_HOST_USER") or "").strip()
    EMAIL_HOST_PASSWORD = (os.getenv("EMAIL_HOST_PASSWORD") or "").strip()
    EMAIL_USE_TLS = (os.getenv("EMAIL_USE_TLS", "1") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    EMAIL_USE_SSL = (os.getenv("EMAIL_USE_SSL", "") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    DEFAULT_FROM_EMAIL = (
        (os.getenv("DEFAULT_FROM_EMAIL") or "").strip()
        or (os.getenv("MESSAGE_FROM_EMAIL") or "").strip()
        or EMAIL_HOST_USER
        or "noreply@localhost"
    )
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Auto: serve media from Django on hosted installs unless explicitly disabled.
SERVE_MEDIA_IN_PRODUCTION = resolve_bool(
    "SERVE_MEDIA_IN_PRODUCTION",
    default=IS_HOSTED or not DEBUG,
)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Requests slower than this are logged by RequestDurationLogMiddleware —
# on LiteSpeed/Passenger each slow request holds one of the few LSAPI
# children, so these warnings pinpoint what triggers "max children" errors.
SLOW_REQUEST_MS = int(os.getenv("SLOW_REQUEST_MS", "2000"))

LOG_LEVEL = os.getenv("DJANGO_LOG_LEVEL", "INFO" if not DEBUG else "DEBUG")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {
            "format": "[{levelname}] {asctime} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}

# ---------------------------------------------------------------------------
# Production hardening (auto when hosted / DEBUG=False)
# ---------------------------------------------------------------------------

if not DEBUG:
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    SECURE_REFERRER_POLICY = "same-origin"
    SECURE_SSL_REDIRECT = resolve_bool("SECURE_SSL_REDIRECT", default=True)
    SESSION_COOKIE_SECURE = resolve_bool("SESSION_COOKIE_SECURE", default=True)
    CSRF_COOKIE_SECURE = resolve_bool("CSRF_COOKIE_SECURE", default=True)
    SESSION_COOKIE_HTTPONLY = True
    CSRF_COOKIE_HTTPONLY = False
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = resolve_bool(
        "SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True
    )
    SECURE_HSTS_PRELOAD = resolve_bool("SECURE_HSTS_PRELOAD", default=False)
