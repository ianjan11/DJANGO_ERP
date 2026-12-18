# data_exchange/templatetags/export_tags.py
from django import template
from django.urls import reverse

from data_exchange.models import ExportProfile          # adjust path if different
from data_exchange.registry import RESOURCE_REGISTRY

register = template.Library()


@register.inclusion_tag("data_exchange/export.html", takes_context=True)
def export_modal(context, resource_key):
    request = context["request"]
    cfg = RESOURCE_REGISTRY[resource_key]
    resource_cls = cfg["resource"]
    allowed = resource_cls.EXPORT_FIELDS

    def clean(fields):
        # never trust stored data: keep only fields the resource still exposes
        return [f for f in (fields or []) if f in allowed]

    # ── System templates declared on the resource ──
    system = []
    for key, tpl in resource_cls.EXPORT_TEMPLATES.items():
        system.append({
            "id": f"system:{key}",
            "label": tpl["label"],
            "fields": clean(tpl.get("fields")) or list(allowed),   # None -> all fields
            "format": tpl.get("format", "xlsx"),
        })

    # ── The current user's saved profiles ──
    profiles = ExportProfile.objects.filter(
        company=request.company,
        user=request.user,
        resource_key=resource_key,
    ).order_by("name")

    user_templates = [
        {
            "id": f"profile:{p.pk}",
            "label": p.name,
            "fields": clean(p.fields),
            "format": p.file_format,
            "is_default": p.is_default,
        }
        for p in profiles
    ]

    # ── What is preselected: user default -> resource default -> first system ──
    initial = next((t["id"] for t in user_templates if t["is_default"]), None)
    if initial is None:
        initial = f"system:{getattr(resource_cls, 'DEFAULT_EXPORT_TEMPLATE', 'all')}"
    if initial not in {t["id"] for t in system + user_templates}:
        initial = system[0]["id"] if system else ""

    template_data = {
        "templates": {
            t["id"]: {"fields": t["fields"], "format": t["format"]}
            for t in system + user_templates
        },
        "initial": initial,
    }

    return {
        "csrf_token": context.get("csrf_token"),
        "resource_key": resource_key,
        "label": cfg["label"],
        "fields": [{"name": n, "label": l} for n, l in allowed.items()],
        "export_url": reverse("data_exchange:export", args=[resource_key]),
        "system_templates": system,
        "user_templates": user_templates,
        "initial": initial,
        "template_data": template_data,
    }