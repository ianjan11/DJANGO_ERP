"""Shared, model-agnostic field mapping (automatic + manual)."""
import datetime

import tablib

from data_exchange.utils.normalize_header import normalize_header

EXACT_SCORE = 1.0
LABEL_SCORE = 0.95
ALIAS_START = 0.90
ALIAS_STEP = 0.01
ALIAS_FLOOR = 0.60
AMBIGUITY_GAP = 0.05


class MappingError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def clean_cell(value):
    """Normalise one spreadsheet cell to a stripped string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))          # 6001234567890.0 -> "6001234567890"
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    return str(value).strip()


def level(score):
    if score >= 0.9:
        return "high"
    if score >= 0.75:
        return "medium"
    return "low"


class MappingEngine:

    # ── automatic suggestions ─────────────────────────────────────────
    def suggest(self, headers, fields):
        """
        headers: [{"original", "normalized"}]
        fields:  {target: config}  (already filtered by importer.get_fields())
        """
        candidates = {name: [] for name in fields}

        for name, cfg in fields.items():
            canonical = normalize_header(name)
            label = normalize_header(cfg.get("label", ""))
            aliases = [normalize_header(a) for a in cfg.get("aliases", [])]

            for header in headers:
                norm = header["normalized"]
                if norm == canonical:
                    score = EXACT_SCORE
                elif label and norm == label:
                    score = LABEL_SCORE
                elif norm in aliases:
                    score = max(ALIAS_FLOOR, ALIAS_START - ALIAS_STEP * aliases.index(norm))
                else:
                    continue
                candidates[name].append((score, header["original"]))

        # Global greedy assignment: best pairs first, one source per target.
        pairs = sorted(
            ((score, order, name, source)
             for order, name in enumerate(fields)
             for score, source in candidates[name]),
            key=lambda p: (-p[0], p[1]),
        )
        assigned, used = {}, set()
        for score, _, name, source in pairs:
            if name in assigned or source in used:
                continue
            assigned[name] = (source, score)
            used.add(source)

        result = {}
        for name, cfg in fields.items():
            source, score = assigned.get(name, (None, 0.0))
            ranked = sorted(candidates[name], key=lambda c: -c[0])
            ambiguous = (
                source is not None
                and score < EXACT_SCORE
                and any(
                    other != source and score - s <= AMBIGUITY_GAP
                    for s, other in ranked
                )
            )
            result[name] = {
                "label": cfg["label"],
                "target": name,
                "type": cfg["type"],
                "required": cfg.get("required", False),
                "source": source,
                "matched": source is not None,
                "confidence": round(score, 2),
                "confidence_level": level(score) if source else "none",
                "status": ("ambiguous" if ambiguous
                           else "matched" if source else "unmatched"),
                "alternatives": [s for _, s in ranked if s != source],
            }

        unmapped = [h["original"] for h in headers if h["original"] not in used]
        missing = [n for n, m in result.items() if m["required"] and not m["matched"]]
        return {
            "fields": result,
            "unmapped_headers": unmapped,
            "missing_required": missing,
            "ambiguous": [n for n, m in result.items() if m["status"] == "ambiguous"],
            "can_continue": not missing,
        }

    @staticmethod
    def sources_from(suggestion):
        return {n: m["source"] for n, m in suggestion["fields"].items()}

    # ── manual mapping validation ─────────────────────────────────────
    def validate(self, mapping, fields, headers):
        """Returns a clean {target: source|None}; raises MappingError."""
        if not isinstance(mapping, dict):
            raise MappingError(["Invalid mapping payload."])

        valid_sources = {h["original"] for h in headers}
        errors, clean, seen = [], {}, {}

        for target in mapping:
            if target not in fields:
                errors.append(f"Unknown target field: {target}")

        for target, cfg in fields.items():
            source = mapping.get(target) or None
            if source is not None:
                if source not in valid_sources:
                    errors.append(f"Column '{source}' does not exist in the file.")
                elif source in seen:
                    errors.append(
                        f"Column '{source}' is mapped to both "
                        f"'{fields[seen[source]]['label']}' and '{cfg['label']}'."
                    )
                else:
                    seen[source] = target
            if source is None and cfg.get("required"):
                errors.append(f"'{cfg['label']}' must be mapped to a column.")
            clean[target] = source

        if errors:
            raise MappingError(errors)
        return clean

    # ── apply mapping ─────────────────────────────────────────────────
    def apply(self, dataset, mapping):
        """
        Returns (mapped_dataset, row_numbers). Headers become target field names.
        Fully blank rows are dropped; row_numbers keeps the original sheet row
        (header = row 1) so errors point at the right line.
        """
        headers = list(dataset.headers)
        targets = [t for t, s in mapping.items() if s]
        index = [headers.index(mapping[t]) for t in targets]

        out = tablib.Dataset(headers=targets)
        row_numbers = []
        for pos in range(len(dataset)):
            row = dataset[pos]
            values = [clean_cell(row[i]) for i in index]
            if not any(clean_cell(c) for c in row):
                continue
            out.append(values)
            row_numbers.append(pos + 2)
        return out, row_numbers
