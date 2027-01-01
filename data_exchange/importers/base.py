"""Shared importer contract. Subclass once per importable model."""
import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from django.core.exceptions import ValidationError  # add to imports
import tablib
from import_export.widgets import ForeignKeyWidget
from django.db.models import UniqueConstraint
from django.db.models.functions import Lower
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist
from core.utils.company_roles import has_company_permission
from .mapping_engine import MappingEngine
logger = logging.getLogger(__name__)

TRUE_VALUES = {"1", "true", "yes", "y", "t", "active", "enabled", "available"}
FALSE_VALUES = {"0", "false", "no", "n", "f", "inactive", "disabled", "unavailable"}


@dataclass
class PreparedImport:
    dataset: tablib.Dataset
    row_numbers: list
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    row_results: dict = field(default_factory=dict)   # {row_number: {"errors": [...], "action": str}}

    @property
    def ok(self):
        return not self.errors


class BaseImporter:
    # ── declare in subclasses ──
    FIELD_MAPPINGS = {}               # label, aliases, required, readonly, type, lookup, min, max_length
    EXCLUDED_FIELDS = frozenset()     # on the Resource but never importable
    UNIQUE_KEY = None                 # target field used for duplicate detection
    MODEL = None                      # model class: enables automatic unique-field checks
    COMPANY_FIELD = "company"
    UNIQUE_FIELDS = None              # None = detect from the model; () = off; ("barcode",) = explicit
    MAX_ERRORS = 500

    # class attributes
    FIELD_PERMISSIONS = {}  # {target: permission}; field is hidden/unmappable without it
    UPDATE_PERMISSION = None  # needed to UPDATE existing rows (add permission only creates)

    def __init__(self, request, resource):
        self.request = request
        self.company = request.company
        self.user = request.user
        self.resource = resource
        self.engine = MappingEngine()
        self._perm_cache = {}
        self._fields_cache = None

    # ── fields & mapping ──────────────────────────────────────────────
    # new helpers + get_fields
    def _can(self, permission):
        if not permission:
            return True
        if permission not in self._perm_cache:
            self._perm_cache[permission] = bool(has_company_permission(
                self.user, company=self.company, permission=permission))
        return self._perm_cache[permission]

    def _model_max_length(self, target):
        if self.MODEL is None:
            return None
        try:
            return getattr(self.MODEL._meta.get_field(target), "max_length", None)
        except FieldDoesNotExist:
            return None

    def can_import_field(self, name):
        return self._can(self.FIELD_PERMISSIONS.get(name))

    def get_fields(self):
        if self._fields_cache is None:
            self._fields_cache = {
                name: cfg
                for name, cfg in self.FIELD_MAPPINGS.items()
                if name in self.resource.fields
                   and not cfg.get("readonly", False)
                   and name not in self.EXCLUDED_FIELDS
                   and self.can_import_field(name)
            }

        return self._fields_cache

    def map_fields(self, headers):
        return self.engine.suggest(headers, self.get_fields())

    def validate_mapping(self, mapping, headers):
        return self.engine.validate(mapping, self.get_fields(), headers)

    # ── unique, optionally-blank fields (barcode, etc.) ───────────────
    def get_unique_rules(self):
        """
        Fields that must be unique *when filled in*: [{field, scoped, ci}].
        Detected from the model (unique=True fields, UniqueConstraint on
        (field,) or (field, company), and Lower(field) constraints), so every
        importer gets the check by just declaring MODEL. Blank values are never
        compared - an empty barcode is not a duplicate of another empty barcode.
        """
        if self.UNIQUE_FIELDS is not None:
            return [{"field": f, "scoped": True, "ci": False} for f in self.UNIQUE_FIELDS]
        model = self.MODEL
        if model is None:
            return []
        rules = {}

        def add(name, scoped, ci=False):
            if not name or name == self.COMPANY_FIELD or name == self.UNIQUE_KEY:
                return
            r = rules.setdefault(name, {"field": name, "scoped": scoped, "ci": ci})
            r["scoped"] = r["scoped"] and scoped     # a global rule is stricter
            r["ci"] = r["ci"] or ci

        for f in model._meta.concrete_fields:
            if f.unique and not f.primary_key:
                add(f.name, False)
        for c in model._meta.constraints:
            if not isinstance(c, UniqueConstraint):
                continue
            if c.fields:
                others = [x for x in c.fields if x != self.COMPANY_FIELD]
                if len(others) == 1:
                    add(others[0], self.COMPANY_FIELD in c.fields)
            elif c.expressions:
                lowers = [e for e in c.expressions if isinstance(e, Lower)]
                names = [getattr(e, "name", None) for e in c.expressions if not isinstance(e, Lower)]
                others = [n for n in names if n and n != self.COMPANY_FIELD]
                if len(lowers) == 1 and not others:
                    src = lowers[0].source_expressions[0]
                    add(getattr(src, "name", None), self.COMPANY_FIELD in names, True)
        return list(rules.values())

    def get_unique_owners(self, rule, values):
        """{compared value: (owner key, same_company)} for values already stored."""
        qs = self.MODEL._default_manager.all()
        if rule["scoped"] and self.COMPANY_FIELD:
            qs = qs.filter(**{self.COMPANY_FIELD: self.company})
        key = self.UNIQUE_KEY or "pk"
        company_col = f"{self.COMPANY_FIELD}_id"
        has_company = any(f.attname == company_col for f in self.MODEL._meta.concrete_fields)
        cols = [key] + ([company_col] if has_company else [])
        field = rule["field"]
        if rule["ci"]:
            qs = qs.annotate(_cmp=Lower(field)).filter(_cmp__in=[v.lower() for v in values])
            rows = qs.values_list("_cmp", *cols)
        else:
            rows = qs.filter(**{f"{field}__in": list(values)}).values_list(field, *cols)
        out = {}
        for row in rows:
            same = (not has_company) or str(row[2]) == str(self.company.pk)
            out[str(row[0])] = (str(row[1]), same)
        return out

    def _check_unique_fields(self, targets, cleaned, results, fields):
        key_label = fields[self.UNIQUE_KEY]["label"] if self.UNIQUE_KEY in fields else "another record"
        for rule in self.get_unique_rules():
            f = rule["field"]
            if f not in targets or f == self.UNIQUE_KEY:
                continue
            norm = (lambda v: v.lower()) if rule["ci"] else (lambda v: v)
            filled = [d[f] for _, d in cleaned if d.get(f)]
            if not filled:
                continue                                  # blanks are never duplicates
            owners = self.get_unique_owners(rule, set(filled))
            first = {}
            for row_number, data in cleaned:
                value = data.get(f) or ""
                if not value:
                    continue
                k = norm(value)
                problems = results[row_number]["errors"]
                if k in first:
                    problems.append({"field": fields[f]["label"], "target": f,
                                     "message": f"'{value}' duplicates row {first[k]} in this file"})
                    continue
                else:
                    first[k] = row_number
                owner = owners.get(k)
                if owner:
                    owner_key, same = owner
                    own_key = (data.get(self.UNIQUE_KEY) or "") if self.UNIQUE_KEY else ""
                    if same and own_key and own_key.lower() == owner_key.lower():
                        continue                          # the row being updated owns it
                    who = f"{key_label} '{owner_key}'" if same else "a record of another company"
                    problems.append({"field": fields[f]["label"], "target": f,
                                     "message": f"'{value}' is already used by {who}"})

    # ── hooks for model-specific rules ────────────────────────────────
    def get_choices(self, target):
        """{lowercase input: stored value}. Empty dict = accept anything."""
        return {}

    def validate_row(self, data):
        """Business rules on one converted row. Return a list of messages."""
        return []

    def get_existing_keys(self, keys):
        """Return the subset of `keys` already stored for this company."""
        return set()

    # ── value conversion ──────────────────────────────────────────────
    def convert_value(self, target, cfg, raw):
        value = "" if raw is None else str(raw).strip()
        if value == "":
            if cfg.get("required"):
                raise ValueError("is required")
            return ""

        kind = cfg["type"]
        if kind == "string":
            limit = cfg.get("max_length") or self._model_max_length(target)
            if limit and len(value) > limit:
                raise ValueError(f"must be at most {limit} characters")
            return value

        if kind == "integer":
            try:
                return str(int(Decimal(value.replace(",", ""))))
            except (InvalidOperation, ValueError):
                raise ValueError("must be a whole number")

        if kind == "decimal":
            cleaned = value.replace(",", "").replace(" ", "").lstrip("$€£¥")
            try:
                number = Decimal(cleaned)
            except InvalidOperation:
                raise ValueError("must be a number")
            if not number.is_finite():
                raise ValueError("must be a number")
            if "min" in cfg and number < cfg["min"]:
                raise ValueError(f"must be at least {cfg['min']}")
            if "max" in cfg and number > cfg["max"]:
                raise ValueError(f"must be at most {cfg['max']}")
            return format(number, "f")

        if kind == "boolean":
            lowered = value.lower()
            if lowered in TRUE_VALUES:
                return "1"
            if lowered in FALSE_VALUES:
                return "0"
            raise ValueError("must be yes/no, true/false or active/inactive")

        if kind == "choice":
            choices = self.get_choices(target)
            if not choices:
                return value
            try:
                return choices[value.lower()]
            except KeyError:
                raise ValueError(f"must be one of: {', '.join(sorted(set(choices.values())))}")

        return value  # "relation": checked later against the resource widget

    def _check_relation(self, target, data, cache):
        key = (target, data[target])
        if key not in cache:
            try:
                self.resource.fields[target].clean(dict(data))
                cache[key] = None
            except ObjectDoesNotExist:
                cache[key] = f"'{data[target]}' was not found"
            except ValueError as exc:
                # Field.clean wraps it as "Column 'x': message"
                cache[key] = str(exc).split(": ", 1)[-1]
        if cache[key]:
            raise ValueError(cache[key])

    # ── validation / preview ──────────────────────────────────────────
    def clean_row(self, targets, raw, cache):
        """Convert + validate ONE row. Returns (clean_data, errors)."""
        fields = self.get_fields()
        data, errors = {}, []

        def err(target, message):
            errors.append({"field": fields[target]["label"] if target else "",
                           "target": target, "message": message})

        for target in targets:
            try:
                data[target] = self.convert_value(target, fields[target], raw.get(target, ""))
            except ValueError as exc:
                err(target, str(exc))
                data[target] = ""

        for target in targets:
            if fields[target]["type"] == "relation" and data[target]:
                try:
                    self._check_relation(target, data, cache)
                except ValueError as exc:
                    err(target, str(exc))

        for message in self.validate_row(data):
            err("", message)
        return data, errors

    def prepare(self, targets, rows):
        """
        rows: [(sheet_row_number, {target: raw value})] for the INCLUDED rows.
        Runs per-row rules, then the file-wide checks (duplicates, existing
        records, update permission).
        """
        fields = self.get_fields()
        out = tablib.Dataset(headers=targets)
        results, cleaned, seen, cache = {}, [], {}, {}

        for row_number, raw in rows:
            data, row_errors = self.clean_row(targets, raw, cache)
            if self.UNIQUE_KEY and data.get(self.UNIQUE_KEY):
                key = data[self.UNIQUE_KEY].lower()
                if key in seen:
                    row_errors.append({
                        "field": fields[self.UNIQUE_KEY]["label"],
                        "target": self.UNIQUE_KEY,
                        "message": f"duplicates row {seen[key]} in this file",
                    })
                else:
                    seen[key] = row_number
            results[row_number] = {"errors": row_errors, "action": "create"}
            cleaned.append((row_number, data))
            out.append([data.get(t, "") for t in targets])

        warnings = []
        if self.UNIQUE_KEY and self.UNIQUE_KEY in targets and cleaned:
            keys = {d[self.UNIQUE_KEY] for _, d in cleaned if d.get(self.UNIQUE_KEY)}
            existing = {str(k).lower() for k in self.get_existing_keys(keys)}

            updates = 0
            for row_number, data in cleaned:
                if (data.get(self.UNIQUE_KEY) or "").lower() in existing:
                    results[row_number]["action"] = "update"
                    updates += 1

            if updates:
                can_update = (
                    not self.UPDATE_PERMISSION
                    or has_company_permission(
                        user=self.user,
                        company=self.company,
                        permission=self.UPDATE_PERMISSION,
                    )
                )
                if can_update:
                    warnings.append(
                        f"{updates} row(s) match existing records and will be updated."
                    )
                else:
                    # Create-only users must not overwrite existing records.
                    for row_number, _ in cleaned:
                        if results[row_number]["action"] == "update":
                            results[row_number]["errors"].append({
                                "field": "",
                                "target": "",
                                "message": (
                                    "You do not have permission to update "
                                    "existing records"
                                ),
                            })

        self._check_unique_fields(targets, cleaned, results, fields)

        errors = [
            {"row": rn, **e}
            for rn, res in results.items()
            for e in res["errors"]
        ]
        if not rows:
            errors.append({
                "row": 0, "field": "", "target": "",
                "message": "There are no rows to import.",
            })

        return PreparedImport(
            out,
            [rn for rn, _ in rows],
            errors[: self.MAX_ERRORS],
            warnings,
            results,
        )


    # ── simulate / execute ────────────────────────────────────────────
    def simulate(self, prepared):
        """Full dry run through the Resource; the transaction is rolled back."""
        return self._run(prepared, dry_run=True)

    def execute(self, prepared):
        """
        Real import. The default uses the Resource (all-or-nothing transaction).
        Override to delegate to a domain service when business operations
        (stock moves, journal entries...) must run for each row.
        """
        return self._run(prepared, dry_run=False)

    def _sheet_row(self, prepared, number):
        i = number - 1
        return prepared.row_numbers[i] if 0 <= i < len(prepared.row_numbers) else number + 1

    @contextmanager
    def _cached_lookups(self):
        """
        Query each distinct foreign key value once per run, not once per row.
        The cache is dropped afterwards, so a dry run never leaks into a real one.
        Assumes a lookup depends only on the cell value, not on other columns.
        """
        widgets = [f.widget for f in self.resource.fields.values()
                   if isinstance(f.widget, ForeignKeyWidget)]

        def cached(lookup):
            cache = {}

            def get(value, row, **kwargs):
                if value not in cache:
                    cache[value] = lookup(value, row, **kwargs)
                return cache[value]

            return get

        for widget in widgets:
            widget.get_instance_by_lookup_fields = cached(widget.get_instance_by_lookup_fields)
        try:
            yield
        finally:
            for widget in widgets:
                widget.__dict__.pop("get_instance_by_lookup_fields", None)

    def _run(self, prepared, dry_run):
        with self._cached_lookups():
            result = self.resource.import_data(
                prepared.dataset,
                dry_run=dry_run,
                raise_errors=False,
                use_transactions=True,
                user=self.user,
            )
        errors = []


        for number, row_errors in result.row_errors():
            for item in row_errors:
                logger.error("Import row failed | company=%s | row=%s\n%s",
                             self.company.pk, number, getattr(item, "traceback", ""))
                safe = (str(item.error)[:200]
                        if isinstance(item.error, (ValueError, ValidationError))
                        else "The row could not be saved.")
                errors.append({"row": self._sheet_row(prepared, number), "field": "", "message": safe})

        for invalid in result.invalid_rows:
            row = self._sheet_row(prepared, invalid.number)
            for fname, messages in invalid.error_dict.items():
                for message in messages:
                    errors.append({"row": row, "field": fname, "message": str(message)})

        for base in getattr(result, "base_errors", []):
            errors.append({"row": 0, "field": "", "message": str(base.error)[:200]})

        totals = dict(getattr(result, "totals", {}) or {})
        return {
            "ok": not errors and not result.has_errors() and not result.has_validation_errors(),
            "dry_run": dry_run,
            "totals": {k: totals.get(k, 0) for k in ("new", "update", "skip", "error", "invalid")},
            "error_count": len(errors),
            "errors": errors[: self.MAX_ERRORS],
        }