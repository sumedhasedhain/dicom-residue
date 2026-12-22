"""Pattern detectors, identifier matching and masking.

Everything in this module is a heuristic and none of it comes from the DICOM standard.
FAIL means strong evidence of an identifier; REVIEW means a person has to decide.
"""

import csv
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

FAIL = "fail"
REVIEW = "review"

MAX_KNOWN_BYTES = 50 * 1024 * 1024

# Words that say "this is a stand-in, not a person".
PLACEHOLDER_WORDS = frozenset(
    [
        "anon",
        "anonym",
        "anonymous",
        "anonymized",
        "anonymised",
        "deidentified",
        "deid",
        "de",
        "identified",
        "id",
        "removed",
        "redacted",
        "unknown",
        "none",
        "dummy",
        "subject",
        "subj",
        "sub",
        "patient",
        "pat",
        "pseudo",
        "pseudonym",
        "study",
        "site",
        "case",
        "participant",
        "trial",
        "phantom",
        "test",
        "null",
        "na",
        "not",
        "available",
        "applicable",
        "x",
        "xx",
        "xxx",
        "xxxx",
    ]
)

# Imaging and anatomy words that are also surnames, or that follow "DR" and "MS" in protocol
# names. A match on one of these alone is ambiguous, so it is never a FAIL.
VOCABULARY = frozenset(
    [
        "abdomen",
        "abdominal",
        "acquisition",
        "acute",
        "adult",
        "angio",
        "ankle",
        "anterior",
        "aorta",
        "arm",
        "arterial",
        "axial",
        "back",
        "barium",
        "best",
        "biopsy",
        "black",
        "blade",
        "body",
        "bone",
        "bowel",
        "brain",
        "breast",
        "cardiac",
        "carotid",
        "cervical",
        "chest",
        "clavicle",
        "colon",
        "contrast",
        "coronal",
        "cor",
        "cranial",
        "ct",
        "day",
        "delayed",
        "diffusion",
        "digital",
        "dual",
        "dose",
        "dynamic",
        "elbow",
        "eye",
        "face",
        "fast",
        "fat",
        "femur",
        "field",
        "fine",
        "finger",
        "follow",
        "foot",
        "forearm",
        "frontal",
        "gated",
        "gray",
        "grey",
        "hand",
        "head",
        "heart",
        "heel",
        "hip",
        "image",
        "images",
        "kidney",
        "knee",
        "lateral",
        "left",
        "leg",
        "lesion",
        "lesions",
        "liver",
        "localizer",
        "long",
        "low",
        "lumbar",
        "lung",
        "may",
        "medium",
        "mark",
        "mr",
        "mri",
        "neck",
        "oblique",
        "orbit",
        "pancreas",
        "pelvis",
        "pet",
        "phase",
        "portable",
        "posterior",
        "post",
        "pre",
        "prone",
        "prostate",
        "protocol",
        "pulmonary",
        "ray",
        "renal",
        "rest",
        "rib",
        "ribs",
        "right",
        "routine",
        "sagittal",
        "sag",
        "scan",
        "scout",
        "screening",
        "series",
        "short",
        "shoulder",
        "sinus",
        "skull",
        "slice",
        "small",
        "soft",
        "spin",
        "spine",
        "spleen",
        "standard",
        "sternum",
        "stone",
        "stress",
        "supine",
        "thigh",
        "thin",
        "thorax",
        "thoracic",
        "thumb",
        "tibia",
        "toe",
        "tra",
        "transverse",
        "upper",
        "upright",
        "us",
        "venous",
        "vessel",
        "view",
        "volume",
        "water",
        "white",
        "window",
        "with",
        "without",
        "wrist",
        "young",
        "plaque",
        "protocol",
        "sclerosis",
    ]
)

_NAME_TITLES = frozenset(
    [
        "dr",
        "md",
        "phd",
        "mr",
        "mrs",
        "ms",
        "prof",
        "jr",
        "sr",
        "ii",
        "iii",
        "iv",
        "rt",
        "van",
        "von",
        "der",
        "den",
        "del",
    ]
)
_WORDS = re.compile(r"[^\W\d_]+|\d+")


@dataclass(frozen=True)
class Hit:
    severity: str
    rule: str
    message: str
    start: int
    end: int


def tokens(text: str) -> list[tuple[str, int, int]]:
    """Case- and accent-insensitive runs of letters and runs of digits, with their positions."""
    return [(_fold(m[0]), m.start(), m.end()) for m in _WORDS.finditer(text)]


