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
from itertools import pairwise
from pathlib import Path

FAIL = "fail"
REVIEW = "review"

MAX_PSEUDONYM_DIGITS = 5
MAX_KNOWN_BYTES = 50 * 1024 * 1024

# .invalid is the host name reserved for this by RFC 2606.
# Words that say "this is a stand-in, not a person".
PLACEHOLDER_WORDS = frozenset(
    """
    anon anonym anonymous anonymized anonymised deidentified deid de identified id removed
    redacted unknown none dummy subject subj sub patient pat pseudo pseudonym study site
    case participant trial phantom test null na not available applicable x xx xxx xxxx http
    https invalid auto default unspecified deident deidentifier anonymizer anonymiser
    """.split()
)

# The words that make a person name a stand-in. Shorter than the list above on purpose: Case, Pat,
# Na and De are also real names, so in a name they are left for a person to decide.
NAME_STAND_INS = frozenset(
    """
    anon anonym anonymous anonymized anonymised deidentified deid removed redacted unknown none
    dummy subject subj sub patient participant volunteer pseudo pseudonym study site trial phantom
    test null xxx xxxx
    """.split()
)

# Imaging and anatomy words that are also surnames, or that follow "DR" and "MS" in protocol
# names. A match on one of these alone is ambiguous, so it is never a FAIL.
VOCABULARY = frozenset(
    """
    abdomen abdominal acquisition acute adult angio ankle anterior aorta arm arterial axial
    back barium best biopsy black blade body bone bowel brain breast cardiac carotid
    cervical chest clavicle colon contrast coronal cor cranial ct day delayed diffusion
    digital dual dose dynamic elbow eye face fast fat femur field fine finger follow foot
    forearm frontal gated gray grey hand head heart heel hip image images kidney knee
    lateral left leg lesion lesions liver localizer long low lumbar lung may medium mark mr
    mri neck oblique orbit pancreas pelvis pet phase portable posterior post pre prone
    prostate protocol pulmonary ray renal rest rib ribs right routine sagittal sag scan
    scout screening series short shoulder sinus skull slice small soft spin spine spleen
    standard sternum stone stress supine thigh thin thorax thoracic thumb tibia toe tra
    transverse upper upright us venous vessel view volume water white window with without
    wrist young plaque protocol sclerosis feet first decubitus
    """.split()
)

_TITLES = frozenset("dr md phd mr mrs ms prof jr sr ii iii iv rt".split())
_PARTICLES = frozenset("van von der den del de di da la le el al bin ibn ter ten dos".split())


def _marks() -> str:
    """Combining marks as a character class: \\w leaves them out, which cuts Hindi names apart."""
    ranges: list[list[int]] = []
    for code in range(0x300, 0x11000):
        if unicodedata.category(chr(code))[0] == "M":
            if ranges and ranges[-1][1] == code - 1:
                ranges[-1][1] = code
            else:
                ranges.append([code, code])
    return "".join(f"{chr(a)}-{chr(b)}" for a, b in ranges) + "\u200c\u200d"


_LETTER = rf"(?:[^\W\d_]|[{_marks()}])"
_WORDS = re.compile(rf"{_LETTER}+|\d+")
# Scripts written without spaces, or with endings attached to a name.
_UNSPACED = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u2e80-\ud7ff\uf900-\ufaff]")


@dataclass(frozen=True)
class Hit:
    severity: str
    rule: str
    message: str
    start: int
    end: int


def tokens(text: str, expand: bool = False) -> list[tuple[str, int, int]]:
    """Folded runs of letters and runs of digits, with their positions."""
    return [(fold(m[0], expand), m.start(), m.end()) for m in _WORDS.finditer(text)]


_SPELLED_OUT = str.maketrans(
    {"\u00e4": "ae", "\u00f6": "oe", "\u00fc": "ue", "\u00f8": "oe", "\u00e5": "aa"}
)
_NOT_DECOMPOSED = str.maketrans(
    {"\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u00f0": "d", "\u00e6": "ae", "\u0153": "oe",
     "\u00fe": "th", "\u0131": "i"}
)  # fmt: skip


