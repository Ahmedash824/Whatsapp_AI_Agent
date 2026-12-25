"""Phone numbers are compared as bare digits in international format, e.g. 201001234567."""
import re


def normalize_phone(value: str) -> str:
    return re.sub(r'[\s\-+()]', '', value)
