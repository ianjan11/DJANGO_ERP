from django.core.validators import RegexValidator

# These values end up in DDL (CREATE DATABASE / CREATE ROLE), where bound
# parameters are not available. Validate strictly, and enforce the same
# pattern with a database CheckConstraint so nothing can bypass it.
IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]{2,62}$"
ACCOUNT_CODE_PATTERN = r"^[a-z][a-z0-9_]{2,29}$"

identifier_validator = RegexValidator(
    IDENTIFIER_PATTERN,
    "Must start with a lowercase letter and contain only lowercase letters, "
    "digits and underscores (3-63 characters).",
)

account_code_validator = RegexValidator(
    ACCOUNT_CODE_PATTERN,
    "Must start with a lowercase letter and contain only lowercase letters, "
    "digits and underscores (3-30 characters).",
)