def fold(word: str, expand: bool = False) -> str:
    """Ignore case, accents and digit style. With expand, u-umlaut becomes ue instead of u."""
    if word.isascii():
        return word.lower()
    if word.isdecimal():
        return "".join(str(unicodedata.decimal(c)) for c in word)
    word = unicodedata.normalize("NFC", word).casefold()
    if expand:
        word = word.translate(_SPELLED_OUT)
    word = unicodedata.normalize("NFKD", word.translate(_NOT_DECOMPOSED))
    # Only the marks of Latin, Greek and Cyrillic are optional; elsewhere they are vowels.
    return unicodedata.normalize("NFC", re.sub("[\u0300-\u036f]", "", word))


def _canonical(key: str) -> str:
    """Leading zeros do not distinguish record numbers."""
    return re.sub(r"(?<!\d)0+(?=\d)", "", key) if "0" in key else key


# ------------------------------------------------------------------ dummies and pseudonyms


def is_placeholder(value: str) -> bool:
    """True for values that announce themselves as stand-ins: SUBJ-001, ANON^PATIENT, 0000.

    More than MAX_PSEUDONYM_DIGITS digits could be a record number behind a harmless word.
    """
    return _only_words(value, PLACEHOLDER_WORDS)


def _only_words(value: str, accepted: frozenset[str]) -> bool:
    words = [w for w, _, _ in tokens(value)]
    letters = [w for w in words if not w.isdecimal()]
    digits = "".join(w for w in words if w.isdecimal())
    if not letters:
        return not digits.strip("0")
    return len(digits) <= MAX_PSEUDONYM_DIGITS and all(w in accepted for w in letters)


def is_stand_in_name(value: str) -> bool:
    """True only for person names made of NAME_STAND_INS words and at most a short number."""
    value = re.sub(r"(?i)\bde[- ]identified\b", "deidentified", value)
    return bool(tokens(value)) and _only_words(value, NAME_STAND_INS)


def is_dummy_date(value: str) -> bool:
    """Dates no imaging study can have. X-rays were discovered in 1895."""
    if not re.fullmatch(r"\d{4}\.?\d{2}\.?\d{2}(\d{0,6}(\.\d{1,6})?([+-]\d{4})?)?", value.strip()):
        return False
    parsed = parse_da(value)
    return parsed is not None and (parsed.year <= 1900 or parsed.year >= 2100)


def is_dummy_time(value: str) -> bool:
    return bool(re.fullmatch(r"[0:.]+|0+[DWMY]", value))


def parse_da(value: str) -> date | None:
    match = re.match(r"(\d{4})\.?(\d{2})\.?(\d{2})", value.strip())
    return _date(match[1], match[2], match[3]) if match else None


