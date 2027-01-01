import re

from import_export.widgets import ManyToManyWidget


class CompanyManyToManyWidget(ManyToManyWidget):
    """
    M2M by a code column, always scoped to the company.
    Accepts "A,B" or "A; B", is case-insensitive, de-duplicates, and
    REJECTS unknown codes instead of silently ignoring them.
    """
    _SPLIT = re.compile(r"[,;]")

    def __init__(self, model, company, field="code", separator=",",
                 queryset=None, **kwargs):
        if company is None:                       # fail closed
            raise ValueError("An active company is required.")
        self.company = company
        self.custom_queryset = queryset
        super().__init__(model, field=field, separator=separator, **kwargs)

    def get_queryset(self, value=None, row=None, *args, **kwargs):
        if self.custom_queryset is not None:
            return self.custom_queryset
        return self.model.objects.filter(company=self.company)

    def clean(self, value, row=None, **kwargs):
        if value is None or str(value).strip() == "":
            return []

        wanted, seen = [], set()
        for part in self._SPLIT.split(str(value)):
            part = part.strip()
            if part and part.lower() not in seen:
                seen.add(part.lower())
                wanted.append(part)
        if not wanted:
            return []

        found = {
            str(getattr(obj, self.field)).lower(): obj
            for obj in self.get_queryset(value, row).filter(
                **{f"{self.field}__in": wanted}
            )
        }

        missing = [w for w in wanted if w.lower() not in found]
        if missing:
            raise ValueError(f"Unknown tax name(s): {', '.join(missing)}")
        return [found[w.lower()] for w in wanted]

    def render(self, value, obj=None, **kwargs):
        if value is None:
            return ""
        return self.separator.join(
            sorted(str(getattr(o, self.field)) for o in value.all())
        )