def _fold(word: str) -> str:
    if word.isdecimal():
        return word.lstrip("0") or "0"
    decomposed = unicodedata.normalize("NFKD", word.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# ------------------------------------------------------------------ dummies and pseudonyms


def is_placeholder(value: str) -> bool:
    """True for values that announce themselves as stand-ins: SUBJ-001, ANON^PATIENT, 0000."""
    letters = [w for w, _, _ in tokens(value) if not w.isdecimal()]
    if not letters:
        return not re.search(r"[1-9]", value)
    return all(w in PLACEHOLDER_WORDS for w in letters)


def is_dummy_date(value: str) -> bool:
    """Dates no imaging study can have. X-rays were discovered in 1895."""
    parsed = parse_da(value)
    return parsed is not None and (parsed.year <= 1900 or parsed.year >= 2100)


def is_dummy_time(value: str) -> bool:
    return not re.search(r"[1-9]", value)


def parse_da(value: str) -> date | None:
    match = re.match(r"(\d{4})\.?(\d{2})\.?(\d{2})", value.strip())
    return _date(match[1], match[2], match[3]) if match else None


def _date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def person_shape(value: str) -> int:
    """How many parts of a PN value look like parts of a human name (0 = pseudonym)."""
    if is_placeholder(value):
        return 0
    return sum(bool(_name_part(part)) for part in re.split(r"[\s^=,]+", value))


def _name_part(part: str) -> str:
    bare = part.strip(".'-")
    letters = re.sub(r"[.'\u2019-]", "", bare)
    if not letters.isalpha() or _fold(letters) in PLACEHOLDER_WORDS | _NAME_TITLES:
        return ""
    # One Latin letter is an initial; one Chinese, Japanese or Korean character is a name.
    return bare if len(letters) > 1 or ord(letters) > 0x2E7F else ""


# ------------------------------------------------------------------ known identifiers


@dataclass
class Terms:
    """Identifiers to look for, indexed by their first token."""

    index: dict[str, list[tuple[tuple[str, ...], str, str, str]]] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)
    uids: set[str] = field(default_factory=set)

    def _add(self, words: Iterable[str], severity: str, rule: str, message: str) -> None:
        key = tuple(words)
        entries = self.index.setdefault(key[0], [])
        if all(existing[0] != key or existing[1] != severity for existing in entries):
            entries.append((key, severity, rule, message))
            entries.sort(key=lambda e: (-len(e[0]), e[1]))  # longest first, FAIL before REVIEW

    def add_name(self, value: str, rule: str, origin: str) -> None:
        """Index a person name written as Family^Given, "Family, Given" or "Given Family"."""
        for group in value.split("="):
            parts = [p for p in re.split(r"[\s^,]+", group) if _name_part(p)]
            if not parts:
                continue
            if not re.search(r"[\^,]", group):
                parts = parts[-1:] + parts[:-1]
            words = [[w for w, _, _ in tokens(p)] for p in parts]
            family, given = words[0], [w for p in words[1:] for w in p]
            if given:
                full = f"contains a full name {origin}"
                self._add([*family, *given], FAIL, rule, full)
                self._add([*given, *family], FAIL, rule, full)
                first = words[1]
                self._add([*family, *first], FAIL, rule, full)
                self._add([*first, *family], FAIL, rule, full)
                self._add(["".join(family + first)], FAIL, rule, full)
                self._add(["".join(first + family)], FAIL, rule, full)
            for position, part in enumerate(words):
                joined = "".join(part)
                if len(joined) < 3 and joined.isascii():
                    continue
                ambiguous = position > 0 or joined in VOCABULARY
                self._add(
                    part,
                    REVIEW if ambiguous else FAIL,
                    rule,
                    f"contains {'one word of a name' if ambiguous else 'a family name'} {origin}",
                )

    def add_id(self, value: str, rule: str, origin: str) -> None:
        words = [w for w, _, _ in tokens(value)]
        if words:
            self._add(words, FAIL, rule, f"contains an identifier {origin}")

    def find(self, text: str) -> Iterator[Hit]:
        if not self.index:
            return
        words = tokens(text)
        folded = [w for w, _, _ in words]
        i = 0
        while i < len(words):
            for key, severity, rule, message in self.index.get(folded[i], ()):
                if tuple(folded[i : i + len(key)]) == key:
                    end = i + len(key) - 1
                    yield Hit(severity, rule, message, words[i][1], words[end][2])
                    i = end
                    break
            i += 1


class KnownFileError(ValueError):
    pass


def load_known(path: Path) -> Terms:
    """Read a CSV with the columns kind,value. Errors name the line, never the value."""
    terms = Terms()
    if path.stat().st_size > MAX_KNOWN_BYTES:
        raise KnownFileError(f"larger than {MAX_KNOWN_BYTES // 2**20} MB; split it")
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not {"kind", "value"} <= set(reader.fieldnames or ()):
                raise KnownFileError("the first line must name the columns kind,value")
            for row in reader:
                kind = (row["kind"] or "").strip().lower()
                value = (row["value"] or "").strip()
                if not value:
                    raise KnownFileError(f"line {reader.line_num}: empty value")
                _add_known(terms, kind, value, reader.line_num)
    except UnicodeDecodeError:
        raise KnownFileError("not UTF-8; save it as CSV UTF-8") from None
    except csv.Error:
        raise KnownFileError("not readable as CSV") from None
    if not (terms.index or terms.dates or terms.uids):
        raise KnownFileError("no rows below the header")
    return terms


