import mimetypes
from pathlib import Path
from urllib.parse import unquote, urlparse

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.exceptions import SuspiciousFileOperation
from django.template.loader import render_to_string
from django.utils._os import safe_join
from weasyprint import CSS, HTML, URLFetcher

# Your design tokens (colors, fonts, spacing) come from base.css; pdf.css is loaded AFTER it
# and neutralises the screen-only rules (flex body, 100vh, ...) for print.
BASE_CSS = getattr(settings, "PDF_BASE_CSS", "css/base.css")
PDF_CSS = "css/pdf.css"

_css_cache = {}


def _static_file(rel_path):
    found = finders.find(rel_path)
    if not found and getattr(settings, "STATIC_ROOT", None):
        try:
            candidate = Path(safe_join(settings.STATIC_ROOT, rel_path))
            found = candidate if candidate.exists() else None
        except SuspiciousFileOperation:
            found = None
    return found


def _stylesheet(rel_path):
    if not settings.DEBUG and rel_path in _css_cache:
        return _css_cache[rel_path]
    found = _static_file(rel_path)
    if not found:
        raise FileNotFoundError(f"PDF stylesheet not found in static files: {rel_path}")
    css = CSS(string=Path(found).read_text(encoding="utf-8"))
    _css_cache[rel_path] = css
    return css


def _local_path(url):
    """Map /static/... and /media/... straight to disk instead of an HTTP call to ourselves."""
    path = unquote(urlparse(url).path)
    static_url, media_url = settings.STATIC_URL or "", settings.MEDIA_URL or ""
    try:
        if static_url and path.startswith(static_url):
            return _static_file(path[len(static_url):])
        if media_url and path.startswith(media_url) and settings.MEDIA_ROOT:
            return safe_join(settings.MEDIA_ROOT, path[len(media_url):])
    except SuspiciousFileOperation:
        return None
    return None


def django_url_fetcher(url, *args, **kwargs):
    local = _local_path(url)
    if local and Path(local).is_file():
        return {
            "file_obj": open(local, "rb"),
            "mime_type": mimetypes.guess_type(str(local))[0] or "application/octet-stream",
        }
    fetcher = URLFetcher()
    return fetcher(url, *args, **kwargs)


def render_pdf(template_name, context, base_url=None):
    html = render_to_string(template_name, context)
    return HTML(string=html, base_url=base_url, url_fetcher=django_url_fetcher).write_pdf(
        stylesheets=[_stylesheet(BASE_CSS), _stylesheet(PDF_CSS)]
    )