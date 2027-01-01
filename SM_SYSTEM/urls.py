
"""
URL configuration for SM_SYSTEM project.
"""

from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView


# ============================================================
# CUSTOM ERROR HANDLERS
# ============================================================

handler403 = "core.views.errors.permission_denied"
handler400 = "core.views.errors.bad_request"
handler404 = "core.views.errors.page_not_found"
handler500 = "core.views.errors.server_error"


# ============================================================
# URL PATTERNS
# ============================================================

urlpatterns = [

    # --------------------------------------------------------
    # ADMIN
    # --------------------------------------------------------

    path("admin/", admin.site.urls),

    # --------------------------------------------------------
    # ROOT
    # --------------------------------------------------------

    path(
        "",
        RedirectView.as_view(
            pattern_name="users:home",
            permanent=False,
        ),
    ),

    # --------------------------------------------------------
    # APPLICATIONS
    # --------------------------------------------------------

    path("", include("users.urls")),
    path("", include("sales.urls")),
    path("", include("accounting.urls")),
    path("", include("inventory.urls")),
    path("", include("purchases.urls")),
    path("", include("core.urls")),
    path("", include("data_exchange.urls")),
    path("documents/", include("documents.urls")),

]


# ============================================================
# DEVELOPMENT TOOLS
# ============================================================

if settings.DEBUG:
    urlpatterns += [
        path("__debug__/", include("debug_toolbar.urls")),
    ]

