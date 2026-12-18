from data_exchange.registry import RESOURCE_REGISTRY


def export_context(request):

    if not request.user.is_authenticated:
        return {}

    resources = {}

    for key, config in RESOURCE_REGISTRY.items():

        resource = config["resource"]

        resources[key] = {
            "label": config["label"],
            "fields": [
                {
                    "name": name,
                    "label": label,
                }
                for name, label in resource.EXPORT_FIELDS.items()
            ],
        }

    return {
        "export_registry": resources,
    }