def _date(year: str, month: str, day: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def person_shape(value: str) -> int:
    """How many parts of a PN value look like parts of a human name."""
    return 0 if is_placeholder(value) else sum(_is_name_part(p) for p in _NAME_BREAK.split(value))


_NAME_BREAK = re.compile(r"[\s^=,;/_()\u30fb\uff65]+")


def _is_name_part(part: str) -> bool:
    letters = "".join(c for c in part if c not in ".'-\u2019" and unicodedata.category(c)[0] != "M")
    if not letters.isalpha() or fold(letters) in PLACEHOLDER_WORDS | _TITLES | _PARTICLES:
        return False
    # One Latin letter is an initial; one Chinese, Japanese or Korean character is a name.
    return len(letters) > 1 or ord(letters) > 0x2E7F


# ------------------------------------------------------------------ known identifiers

# Encodings of DICOM character sets and of common exports, for names inside binary values.
_ENCODINGS = (
    "utf-8 utf-16-le utf-16-be gb18030 big5 shift_jis euc_jp euc_kr cp1251 iso8859-5 koi8-r "
    "iso8859-2 cp1250 iso8859-7 iso8859-6 cp1256 iso8859-8 iso8859-9 tis-620"
).split()
_NEEDLE = 5  # bytes; shorter sequences turn up in images by chance
_JOIN = 6  # characters; shorter terms must be written with the same word breaks


@dataclass
class _Entry:
    severity: str
    rule: str
    message: str
    is_id: bool
    shapes: set[tuple[str, ...]]


@dataclass
class Terms:
    """Identifiers to look for, indexed without case, accents, separators and leading zeros."""

    index: dict[str, _Entry] = field(default_factory=dict)
    dates: set[date] = field(default_factory=set)
    uids: set[str] = field(default_factory=set)
    longest: int = 0
    starts: set[str] = field(default_factory=set)
    inside: dict[str, _Entry] = field(default_factory=dict)
    needles: dict[bytes, dict[bytes, str]] = field(default_factory=dict)

    def _add(
        self, words: Iterable[str], severity: str, rule: str, message: str, is_id: bool = False
    ) -> None:
        shape = tuple(map(_canonical, words))
        key = _canonical("".join(shape))
        entry = self.index.get(key)
        if entry is None or (entry.severity == REVIEW and severity == FAIL):
            shapes = entry.shapes if entry else set()
            entry = self.index[key] = _Entry(severity, rule, message, is_id, shapes)
        entry.shapes |= {shape, ("".join(shape),)}
        self.longest = max(self.longest, len(key))
        self.starts.add(key[:3])

    def add_name(self, value: str, rule: str, origin: str) -> None:
        """Index a person name written as Family^Given, "Family, Given" or "Given Family"."""
        for group in value.split("="):
            parts = [p for p in re.split(r"[\^,;/_()\u30fb\uff65]+", group) if tokens(p)]
            if len(parts) == 1:
                words = parts[0].split()
                split = max(len(words) - 1, 0)
                while split > 1 and fold(words[split - 1]) in _PARTICLES:
                    split -= 1
                parts = [" ".join(words[split:]), *words[:split]]
            if not parts:
                continue
            for expand in (False, True):
                folded = [[w for w, _, _ in tokens(p, expand)] for p in parts]
                self._add_folded_name(folded, rule, origin)
            if not group.isascii():
                self._add_needles(parts[0].strip(), parts[1].strip() if len(parts) > 1 else "")

    def _add_folded_name(self, parts: list[list[str]], rule: str, origin: str) -> None:
        family = parts[0]
        core = [w for w in family if w not in _PARTICLES] or family
        given = [w for p in parts[1:] for w in p if w not in _TITLES and not w.isdecimal()]
        common = VOCABULARY | PLACEHOLDER_WORDS

        def add(words: list[str], ambiguous: bool, what: str) -> None:
            joined = "".join(words)
            if len(joined) >= 3 or (joined and not joined.isascii()):
                severity = REVIEW if ambiguous else FAIL
                self._add(words, severity, rule, f"contains {what} {origin}")

        for last in (family, core):
            surname = "".join(last)
            for first in (given, given[:1]):
                if first:
                    vague = all(w in common for w in last + first)
                    add(last + first, vague, "a full name")
                    add(first + last, vague, "a full name")
                    if _UNSPACED.search(surname):
                        self._add_inside(last + first, FAIL, rule, f"contains a full name {origin}")
            if given and surname.isalpha() and given[0].isalpha():
                vague = len(surname) < 4 or surname in common
                add([given[0][0], *last], vague, "a name with an initial")
                add([*last, given[0][0]], vague, "a name with an initial")
            add(last, surname in common, "a family name")
        for word in (w for w in core if not w.isdecimal()):
            add([word], word in common, "a family name")
        for part in parts[1:]:
            add([w for w in part if w not in _TITLES], True, "one word of a name")
        for words in (core, given):
            if len("".join(words)) > 1 and _UNSPACED.search("".join(words)):
                self._add_inside(words, REVIEW, rule, f"contains part of a name {origin}")

    def _add_inside(self, words: list[str], severity: str, rule: str, message: str) -> None:
        key = "".join(words)
        if key not in self.inside or severity == FAIL:
            self.inside[key] = _Entry(severity, rule, message, False, set())

    def _add_needles(self, family: str, given: str) -> None:
        """A name outside ASCII, in the bytes that older systems would have written."""
        forms = {family}
        if given:
            forms |= {f"{a}{gap}{b}" for a, b in ((family, given), (given, family))
                      for gap in ("", " ", "^")}  # fmt: skip
        for form in {v for f in forms for v in (f, f.upper(), f.lower(), f.title())}:
            for encoding in _ENCODINGS:
                try:
                    needle = form.encode(encoding)
                except UnicodeEncodeError:
                    continue
                if len(needle) >= _NEEDLE and not form.isascii():
                    self.needles.setdefault(needle[:_NEEDLE], {}).setdefault(needle, form)

    def add_id(self, value: str, rule: str, origin: str) -> None:
        words = [w for w, _, _ in tokens(value)]
        if words:
            self._add(words, FAIL, rule, f"contains an identifier {origin}", is_id=True)

    def find(self, text: str) -> Iterator[Hit]:
        """Terms in text, with any separators inside them. UIDs are left to find_in_uid."""
        if not self.index:
            return
        text = UID_TEXT.sub(lambda m: "|" * len(m[0]), text)
        words = tokens(text)
        yield from self._find(text, words)
        if not text.isascii():
            expanded = tokens(text, expand=True)
            if expanded != words:
                yield from self._find(text, expanded)

    def _find(self, text: str, words: list[tuple[str, int, int]]) -> Iterator[Hit]:
        i = 0
        while i < len(words):
            best: tuple[int, str, _Entry] | None = None
            joined, shape = "", ()  # type: tuple[str, tuple[str, ...]]
            for j in range(i, len(words)):
                if j > i and len(text[words[j - 1][2] : words[j][1]].strip()) > 3:
                    break
                joined += words[j][0]
                shape += (_canonical(words[j][0]),)
                if len(joined) > self.longest + 20:  # only zeros can make it this long
                    break
                key = _canonical(joined)
                if len(key) > self.longest or (len(key) >= 3 and key[:3] not in self.starts):
                    break
                entry = self.index.get(key)
                if entry and (shape in entry.shapes or len(key) >= _JOIN):
                    exact = shape in entry.shapes or len(shape) == 1 or len(key) >= 8
                    best = (j, REVIEW if entry.is_id and not exact else entry.severity, entry)
            if best:
                end, severity, entry = best
                yield Hit(severity, entry.rule, entry.message, words[i][1], words[end][2])
                i = end + 1
                continue
            if self.inside and _UNSPACED.search(words[i][0]) and (hit := self._inside(words[i])):
                yield hit
            i += 1

    def _inside(self, word: tuple[str, int, int]) -> Hit | None:
        text, start, end = word
        found = None
        for size in sorted({len(key) for key in self.inside}, reverse=True):
            for position in range(len(text) - size + 1):
                entry = self.inside.get(text[position : position + size])
                if entry and (found is None or entry.severity == FAIL):
                    found = Hit(entry.severity, entry.rule, entry.message, start, end)
                    if entry.severity == FAIL:
                        return found
        return found

    def find_bytes(self, data: bytes) -> Iterator[str]:
        """Known names outside ASCII, in any of _ENCODINGS."""
        position = 0
        while self.needles and position <= len(data) - _NEEDLE:
            if found := self.needles.get(data[position : position + _NEEDLE]):
                for size in sorted(set(map(len, found)), reverse=True):
                    if form := found.get(data[position : position + size]):
                        yield form
                        position += size - 1
                        break
            position += 1

    def find_in_uid(self, uid: str) -> Iterator[tuple[str, str]]:
        """Severity and message for known numbers and dates used as a component of a UID."""
        for component in uid.split("."):
            digits = component.lstrip("0")
            entry = self.index.get(digits)
            if entry and entry.is_id:
                yield FAIL if len(digits) >= _JOIN else REVIEW, "contains a known identifier"
            elif any(
                (e := self.index.get(digits[:size])) and e.is_id
                for size in range(_JOIN, min(len(digits), self.longest + 1))
            ):
                yield REVIEW, "has a part that begins with a known identifier"
            if len(digits) >= 8 and parse_da(digits) in self.dates:
                whole = len(digits) in (8, 12, 14)
                yield FAIL if whole else REVIEW, "contains a date from the --known list"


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
        usable = [w for w, _, _ in tokens(value) if not w.isdecimal()]
        if len("".join(usable)) < (3 if value.isascii() else 1):
            raise KnownFileError(f"line {line}: no usable name (3 or more letters)")
        terms.add_name(value, "known-identifier", origin)
    elif kind == "id":
        if len(re.sub(r"[\W_]", "", value)) < 4:
            raise KnownFileError(f"line {line}: ids need 4 or more letters or digits")
        terms.add_id(value, "known-identifier", origin)
    else:
        raise KnownFileError(f"line {line}: kind must be uid, id, name or date")


# ------------------------------------------------------------------ patterns

_MONTHS = {
    name: number
    for number, names in enumerate(
        """
        jan january janvier januar enero ene gennaio gen janeiro januari
        feb february fevrier fevr fev februar febrero febbraio fevereiro februari
        mar march mars marz marzo marco maart mrz mrt
        apr april avril avr abril abr aprile
        may mai mayo maggio mag maio mei
        jun june juin juni junio giugno giu junho
        jul july juillet juil juli julio luglio lug julho
        aug august aout agosto ago augustus
        sep sept september septembre septiembre settembre set setembro
        oct october octobre oktober okt octubre ottobre ott outubro out
        nov november novembre noviembre novembro
        dec december decembre dezember dez diciembre dic dicembre dezembro
        """.strip().splitlines(),
        1,
    )
    for name in names.split()
}
_WORD = rf"({_LETTER}{{3,14}})"
_L = r"(?<![\w.])"  # not inside a word, a number or a UID
_R = r"(?![\w]|\.\d)"

UID_TEXT = re.compile(r"(?<![A-Za-z\d.])[0-2](?:\.\d+){4,}(?![A-Za-z\d]|\.\d)")

_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
# How sure a form is: TEXT is reported anywhere; PATH only in file names, because "4.7.12" in text
# is a version; KNOWN only if it is a date from the --known list.
TEXT, PATH, KNOWN = 0, 1, 2
_TIME = r"(?:(?:[01]\d|2[0-3])[0-5]\d(?:[0-5]\d(?:\.\d{1,6}(?!\.))?)?)?"
_DATES = [
    # pattern, order of the three groups (y, m, d, or a and b for day and month), severity, level
    (re.compile(_L + r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})(?=T\d|" + _R + ")"), "y-md", FAIL, TEXT),
    (re.compile(_L + r"(\d{1,2})([-/])(\d{1,2})\2(\d{4})" + _R), "a-by", FAIL, TEXT),
    (re.compile(_L + r"(\d{1,2})([. ])(\d{1,2})\2(\d{4})" + _R), "a-by", REVIEW, TEXT),
    (re.compile(_L + r"(?<!/)(\d{1,2})(/)(\d{1,2})/(\d{2})(?!/)" + _R), "a-b2", REVIEW, TEXT),
    (re.compile(_L + r"(?<!-)(\d{2})([-.])(\d{2})\2(\d{2})(?!-)" + _R), "a-b2", REVIEW, TEXT),
    (re.compile(_L + r"(?<!-)(\d{1,2})([-. ])(\d{1,2})\2(\d{2})(?!-)" + _R), "a-b2", REVIEW, PATH),
    (
        re.compile(
            _L + r"(\d{1,2})(?:st|nd|rd|th|er|\.)?[-. ]{0,2}(?:de )?"
            rf"{_WORD}\.?(?: de)?[-., ]{{0,2}}(\d{{4}}|\d{{2}})" + _R, re.I
        ),
        "dmy", FAIL, TEXT,
    ),
    (
        re.compile(
            _L + rf"{_WORD}\.?[-. ]{{1,2}}(\d{{1,2}})(?:st|nd|rd|th)?[-., ]{{1,2}}(\d{{4}})" + _R, re.I
        ),
        "mdy", FAIL, TEXT,
    ),
    (re.compile(_L + rf"(\d{{4}})[-. ]?{_WORD}\.?[-. ]?(\d{{1,2}})" + _R), "ymd", FAIL, TEXT),
    (
        re.compile(r"(?<!\d)(\d{4})\s?[\u5e74\ub144]\s?(\d{1,2})\s?[\u6708\uc6d4]\s?(\d{1,2})(?!\d)"),
        "ymd", FAIL, TEXT,
    ),
    (re.compile(rf"(?<![\d.])(\d{{4}})(\d{{2}})(\d{{2}}){_TIME}(?!\d|\.\d)"), "ymd", REVIEW, TEXT),
    (re.compile(r"(?<![\d.])(\d{2})()(\d{2})(\d{4})(?!\d|\.\d)"), "a-by", REVIEW, KNOWN),
    (re.compile(r"(?<![\d.])(\d{2})()(\d{2})(\d{2})(?!\d|\.\d)"), "a-b2", REVIEW, KNOWN),
]  # fmt: skip
_BIRTH = re.compile(
    r"(?<![^\W\d_])(?:DOB|D\.O\.B\.?|date of birth|birth ?date|born(?: on)?|geb\.?|geboren(?: am)?"
    r"|n[e\u00e9]e? le)\s?[:=]?\s?\d[\d ./-]{3,20}\d(?!\w)",
    re.I,
)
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
        r"(?<![A-Za-z])(?:tel|t\u00e9l|phone|telephone|telefon|fon|fax|mobile|cell)[\s.:#]{1,3}"
        r"\(?\d[\d ()/.-]{5,}\d",
        re.I,
    ),
]
_BARE_ID = re.compile(r"(?<![\w.])[A-Za-z]{0,3}\d{7,20}(?!\w|\.\d)")
# A record number in groups: 48-21-09-37, 943 476 5919. Round values are b-values and the like.
_GROUPED_ID = re.compile(r"(?<![\w.-])\d{2,4}([- ])\d{2,4}(?:\1\d{2,4}){1,4}(?![\w-]|\.\d)")
_TITLED = re.compile(
    r"(?<!\w)(Dr|DR|dr|Mr|MR|Mrs|MRS|mrs|Ms|MS|Miss|Prof|PROF|prof|Doctor|doctor)"
    rf"(\.?)(?:[ ^]\s?|(?<=\.))({_LETTER}(?:{_LETTER}|['\u2019-])+)"
)
_LABELLED_NAME = re.compile(
    r"(?<![A-Za-z])(?:patient(?: name)?|pt|name|referred by|referrer|operator|technologist|"
    r"radiologist|physician|surgeon|seen by|reported by)\s?[:=]\s?"
    rf"({_LETTER}{{2,}})",
    re.I,
)