def _add_known(terms: Terms, kind: str, value: str, line: int) -> None:
    origin = "from the --known list"
    if kind == "uid":
        if not re.fullmatch(r"\d+(\.\d+)+", value):
            raise KnownFileError(f"line {line}: not a UID (digits and dots)")
        terms.uids.add(value)
    elif kind == "date":
        parsed = parse_da(value.replace("-", ""))
        if parsed is None:
            raise KnownFileError(f"line {line}: write dates as YYYYMMDD or YYYY-MM-DD")
        terms.dates.add(parsed)
    elif kind == "name":
        before = len(terms.index)
        terms.add_name(value, "known-identifier", origin)
        if len(terms.index) == before and not any(w in terms.index for w, _, _ in tokens(value)):
            raise KnownFileError(f"line {line}: no usable name (3 or more letters)")
    elif kind == "id":
        if len(re.sub(r"[\W_]", "", value)) < 4:
            raise KnownFileError(f"line {line}: ids need 4 or more letters or digits")
        terms.add_id(value, "known-identifier", origin)
    else:
        raise KnownFileError(f"line {line}: kind must be uid, id, name or date")


# ------------------------------------------------------------------ patterns

_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_L = r"(?<![\w.])"  # not inside a word, a number or a UID
_R = r"(?![\w]|\.\d)"

UID_TEXT = re.compile(r"(?<![\w.])[0-2](?:\.\d+){4,}(?!\w|\.\d)")

