def get_blank_export_templates(resource_cls):
    templates = getattr(resource_cls, "EXPORT_TEMPLATES", {})

    return [
        {
            "id": f"blank:{key}",
            "label": template["label"],
            "format": template.get("format", "xlsx"),
            "fields": template.get("fields") or list(resource_cls.EXPORT_FIELDS),
        }
        for key, template in templates.items()
        if template.get("blank", False)
    ]