"""
FloodNow — Urban Flood Nowcasting System
Django project settings.
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = "dev-secret-key-not-for-production-use-change-me"

DEBUG = True

ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    "drf_spectacular",
    # Project apps
    "apps.rainfall",
    "apps.drainage",
    "apps.coupling",
    "apps.api",
    "apps.dashboard",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "floodnow.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "floodnow.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"

# --- REST Framework ---
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "FloodNow — Urban Flood Nowcasting API",
    "DESCRIPTION": "Real-time street-level flood prediction API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# --- Flood Nowcasting Settings ---

# Grid configuration (meters)
NOWCAST_GRID_RESOLUTION_M = 200  # 200m grid cells
NOWCAST_HORIZON_MIN = 120        # 2-hour forecast horizon
NOWCAST_STEP_MIN = 10            # 10-minute timesteps
NOWCAST_DEFAULT_METHOD = "advection"

# IDW interpolation
IDW_POWER = 2.0

# Advection decay
ADVECTION_DECAY_RATE = 0.005  # per minute

# Ensemble settings
ENSEMBLE_MEMBERS = 10
ENSEMBLE_MOTION_NOISE_STD = 0.3   # fraction of estimated motion
ENSEMBLE_INTENSITY_NOISE_STD = 0.2  # multiplicative noise std

# SCS Curve Number
SCS_IA_RATIO = 0.2  # Initial abstraction ratio (Ia = ratio * S)
DEFAULT_AMC = 2      # Antecedent Moisture Condition (1, 2, or 3)

# Hydraulics
ROUTING_METHOD = "muskingum"  # "muskingum" or "kinematic_wave"
MUSKINGUM_X = 0.2             # Weighting factor (0 = reservoir, 0.5 = full translation)
MASS_BALANCE_TOLERANCE = 0.05  # 5% tolerance

# Risk thresholds (flood volume m³)
FLOOD_RISK_THRESHOLDS = {
    "low": 0.0,
    "moderate": 50.0,
    "high": 200.0,
    "severe": 500.0,
}

# Logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "loggers": {
        "floodnow": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": True,
        },
        "core": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": True,
        },
        "apps": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": True,
        },
    },
}