def _is_imaging_word(text: str) -> bool:
    words = [w for w, _, _ in tokens(text)]
    return any(w in VOCABULARY or w.endswith(("graphy", "scopy", "gram")) for w in words)


def find_dates(text: str) -> Iterator[tuple[Hit, set[date], int]]:
    """Dates written in text, with every calendar date each could mean and its level."""
    text = text.replace("_", " ")  # separates words in file names; same length
    for m in _BIRTH.finditer(text):
        yield Hit(FAIL, "text-date", "contains a labelled date of birth", *m.span()), set(), TEXT
    for pattern, order, severity, level in _DATES:
        for m in pattern.finditer(text):
            short = False
            if order == "y-md":
                options = [(m[1], m[3], m[4])]
            elif order == "a-by":
                options = [(m[4], m[1], m[3]), (m[4], m[3], m[1])]
            elif order == "a-b2":
                short = True
                options = [(m[4], m[1], m[3]), (m[4], m[3], m[1]), (m[1], m[3], m[4])]
            else:
                year, month, day = (m[order.index(part) + 1] for part in "ymd")
                if not month.isdecimal():
                    month = str(_MONTHS.get(fold(month), 0))
                short = len(year) == 2
                options = [(year, month, day)]
            if short:
                options = [(c + y, mo, d) for y, mo, d in options for c in ("19", "20")]
            found = {d for o in options if (d := _date(*o)) and 1900 < d.year < 2100}
            if found:
                sure = FAIL if severity == FAIL and not short else REVIEW
                note = "" if sure == FAIL else " (ambiguous form)"
                message = f"contains text that reads as a calendar date{note}"
                yield Hit(sure, "text-date", message, m.start(), m.end()), found, level