_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
_DATES = [
    # pattern, group order, severity
    (re.compile(_L + r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?=T\d|" + _R + ")"), "y-md", FAIL),
    (re.compile(_L + r"(\d{1,2})([-/])(\d{1,2})\2(\d{4})" + _R), "a-by", FAIL),
    (re.compile(_L + r"(\d{1,2})(\.)(\d{1,2})\.(\d{4})" + _R), "a-by", REVIEW),
    (re.compile(_L + r"(\d{1,2})(/)(\d{1,2})/(\d{2})" + _R), "a-by", REVIEW),
    (
        re.compile(_L + rf"(\d{{1,2}})([-. ]{{0,2}})({_MONTH})[-., ]{{0,2}}(\d{{4}})" + _R, re.I),
        "dmy",
        FAIL,
    ),
    (
        re.compile(
            _L + rf"({_MONTH})([-. ]{{1,2}})(\d{{1,2}})(?:st|nd|rd|th)?[-., ]{{1,2}}(\d{{4}})" + _R,
            re.I,
        ),
        "mdy",
        FAIL,
    ),
    (re.compile(r"(?<![\d.])()(\d{4})(\d{2})(\d{2})(?!\d|\.\d)"), "compact", REVIEW),
]
_ID_LABEL = (
    r"(?:MRN|MR\s?#|SSN|PID|NHS(?:\s?(?:no|number))?|accession(?:\s?(?:no|number))?|acc\s?(?:no|#)"
    r"|(?:patient|pat|hospital|hosp|chart|record)[\s._]?(?:id|no|number|num))"
)
_LABELLED_ID = re.compile(
    rf"(?<![A-Za-z]){_ID_LABEL}[\s:#=._-]{{0,4}}([A-Za-z]{{0,8}}[- ]?\d[\d-]{{3,}})", re.I
)
_SSN = re.compile(_L + r"\d{3}-\d{2}-\d{4}(?![\w-])")
_PHONES = [
    re.compile(r"(?<![\w.+])\+\d{1,3}(?:[ .()-]{0,2}\d){7,12}(?!\w|\.\d)"),
    re.compile(
        r"(?<![\w.-])(?:1[ .-])?(?:\([2-9]\d\d\) ?|[2-9]\d\d[ .-])[2-9]\d\d[ .-]\d{4}(?![\w-]|\.\d)"
    ),
    re.compile(
        r"(?<![A-Za-z])(?:tel|phone|telephone|mobile|cell)[\s.:#]{1,3}\(?\d[\d ()-]{5,}\d", re.I
    ),
]
_BARE_ID = re.compile(r"(?<![\w.])[A-Za-z]{0,3}\d{7,12}(?!\w|\.\d)")
_TITLED = re.compile(
    r"(?<![\w])(Dr|DR|Mr|MR|Mrs|MRS|Ms|MS|Miss|Prof|PROF|Doctor)(\.?)[ _^]\s?"
    r"([^\W\d_](?:[^\W\d_]|['\u2019-])+)"
)
_LABELLED_NAME = re.compile(
    r"(?<![A-Za-z])(?:patient(?: name)?|pt|name|referred by|referrer|operator|technologist|"
    r"radiologist|physician|surgeon|seen by|reported by)\s?[:=]\s?([^\W\d_]{2,})",
    re.I,
)


def find_dates(text: str) -> Iterator[tuple[Hit, set[date]]]:
    """Dates written in free text, with every calendar date each could mean."""
    for pattern, order, severity in _DATES:
        for m in pattern.finditer(text):
            if order == "y-md":
                options = [(m[1], m[3], m[4])]
            elif order == "compact":
                options = [(m[2], m[3], m[4])]
            elif order == "a-by":
                year = m[4] if len(m[4]) == 4 else ("20" if int(m[4]) < 50 else "19") + m[4]
                options = [(year, m[1], m[3]), (year, m[3], m[1])]
            else:
                month, day = (m[3], m[1]) if order == "dmy" else (m[1], m[3])
                options = [(m[4], str(_MONTHS.index(month[:3].lower()) + 1), day)]
            found = {d for o in options if (d := _date(*o)) and 1900 < d.year < 2100}
            if found:
                note = "" if severity == FAIL else " (ambiguous form)"
                message = f"contains text that reads as a calendar date{note}"
                yield Hit(severity, "text-date", message, m.start(), m.end()), found


def find_patterns(text: str) -> Iterator[Hit]:
    """Contact details, labelled ids and titled names, strongest evidence first."""
    for m in _EMAIL.finditer(text):
        yield Hit(FAIL, "text-email", "contains an e-mail address", *m.span())
    for m in _LABELLED_ID.finditer(text):
        if not is_placeholder(m[1]):
            yield Hit(FAIL, "text-id", "contains a labelled record number", *m.span())
    for m in _SSN.finditer(text):
        yield Hit(FAIL, "text-id", "contains a number written as ddd-dd-dddd", *m.span())
    for pattern in _PHONES:
        for m in pattern.finditer(text):
            yield Hit(FAIL, "text-phone", "contains a telephone number", *m.span())
    for m in _TITLED.finditer(text):
        word = _fold(m[3])
        ambiguous = word in VOCABULARY or (m[1].isupper() and not m[2])
        if ambiguous and word in VOCABULARY and not m[2]:
            continue  # "DR CHEST" is a radiograph and "MS LESION" a finding, not people
        severity = REVIEW if ambiguous else FAIL
        yield Hit(severity, "text-name", "contains a title followed by a name", *m.span())
    for m in _LABELLED_NAME.finditer(text):
        word = _fold(m[1])
        if m[1][0].isupper() and word not in VOCABULARY | PLACEHOLDER_WORDS:
            yield Hit(REVIEW, "text-name", "contains a label followed by a word", *m.span())
    for m in _BARE_ID.finditer(text):
        yield Hit(REVIEW, "text-id", "contains a long number like a record number", *m.span())


# ------------------------------------------------------------------ masking


def mask(value: str) -> str:
    """Enough to recognise a value you already know, not enough to learn it."""
    size = f"({len(value)} character{'s' if len(value) != 1 else ''})"
    return (
        f"{value[0]}\u2022\u2022\u2022 {size}" if len(value) > 3 else f"\u2022\u2022\u2022 {size}"
    )


def mask_path(path: str) -> tuple[str, bool]:
    """Hide every word that is not imaging vocabulary and every number of 5 or more digits.

    Detectors cannot recognise an arbitrary surname in a folder name, so paths are masked by
    allow-list. The second value says whether an unrecognised word was hidden.
    """
    unknown = False

    def hide(m: re.Match[str]) -> str:
        nonlocal unknown
        word = m[0]
        if word.isdecimal():
            return word if len(word) < 5 else "#" * len(word)
        if len(word) < 3 or _fold(word) in _PATH_WORDS:
            return word
        unknown = True
        return "\u2022" * len(word)

    # A UID can be an original identifier even when each of its parts is short.
    path = UID_TEXT.sub(lambda m: "#" * len(m[0]), path)
    return _WORDS.sub(hide, path), unknown


_PATH_WORDS = (
    VOCABULARY
    | PLACEHOLDER_WORDS
    | frozenset(
        [
            "dcm",
            "dicom",
            "dicomdir",
            "img",
            "ima",
            "instance",
            "export",
            "output",
            "data",
            "txt",
            "csv",
            "json",
            "pdf",
            "zip",
            "html",
            "xml",
            "nii",
            "readme",
            "visit",
            "session",
            "baseline",
            "scans",
            "slices",
            "files",
        ]
    )
)
