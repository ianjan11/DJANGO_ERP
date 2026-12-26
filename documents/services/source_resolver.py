from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404

from core.utils.company_roles import has_company_permission
from documents.registry import SOURCE_REGISTRY

def get_source_config(source):
    config = SOURCE_REGISTRY.get(source)
    if not config:
        raise Http404("Document source not registered")
    return config


def assert_can_view(user, config, company):
    """Default Django view permission of the model, unless the source overrides it."""
    perm = config.get("permission")
    if not has_company_permission(user, company, perm):
        raise PermissionDenied("You do not have permission to print this document.")


def scoped_queryset(company, config):
    """Fail closed: no company, no documents. The company filter can never be skipped."""
    if company is None:
        raise PermissionDenied("No active company.")

    qs = config["model"]._default_manager.filter(**{config.get("company_field", "company"): company})
    if config.get("queryset_filter"):
        qs = qs.filter(**config["queryset_filter"])
    if config.get("select_related"):
        qs = qs.select_related(*config["select_related"])
    return qs


def get_document(company, source, pk):
    """Cross-company ids return 404 (not 403) so existence is never leaked."""
    config = get_source_config(source)
    return config, get_object_or_404(scoped_queryset(company, config), pk=pk)


def build_document_data(company, source, pk):
    config, doc = get_document(company, source, pk)

    relation = config.get("line_relation", "lines")
    if relation is None:                      # e.g. payments: no lines, the builder supplies rows
        return {"doc": doc, "items": [], "config": config}

    manager = getattr(doc, relation)
    wanted = config.get("line_items", "all")

    if wanted == "all":
        items = manager.all()
    else:
        if not isinstance(wanted, (tuple, list)):
            wanted = (wanted,)
        items = manager.filter(line_type__in=wanted)

    if config.get("line_select_related"):
        items = items.select_related(*config["line_select_related"])

    if config.get("line_prefetch"):
        items = items.prefetch_related(*config["line_prefetch"])

    return {"doc": doc, "items": items, "config": config}