def known_date_severity(hit: Hit, text: str) -> str:
    """Two-digit years match by chance more easily than a date with a full year."""
    return FAIL if re.search(r"\d{4}", text[hit.start : hit.end]) else REVIEW


def has_date_component(uid: str) -> bool:
    """A UID part such as 20230405 or 20230405101500."""
    return any(
        re.fullmatch(r"\d{8}|\d{12}|\d{14}", part)
        and (d := parse_da(part)) is not None
        and 1900 < d.year < 2100
        for part in uid.split(".")
    )


def find_patterns(text: str) -> Iterator[Hit]:
    """Contact details, labelled ids and titled names, strongest evidence first."""
    text = text.replace("_", " ")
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
        imaging = _is_imaging_word(m[3])
        # DR and MS are also techniques, and lower case is weaker evidence of a title.
        ambiguous = imaging or (not m[2] and (m[1].isupper() or m[1].islower()))
        if imaging and not m[2]:
            continue  # "DR CHEST" is a radiograph and "MS LESION" a finding, not people
        severity = REVIEW if ambiguous else FAIL
        yield Hit(severity, "text-name", "contains a title followed by a name", *m.span())
    for m in _LABELLED_NAME.finditer(text):
        word = fold(m[1])
        if word not in VOCABULARY | PLACEHOLDER_WORDS:
            yield Hit(REVIEW, "text-name", "contains a label followed by a word", *m.span())
    for m in _GROUPED_ID.finditer(text):
        groups = [int(g) for g in re.split("[- ]", m[0])]
        # "50 400 800" is a list of b-values and "14-28-42-56" one of echo times.
        steps = {b - a for a, b in pairwise(groups)}
        technical = len(steps) == 1 or all(g % 10 == 0 for g in groups)
        if len(re.sub("[- ]", "", m[0])) >= 8 and not technical:
            yield Hit(
                REVIEW,
                "text-id",
                "contains a number in groups, like a record or telephone number",
                *m.span(),
            )
    for m in _BARE_ID.finditer(text):
        yield Hit(REVIEW, "text-id", "contains a long number like a record number", *m.span())


