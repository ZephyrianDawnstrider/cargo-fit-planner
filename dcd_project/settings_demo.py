"""Isolated settings for the synthetic cargo MVP demo.

Run with DJANGO_SETTINGS_MODULE=dcd_project.settings_demo. No project database,
database router, or file logger is loaded in this mode.
"""

import os

from .settings import *  # noqa: F403

DEBUG = True
WEATHER_FREE_API_ENABLED = os.environ.get("CARGO_WEATHER_FREE_API_ENABLED", "").strip().lower() == "true"
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
ROOT_URLCONF = "dcd_project.urls_demo"
DATA_UPLOAD_MAX_MEMORY_SIZE = 300 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 300 * 1024
# Bounded multi-container exports include the selected reserve controls and a submit flag.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 104
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
DATABASE_ROUTERS = []
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}

# Explicit local personal-demo opt-in only; never enables production settings.
if os.environ.get("CARGO_OPEN_WATERS_PERSONAL_DEMO", "").lower() == "true":
    from optimization.openwaters import OpenWatersPersonalDemo
    VESSEL_DATA_PROVIDER = OpenWatersPersonalDemo()
