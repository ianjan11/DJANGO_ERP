

def resolve_template(request, search_template, partial_template, main_template):
    source = request.GET.get("source", "").strip().lower()
    is_htmx = request.headers.get("HX-Request") == "true"

    if is_htmx and source == "search":
        return search_template

    if is_htmx and not source:
        return partial_template

    return main_template