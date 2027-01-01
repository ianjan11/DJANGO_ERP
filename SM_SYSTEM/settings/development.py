from .base import *
from dotenv import load_dotenv

load_dotenv(BASE_DIR / ".env")

DEBUG = True

ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "web",
    "django_erp_web",
    "*",  # Optional: quick test in dev only to confirm DisallowedHost
]

INTERNAL_IPS = [
    "127.0.0.1",
    "localhost",]



from django.conf import settings

DEBUG_TOOLBAR_CONFIG = {
    "SHOW_TOOLBAR_CALLBACK": lambda request: settings.DEBUG,
}


if DEBUG:
    INSTALLED_APPS += ["debug_toolbar"]
    if "debug_toolbar.middleware.DebugToolbarMiddleware" not in MIDDLEWARE:
        # Place after GZip/WhiteNoise/Security and before or alongside session/common middleware
        insert_at = MIDDLEWARE.index("django.contrib.sessions.middleware.SessionMiddleware")
        MIDDLEWARE.insert(insert_at, "debug_toolbar.middleware.DebugToolbarMiddleware")