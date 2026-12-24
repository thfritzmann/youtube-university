"""ISBN validation, normalisation and ISBN-10 <-> ISBN-13 conversion."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Tuple, Union

_ISBN_CANDIDATE_RE = re.compile(
    r"(?:ISBN(?:-1[03])?:?\s*)?((?:97[89][\s-]?)?(?:\d[\s-]?){9}[\dXx])"
)

# Like the candidate pattern, but never crosses a line break (so lists of
# ISBNs on consecutive lines stay separate) and never matches part of a
# longer number.
_ISBN_LIST_TOKEN_RE = re.compile(
    r"(?<![\dA-Za-z])(?:ISBN(?:-1[03])?:?[ \t]*)?((?:97[89][ \t-]?)?(?:\d[ \t-]?){9}[\dXx])(?![\dXx])",
    re.IGNORECASE,
)


def clean_isbn(raw: str) -> str:
    """Strip spaces/hyphens/prefixes and upper-case the check digit."""
    if raw is None:
        return ""
    text = str(raw).strip()
    text = re.sub(r"(?i)^isbn(?:-1[03])?:?\s*", "", text)
    text = re.sub(r"[\s\-_.]", "", text)
    return text.upper()


def is_valid_isbn10(isbn: str) -> bool:
    s = clean_isbn(isbn)
    if len(s) != 10 or not s[:9].isdigit() or not (s[9].isdigit() or s[9] == "X"):
        return False
    total = sum((10 - i) * int(ch) for i, ch in enumerate(s[:9]))
    total += 10 if s[9] == "X" else int(s[9])
    return total % 11 == 0


def is_valid_isbn13(isbn: str) -> bool:
    s = clean_isbn(isbn)
    if len(s) != 13 or not s.isdigit() or not s.startswith(("978", "979")):
        return False
    total = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(s[:12]))
    check = (10 - total % 10) % 10
    return check == int(s[12])


def isbn10_to_13(isbn: str) -> str:
    """Convert a valid ISBN-10 to ISBN-13, or return '' if not convertible."""
    s = clean_isbn(isbn)
    if not is_valid_isbn10(s):
        return ""
    core = "978" + s[:9]
    total = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(core))
    check = (10 - total % 10) % 10
    return core + str(check)


def isbn13_to_10(isbn13: str) -> str:
    """Convert an ISBN-13 with a 978 prefix to ISBN-10, or return ''."""
    s = clean_isbn(isbn13)
    if not is_valid_isbn13(s) or not s.startswith("978"):
        return ""
    core = s[3:12]
    total = sum((10 - i) * int(ch) for i, ch in enumerate(core))
    check = (11 - total % 11) % 11
    return core + ("X" if check == 10 else str(check))


def normalize_isbn(raw: str) -> Tuple[str, str]:
    """Return ``(isbn13, isbn10)`` for any valid ISBN-10/13 input.

    Invalid input yields ``("", "")`` so callers can reject it. A 979-prefixed
    ISBN-13 legitimately has no ISBN-10 counterpart.
    """
    s = clean_isbn(raw)
    if is_valid_isbn13(s):
        return s, isbn13_to_10(s)
    if is_valid_isbn10(s):
        return isbn10_to_13(s), s
    return "", ""


def extract_isbn(text: str) -> str:
    """Find the first ISBN-like token inside free text and return normalised 13/10 string."""
    if not text:
        return ""
    for match in _ISBN_CANDIDATE_RE.finditer(text):
        cand = clean_isbn(match.group(1))
        isbn13, isbn10 = normalize_isbn(cand)
        if isbn13 or isbn10:
            return isbn13 or isbn10
    return ""


def parse_isbn_list(text: str) -> Tuple[list[str], list[str]]:
    """Find every ISBN in a list of ISBNs supplied as free text.

    Accepts one ISBN per line, comma / tab / space separated lists and rows
    copied from a spreadsheet (``9780470169827, Organic Chemistry, 2007``).

    Returns ``(isbns, invalid)``:

    * ``isbns`` - unique valid ISBNs in input order. Each is normalised to its
      ISBN-13 form when one exists, so an ISBN-10 and its ISBN-13 counterpart
      count as the same book.
    * ``invalid`` - ISBN-like numbers that failed the check-digit test.
    """
    isbns: list[str] = []
    seen: set[str] = set()
    invalid: list[str] = []
    invalid_seen: set[str] = set()
    for line in (text or "").splitlines():
        for match in _ISBN_LIST_TOKEN_RE.finditer(line):
            candidate = clean_isbn(match.group(1))
            isbn13, isbn10 = normalize_isbn(candidate)
            if isbn13 or isbn10:
                key = isbn13 or isbn10
                if key not in seen:
                    seen.add(key)
                    isbns.append(key)
            elif candidate and candidate not in invalid_seen:
                invalid_seen.add(candidate)
                invalid.append(candidate)
    return isbns, invalid


def load_isbn_file(path: Union[str, Path]) -> Tuple[list[str], list[str]]:
    """Read a text / CSV file and return :func:`parse_isbn_list` of its contents."""
    content = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    return parse_isbn_list(content)


def same_isbn(a: str, b: str) -> bool:
    """True when two ISBN strings denote the same book (10 vs 13 aware)."""
    na = normalize_isbn(a)
    nb = normalize_isbn(b)
    if not (na[0] or na[1]) or not (nb[0] or nb[1]):
        return clean_isbn(a) == clean_isbn(b) != ""
    return (na[0] and na[0] == nb[0]) or (na[1] and na[1] == nb[1])