# ------------------------------------------------------------------ masking


def mask(value: str) -> str:
    """The length only: a first character is a whole family name in Chinese."""
    return f"\u2022\u2022\u2022 ({len(value)} character{'s' if len(value) != 1 else ''})"


def path_labels(paths: Iterable[str]) -> list[str]:
    """Names that give nothing away: folder-2/file-7 is the seventh file of the scan.

    Counting is stable for an unchanged folder. A hash would not be safe: record numbers are few
    enough to try them all.
    """
    folders: dict[str, int] = {}
    labels = []
    for number, path in enumerate(paths, 1):
        parts = path.split("/")
        parents = ["/".join(parts[:depth]) for depth in range(1, len(parts))]
        names = [f"folder-{folders.setdefault(p, len(folders) + 1)}" for p in parents]
        labels.append("/".join([*names, f"file-{number}"]))
    return labels


def has_unknown_word(path: str) -> bool:
    """No detector can recognise an arbitrary surname, so say when a path has other words."""
    return any(not w.isdecimal() and w not in _PATH_WORDS for w, _, _ in tokens(path))


# Vocabulary that is also a surname or a given name.
_ALSO_NAMES = frozenset(
    "best black blade case day de field fine foot gray grey hand head heart long low mark may na pat "
    "ray rest short small stone white young".split()
)
_PATH_WORDS = (
    VOCABULARY
    | PLACEHOLDER_WORDS
    | frozenset(
        "dcm dicom dicomdir img im ima i instance export output data txt csv json pdf zip html xml nii "
        "readme visit session baseline scans slices files cr dx mg nm pt us sc sr se st s v".split()
    )
) - _ALSO_NAMES
