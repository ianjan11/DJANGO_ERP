from django import template

from documents.registry import SOURCE_REGISTRY

register = template.Library()


@register.simple_tag
def pdf_can_share(source, hide_share=False):
    """True when the source is marked shareable in the registry (and the caller didn't force-hide it).

    Keeps the Share modal in sync with the registry so the two can never disagree.
    """
    if hide_share:
        return False
    return bool(SOURCE_REGISTRY.get(source, {}).get("shareable"))