import re
import unicodedata


def normalize_header(value):
    value = unicodedata.normalize("NFKC", str(value))
    value = value.strip().casefold()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return value.strip("_")