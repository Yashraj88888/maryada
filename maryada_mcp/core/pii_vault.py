import re
import unicodedata

ID_PATTERNS = re.compile(
    r"(?<![\w])(?:[A-Z0-9._-]{1,100}@[A-Z0-9.-]{1,100}"
    r"|[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]{3}"
    r"|[A-Z]{5}[0-9]{4}[A-Z]"
    r"|[A-Z]{4}0[A-Z0-9]{6}"
    r"|(?:[X*]{4}[- ]?){2}[0-9]{4}"
    r"|[0-9]{4}[- ][0-9]{4}[- ][0-9]{4}|(?:\+91[- ]?)?[0-9]{6,})(?![\w])",
    re.IGNORECASE,
)
BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def is_valid_gstin(value: str) -> bool:
    if re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]{3}", value) is None:
        return False
    total = 0
    for index, character in enumerate(reversed(value[:-1])):
        product = BASE36.index(character) * (2 if index % 2 == 0 else 1)
        total += product // 36 + product % 36
    return BASE36[(-total) % 36] == value[-1]


def vault_remark(remark: str, limit: int = 160) -> str:
    normalized = unicodedata.normalize("NFKC", remark)
    normalized = "".join(
        character for character in normalized if unicodedata.category(character) not in {"Cf", "Cc"}
    )
    return ID_PATTERNS.sub("<ID>", normalized)[:limit]
