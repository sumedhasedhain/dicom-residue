"""Read a folder of DICOM files and collect findings. Files are only ever opened for reading."""

import contextlib
import logging
import os
import re
import warnings
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pydicom
from pydicom import config
from pydicom.datadict import keyword_for_tag
from pydicom.dataelem import RawDataElement
from pydicom.dataset import Dataset
from pydicom.errors import InvalidDicomError
from pydicom.filereader import _read_file_meta_info, read_preamble
from pydicom.multival import MultiValue
from pydicom.sequence import Sequence
from pydicom.uid import DeflatedExplicitVRLittleEndian

from dicom_residue import detect
from dicom_residue.detect import FAIL, REVIEW, Hit, Terms
from dicom_residue.table import RULES, SAFE_CREATORS, is_safe_private, rule_for

MAX_VALUE_BYTES = 8 * 1024 * 1024
MAX_DEPTH = 32
MAX_INFLATED_BYTES = 256 * 1024 * 1024

PIXEL_TAGS = {0x7FE00010, 0x7FE00008, 0x7FE00009, 0x54001010}
# Coded values and version strings: long numbers and dates here are vocabulary, not people.
CODE_TAGS = {0x00080100, 0x00080102, 0x00080103, 0x00080119, 0x00080120, 0x00181020, 0x00020013}
# "[...] shall be replaced with a description of the de-identifying application" (E.1.1).
META_TAGS = {
    0x00020016,
    0x00020017,
    0x00020018,
    0x00020026,
    0x00020027,
    0x00020028,
    0x00020100,
    0x00020102,
}
TEXT_VRS = {"LO", "LT", "SH", "ST", "UC", "UT", "UR"}
TERM_VRS = TEXT_VRS | {"AE", "CS", "PN", "IS", "DS"}
DATE_VRS = {"DA", "DT", "TM"}
DATE_CHARACTERS = re.compile(r"[\d:.+\- ]*")
DICOMDIR = "1.2.840.10008.1.3.10"
SECONDARY_CAPTURE = "1.2.840.10008.5.1.4.1.1.7"
# E.3.1 names ultrasound; the other modalities are this project's judgement.
BURNED_IN_MODALITIES = {"US", "IVUS", "ES", "XC", "GM", "SC", "OT", "RF", "XA"}
DAYS_APART = 7
UNUSED = "(no block)"  # stands for the creator of a private creator element that names nothing
UNDECIDED_UIDS = "UIDs that only a complete --known list could prove were replaced"


@dataclass(frozen=True)
class Finding:
    severity: str
    rule: str
    file: int | None  # position in Result.files
    where: str
    message: str
    action: str = ""  # Annex E action code in force, when a table rule applied
    value: str = ""  # raw; reports mask it


@dataclass
class FileInfo:
    path: str
    status: str = "ok"  # ok, corrupt, not-dicom, skipped
    detail: str = ""
    parsed: bool = False  # a damaged file can still be checked as far as it can be read
    study: str = ""
    patient: str = ""
    patient_name: str = ""
    birth_date: str = ""
    study_date: str = ""
    acquisition_date: str = ""
    acquisition_datetime: str = ""
    frame_of_reference: str = ""


@dataclass
class Result:
    options: frozenset[str]
    known: bool
    files: list[FileInfo] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    unverified: Counter[str] = field(default_factory=Counter)
    elements: int = 0

    @property
    def exit_code(self) -> int:
        if any(f.severity == FAIL for f in self.findings):
            return 1
        return 3 if self.findings else 0


def scan(
    root: Path,
    options: frozenset[str] = frozenset(),
    known: Terms | None = None,
    allow: re.Pattern[str] | None = None,
) -> Result:
    # pydicom quotes offending values in warnings and log lines, which would print the very
    # identifiers this tool masks.
    logger = logging.getLogger("pydicom")
    was_disabled, was_mode = logger.disabled, config.settings.reading_validation_mode
    logger.disabled = True
    config.settings.reading_validation_mode = config.IGNORE
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return _Scanner(root, options, known, allow).run()
    finally:
        logger.disabled = was_disabled
        config.settings.reading_validation_mode = was_mode


def list_files(root: Path) -> Iterator[tuple[Path, str]]:
    """Every file below root in a stable order, with a reason if it must not be opened."""

    def refuse(error: OSError) -> None:
        raise error

    for folder, subfolders, names in os.walk(root, onerror=refuse):
        subfolders.sort()
        for name in list(subfolders):
            path = Path(folder, name)
            if path.is_symlink() or path.is_junction():
                subfolders.remove(name)
                yield path, "a link to a folder; not followed"
        for name in sorted(names):
            path = Path(folder, name)
            if path.is_symlink():
                yield path, "a symbolic link; not followed"
            elif not path.is_file():
                yield path, "not a regular file"
            else:
                yield path, ""


def _text(ds: Dataset, keyword: str) -> str:
    try:
        value = ds.get(keyword)
    except Exception:  # a damaged element is reported by the element walk
        return ""
    return "" if value is None else str(value).strip()


@dataclass(frozen=True)
class Element:
    tag: int
    vr: str
    value: Any
    where: str
    creator: str = ""


class _Scanner:
    def __init__(
        self,
        root: Path,
        options: frozenset[str],
        known: Terms | None,
        allow: re.Pattern[str] | None,
    ) -> None:
        self.root = root
        self.options = options
        self.known = known or Terms()
        self.allow = allow
        self.result = Result(options, known is not None)
        self.names: defaultdict[str, Terms] = defaultdict(Terms)
        self.current = 0
        self.study_terms = Terms()
        self.sop_class = ""
        if "retain-full-dates" in options:
            self.dates = "keep"
        else:
            self.dates = "modified" if "retain-modified-dates" in options else "remove"

    def run(self) -> Result:
        paths = list(list_files(self.root))
        # ponytail: every file is parsed twice, so that a name found in the last file of a study
        # is searched for in the first. Cache the parsed text if large exports prove too slow.
        for path, problem in paths:
            info = FileInfo(path.relative_to(self.root).as_posix())
            self.result.files.append(info)
            if problem:
                info.status, info.detail = "skipped", problem
            else:
                self._survey(path, info)
        for index, (path, _) in enumerate(paths):
            self._check(index, path)
        self._cross_file()
        return self.result

    # -------------------------------------------------------------- reading

    def _read(self, path: Path) -> pydicom.FileDataset:
        """Only after _inflated_end has shown that a deflated file is safe to unpack."""
        ds = pydicom.dcmread(path, defer_size=MAX_VALUE_BYTES)
        if not ds:
            raise ValueError("empty data set")
        return ds

    def _survey(self, path: Path, info: FileInfo) -> None:
        try:
            size, tail, trailing = _inflated_end(path) or (*_end(path), False)
            ds = self._read(path)
            problem = _truncated(ds, size, tail)  # before the walk, which drops the raw offsets
            if trailing:
                problem = "bytes after the compressed data were not examined"
            elements = list(self._walk(ds))
        except InvalidDicomError:
            info.status = "not-dicom"
            info.detail = "no DICM marker at byte 128, so it was not checked"
            return
        except _TooLarge:
            info.status = "corrupt"
            info.detail = (
                f"unpacks to more than {MAX_INFLATED_BYTES // 2**20} MB, so it was not examined"
            )
            return
        except Exception as error:  # hostile input: pydicom raises many different types
            info.status = "corrupt"
            info.detail = f"could not be read ({type(error).__name__}), so it was not checked"
            return
        info.parsed = True
        if problem:
            info.status, info.detail = "corrupt", problem
        info.study = _text(ds, "StudyInstanceUID")
        info.patient = _text(ds, "PatientID")
        info.patient_name = _text(ds, "PatientName")
        info.birth_date = _text(ds, "PatientBirthDate")
        info.study_date = _text(ds, "StudyDate")
        info.acquisition_date = _text(ds, "AcquisitionDate")
        info.acquisition_datetime = _text(ds, "AcquisitionDateTime")
        info.frame_of_reference = _text(ds, "FrameOfReferenceUID")
        for element in elements:
            if isinstance(element, Finding):
                continue
            for value in _strings(element.value):
                if self._allowed(value):
                    continue
                if element.vr == "PN" and detect.person_shape(value):
                    self._study(info).add_name(value, "surviving-name", "found in this study")
                elif element.tag == 0x00101000 and len(value) >= 4:  # Other Patient IDs
                    self._study(info).add_id(value, "surviving-id", "found in this study")

    def _study(self, info: FileInfo) -> Terms:
        return self.names[info.study or info.path]

    def _walk(self, ds: Dataset, prefix: str = "", depth: int = 0) -> Iterator[Element | Finding]:
        for tag in sorted(ds.keys()):
            number = int(tag)
            group, low = number >> 16, number & 0xFFFF
            keyword = keyword_for_tag(tag)
            where = prefix + (keyword or f"({group:04X},{low:04X})")
            if number in PIXEL_TAGS:
                continue
            raw = ds.get_item(tag, keep_deferred=True)
            length = getattr(raw, "length", 0)
            if getattr(raw, "value", b"") is None and length and length > MAX_VALUE_BYTES:
                yield Element(number, "large", None, where, self._creator_or_none(ds, number))
                continue
            try:
                element = ds[tag]
                vr, value = str(element.VR), element.value
                creator = _creator(ds, number) if group & 1 else ""
                if group & 1 and 0x10 <= low <= 0xFF and not _has_block(ds, number):
                    creator = UNUSED
            except Exception:  # one damaged element must not hide the others
                yield self._finding(
                    REVIEW, "undecodable", where, "could not be decoded, so it was not checked"
                )
                continue
            yield Element(number, vr, value, where, creator)
            if isinstance(value, Sequence):
                if depth >= MAX_DEPTH:
                    yield self._finding(
                        REVIEW,
                        "too-deep",
                        where,
                        f"nested more than {MAX_DEPTH} levels; not checked further",
                    )
                    continue
                for number_, item in enumerate(value, 1):
                    yield from self._walk(item, f"{where}[{number_}].", depth + 1)

    def _creator_or_none(self, ds: Dataset, tag: int) -> str:
        try:
            return _creator(ds, tag) if tag >> 16 & 1 else ""
        except Exception:  # a damaged creator element is reported on its own
            return ""

    # -------------------------------------------------------------- one file

    def _check(self, index: int, path: Path) -> None:
        self.current = index
        info = self.result.files[index]
        self.study_terms = self._study(info) if info.parsed else Terms()
        self._check_path(info)
        if info.status != "ok":
            self._add(REVIEW, "not-checked", "file", info.detail)
        if not info.parsed:
            return
        try:
            ds = self._read(path)
            self.sop_class = str(ds.file_meta.get("MediaStorageSOPClassUID", ""))
            for element in self._walk(ds):
                if isinstance(element, Finding):
                    self.result.findings.append(element)
                else:
                    self._check_element(element)
            for element in self._walk(ds.file_meta, "file meta: "):
                if isinstance(element, Element):
                    self._check_meta(element, ds)
        except Exception as error:
            info.status = "corrupt"
            info.detail = f"stopped part-way ({type(error).__name__}); not fully checked"
            self._add(REVIEW, "not-checked", "file", info.detail)
            return
        self._check_binary(ds.preamble or b"", "128-byte preamble")
        self._check_path_uids(info, ds)
        self._check_markers(ds)

    def _finding(
        self, severity: str, rule: str, where: str, message: str, action: str = "", value: str = ""
    ) -> Finding:
        return Finding(severity, rule, self.current, where, message, action, value)

    def _add(
        self, severity: str, rule: str, where: str, message: str, action: str = "", value: str = ""
    ) -> None:
        self.result.findings.append(self._finding(severity, rule, where, message, action, value))

    def _allowed(self, value: str) -> bool:
        return bool(self.allow and self.allow.fullmatch(value.strip()))

    def _check_element(self, e: Element) -> None:
        self.result.elements += 1
        before = len(self.result.findings)
        action = self._check_rule(e)
        if e.vr == "large":
            self.result.unverified["values over 8 MB, contents not searched"] += 1
            if len(self.result.findings) == before:
                self._add(
                    REVIEW, "not-examined", e.where, "is over 8 MB, so it was not examined", action
                )
        elif e.vr == "UI":
            self._check_uids(e, action)
        elif e.vr in DATE_VRS | {"AS"}:
            for value in _strings(e.value):
                if e.vr in ("DA", "DT") and detect.parse_da(value) in self.known.dates:
                    message = "holds a date from the --known list"
                    self._add(FAIL, "known-identifier", e.where, message, action, value)
                    continue
                self._check_text(value, e.where, [self.known], False)
                if e.vr != "AS" and not DATE_CHARACTERS.fullmatch(value) and action in ("", *"KC"):
                    self._add(REVIEW, "malformed", e.where, "is not a date or time", action, value)
        elif e.vr in TERM_VRS:
            creator = bool(e.tag >> 16 & 1) and 0x10 <= (e.tag & 0xFFFF) <= 0xFF
            for value in _strings(e.value):
                patterns = (
                    e.vr in TEXT_VRS
                    and e.tag not in CODE_TAGS
                    and not (creator and value in SAFE_CREATORS)  # "SIEMENS MR HEADER"
                )
                # A PatientName that already has its own finding would otherwise match itself.
                terms = [self.known] if e.vr == "PN" else [self.known, self.study_terms]
                self._check_text(value, e.where, terms, patterns, e.vr == "CS")
        elif isinstance(e.value, (bytes, bytearray)):
            self._check_binary(bytes(e.value), e.where)

    def _check_rule(self, e: Element) -> str:
        """Apply Table E.1-1. Returns the action code in force."""
        group, low = e.tag >> 16, e.tag & 0xFFFF
        if _is_empty(e):
            return ""
        if group & 1 and 0x10 <= low <= 0xFF:
            if e.creator == UNUSED and not (
                "retain-safe-private" in self.options and _joined(e.value) in SAFE_CREATORS
            ):
                self._add(
                    FAIL,
                    "private",
                    e.where,
                    "private creator without a block",
                    "X",
                    _joined(e.value),
                )
            return ""  # otherwise it is reported with the block it names
        if group == 0x0004 and self.sop_class != DICOMDIR:
            self._add(FAIL, "annex-e", e.where, "group 0004 is only allowed in a DICOMDIR (E.1.1)")
        rule = rule_for(e.tag)
        action = rule.action(self.options) if rule else ""
        sequence = isinstance(e.value, Sequence)
        value = "" if sequence or e.vr == "large" else _joined(e.value)

        if group & 1:
            known_creator = e.creator in SAFE_CREATORS
            if action == "C" and is_safe_private(e.tag, e.creator):
                self.result.unverified["private elements kept as listed safe (Table E.3.10-1)"] += 1
                return action
            who = f"creator {e.creator}" if known_creator else "creator not in Table E.3.10-1"
            what = "not in the safe list" if action == "C" else "must be removed"
            self._add(FAIL, "private", e.where, f"private element, {what}; {who}", action, value)
        elif not action:
            self._check_unlisted(e)
        elif action == "K":
            self.result.unverified["values kept by a retain option"] += 1
        elif action == "C":
            self.result.unverified["values kept as cleaned; only patterns were checked"] += 1
        elif action == "X" and not sequence and self._is_blank_dummy(e):
            self.result.unverified["dummies left in attributes that should be removed"] += 1
        elif action == "X":
            self._add(
                FAIL,
                "annex-e",
                e.where,
                "must be removed, but has a value",
                action,
                value,
            )
        elif action == "U" or e.vr == "UI":
            pass  # counted by _check_uids
        elif sequence:
            if self._has_content(e.value):
                self._add(
                    REVIEW,
                    "annex-e",
                    e.where,
                    "must be emptied or replaced; confirm that these contents are dummies",
                    action,
                )
        elif e.vr != "large":
            self._check_dummy(e, action)
        return action

    def _has_content(self, items: Sequence, depth: int = 0) -> bool:
        """Something inside a sequence that is neither a dummy nor only structure.

        UIDs are counted elsewhere, and code strings are fixed vocabulary.
        """
        if depth > MAX_DEPTH:
            return True
        try:
            elements = [
                Element(int(element.tag), str(element.VR), element.value, "")
                for item in items
                for element in item
            ]
        except Exception:  # the element walk reports what cannot be decoded
            return True
        for e in elements:
            if isinstance(e.value, Sequence):
                if self._has_content(e.value, depth + 1):
                    return True
            elif not (
                e.vr in ("UI", "CS")
                or _is_empty(e)
                or all(self._is_dummy(e, v) for v in _strings(e.value) or [_joined(e.value)])
            ):
                return True
        return False

    def _check_name(self, e: Element, value: str, action: str) -> None:
        """A person name is accepted only if it is recognised; anything else gets a finding."""
        known_rule = "must be emptied or replaced" if action else "not in Table E.1-1"
        rule = "annex-e" if action else "unlisted-name"
        if self._is_dummy(e, value):
            self.result.unverified["values accepted as dummies or pseudonyms"] += 1
        elif detect.person_shape(value):
            severity = FAIL if detect.person_shape(value) > 1 else REVIEW
            message = f"{known_rule}, but looks like a person's name"
            self._add(severity, rule, e.where, message, action, value)
        else:
            message = f"{known_rule}, and is not a recognised stand-in for a name"
            self._add(REVIEW, rule, e.where, message, action, value)

    def _check_dummy(self, e: Element, action: str) -> None:
        """Codes with Z or D allow a dummy value, so presence alone proves nothing."""
        for value in _strings(e.value) or [_joined(e.value)]:
            if e.vr == "PN":
                self._check_name(e, value, action)
            elif self._is_dummy(e, value):
                self.result.unverified["values accepted as dummies or pseudonyms"] += 1
            else:
                kind = "date or time" if e.vr in DATE_VRS else "value"
                self._add(
                    REVIEW,
                    "annex-e",
                    e.where,
                    f"must be emptied or replaced; confirm that this {kind} is a dummy",
                    action,
                    value,
                )

    def _is_dummy(self, e: Element, value: str) -> bool:
        if self._allowed(value):
            return True
        if e.vr == "PN":
            return detect.is_stand_in_name(value)
        if e.vr in ("DA", "DT"):
            return detect.is_dummy_date(value)
        if e.vr in ("TM", "AS"):
            return detect.is_dummy_time(value)
        if isinstance(e.value, (bytes, bytearray)):
            value = e.value.decode("latin-1").strip(" \0")
            if not value.isalpha():
                return False
        return detect.is_placeholder(value)

    def _is_blank_dummy(self, e: Element) -> bool:
        """A dummy that cannot tell anything: a dummy date, or a stand-in word without a number."""
        values = _strings(e.value)
        return bool(values) and all(
            self._is_dummy(e, v) and (e.vr in ("DA", "DT") or not re.search(r"[1-9]", v))
            for v in values
        )

    def _check_unlisted(self, e: Element) -> None:
        """Attributes outside Table E.1-1 whose value representation is a risk by itself."""
        for value in _strings(e.value):
            if e.vr == "PN":
                self._check_name(e, value, "")
            elif e.vr in DATE_VRS and self.dates == "remove" and not self._is_dummy(e, value):
                self._add(
                    REVIEW,
                    "unlisted-date",
                    e.where,
                    "a date or time outside Table E.1-1",
                    "",
                    value,
                )

    def _check_uids(self, e: Element, action: str) -> None:
        for value in _strings(e.value):
            if not re.fullmatch(r"[\d.]+", value):
                self._add(REVIEW, "malformed", e.where, "is not a UID", action, value)
                self._check_text(value, e.where, [self.known, self.study_terms], True)
                continue
            if value in self.known.uids:
                message = "holds an original UID from the --known list"
                self._add(FAIL, "known-identifier", e.where, message, action, value)
                continue
            for severity, message in self.known.find_in_uid(value):
                self._add(severity, "known-identifier", e.where, message, action, value)
            if action not in ("", "K", "X"):
                self.result.unverified[UNDECIDED_UIDS] += 1
            if detect.has_date_component(value) and not value.startswith("1.2.840.10008."):
                self.result.unverified["UIDs with a part that reads as a date"] += 1

    def _check_text(
        self,
        text: str,
        where: str,
        terms: list[Terms],
        patterns: bool,
        coded: bool = False,
        level: int = detect.TEXT,
    ) -> None:
        """Report each stretch of text once, by the strongest evidence for it.

        The --known list is compared whatever the options are: they say which attributes may stay,
        and the list says which values must not.
        """
        hits: list[Hit] = []
        for index, source in enumerate(terms):
            hits += [
                h
                for h in source.find(text)
                if (index == 0 or not self._allowed(text[h.start : h.end]))
                # A code string such as HAND is a body part, not a one-word match of a name.
                and not (coded and h.severity == REVIEW)
            ]
        for m in detect.UID_TEXT.finditer(text):
            if m[0] in self.known.uids:
                message = "contains an original UID from the --known list"
                hits.append(Hit(FAIL, "known-identifier", message, *m.span()))
            for severity, message in self.known.find_in_uid(m[0]):
                hits.append(Hit(severity, "known-identifier", message, *m.span()))
        if patterns or self.known.dates:
            for hit, meanings, needed in detect.find_dates(text):
                if meanings & self.known.dates:
                    severity = detect.known_date_severity(hit, text)
                    message = "contains a date from the --known list"
                    hits.append(Hit(severity, "known-identifier", message, hit.start, hit.end))
                elif patterns and needed <= level and self.dates == "remove":
                    hits.append(hit)
                elif patterns and needed <= level and self.dates == "modified":
                    message = "contains a date; confirm that it was modified"
                    hits.append(Hit(REVIEW, hit.rule, message, hit.start, hit.end))
        if patterns:
            hits += [
                h for h in detect.find_patterns(text) if not self._allowed(text[h.start : h.end])
            ]
        taken = bytearray(len(text))
        for hit in sorted(hits, key=lambda h: h.severity != FAIL):
            if not any(taken[hit.start : hit.end]):
                taken[hit.start : hit.end] = b"\1" * (hit.end - hit.start)
                self._add(hit.severity, hit.rule, where, hit.message, "", text[hit.start : hit.end])
        if (
            self.known.needles
            and not text.isascii()
            and all(h.rule != "known-identifier" for h in hits)
        ):
            # Text in a character set that the file does not declare is read as Latin-1.
            with contextlib.suppress(UnicodeEncodeError):
                self._check_bytes(text.encode("latin-1"), where)

    def _check_bytes(self, data: bytes, where: str) -> None:
        for name in self.known.find_bytes(data):
            message = "contains a name from the --known list in another character set"
            self._add(FAIL, "known-identifier", where, message, "", name)

    def _check_binary(self, data: bytes, where: str) -> None:
        """Search readable text inside a binary value, including UTF-16 and unknown VRs."""
        before = len(self.result.findings)
        # UTF-16 has a NUL beside each Latin letter; any other NUL separates two fields.
        joined = re.sub(
            rb"[\x20-\x7e\xa0-\xff](?:\0[\x20-\x7e\xa0-\xff]){2,}",
            lambda m: m[0].replace(b"\0", b""),
            data,
        ).replace(b"\0", b"\n")
        try:
            text = joined.decode("utf-8")
        except UnicodeDecodeError:
            text = joined.decode("latin-1")
        # Random bytes contain short surnames and things like a@b.c by chance. So unless the whole
        # value is text, a match counts only if it is strong and either long or among plain words.
        whole = re.sub(r"[\t\n\f\r]", "", text).isprintable()
        shortest = 2 if whole else 4
        for run in re.findall(rf"[^\x00-\x1f\x7f-\x9f]{{{shortest},}}", text):
            plain = len(re.findall(r"[A-Za-z0-9 ]", run)) >= 0.7 * len(run) and len(run) >= 8
            start = len(self.result.findings)
            self._check_text(run, where, [self.known, self.study_terms], whole or plain)
            if not whole:
                self.result.findings[start:] = [
                    f
                    for f in self.result.findings[start:]
                    if f.severity == FAIL and (plain or len(f.value) >= 5)
                ]
        if not any(f.rule == "known-identifier" for f in self.result.findings[before:]):
            self._check_bytes(data, where)

    def _check_meta(self, e: Element, ds: pydicom.FileDataset) -> None:
        self.result.elements += 1
        if _is_empty(e):
            return
        if e.tag == 0x00020003:
            sop = _text(ds, "SOPInstanceUID")
            if sop and str(e.value) != sop:
                self._add(
                    FAIL,
                    "stale-uid",
                    e.where,
                    "differs from SOPInstanceUID in the data set, which it must equal (PS3.10 7.1); it is probably the original",
                    "U",
                    str(e.value),
                )
            self._check_uids(e, RULES["00020003"].action(self.options))
            return
        value = _joined(e.value)
        if e.tag in META_TAGS and not (self._allowed(value) or detect.is_placeholder(value)):
            self._add(
                REVIEW,
                "file-meta",
                e.where,
                "file meta information must be replaced (E.1.1); confirm that it names the de-identifying application",
                "",
                value,
            )
        if isinstance(e.value, bytes):
            self._check_binary(e.value, e.where)
        elif e.vr == "UI":
            self._check_uids(e, "")
        else:
            self._check_text(value, e.where, [self.known, self.study_terms], False)

    def _check_markers(self, ds: pydicom.FileDataset) -> None:
        if self.sop_class == DICOMDIR:
            return
        if _text(ds, "PatientIdentityRemoved") != "YES":
            self._add(
                REVIEW,
                "not-declared",
                "PatientIdentityRemoved",
                "is not YES, which every de-identified data set must state (E.1.1)",
            )
        if not _text(ds, "DeidentificationMethod") and not ds.get(
            "DeidentificationMethodCodeSequence"
        ):
            self._add(
                REVIEW,
                "not-declared",
                "DeidentificationMethod",
                "neither this nor DeidentificationMethodCodeSequence says how the file was de-identified (E.1.1)",
            )
        self._check_burned_in(ds)

    def _check_burned_in(self, ds: Dataset) -> None:
        if not any(tag in ds for tag in PIXEL_TAGS):
            return
        self.result.unverified["images whose pixels were not looked at"] += 1
        if _text(ds, "RecognizableVisualFeatures") == "YES":
            self._add(
                REVIEW,
                "burned-in-risk",
                "RecognizableVisualFeatures",
                "is YES: the patient may be recognisable. Risk flag only; pixels were not analysed",
            )
        declared = _text(ds, "BurnedInAnnotation")
        modality, sop = _text(ds, "Modality"), _text(ds, "SOPClassUID")
        if declared == "YES":
            why = "BurnedInAnnotation is YES"
        elif declared == "NO":
            return
        elif sop == SECONDARY_CAPTURE or sop.startswith(SECONDARY_CAPTURE + "."):
            why = "secondary capture without BurnedInAnnotation"
        elif modality in BURNED_IN_MODALITIES:
            why = f"modality {modality} without BurnedInAnnotation"
        else:
            return
        self._add(
            REVIEW,
            "burned-in-risk",
            "PixelData",
            f"{why}: text may be burned in. Risk flag only; pixels were not analysed",
        )

    def _check_path(self, info: FileInfo) -> None:
        for part in info.path.split("/"):
            terms = [self.known, self.study_terms]
            self._check_text(part, "file path", terms, True, level=detect.PATH)

    def _check_path_uids(self, info: FileInfo, ds: Dataset) -> None:
        """A tool that replaces UIDs but copies file names leaves the original UID in the path."""
        keywords = ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID")
        own = {_text(ds, keyword) for keyword in keywords}
        for m in detect.UID_TEXT.finditer(info.path):
            if m[0] not in own | self.known.uids and "retain-uids" not in self.options:
                self._add(
                    REVIEW,
                    "stale-uid",
                    "file path",
                    "contains a UID that is not the study, series or instance UID in the file; it may be the original",
                    "",
                    m[0],
                )

    # -------------------------------------------------------------- across files

    def _cross_file(self) -> None:
        """Contradictions between files that a consistent de-identification cannot produce."""
        readable = [(i, f) for i, f in enumerate(self.result.files) if f.study]
        self._one_value(
            readable, "study", "patient", FAIL, "PatientID", "one study has more than one PatientID"
        )
        self._one_value(
            readable,
            "study",
            "patient_name",
            FAIL,
            "PatientName",
            "one study has more than one PatientName",
        )
        self._one_value(
            readable,
            "study",
            "birth_date",
            REVIEW,
            "PatientBirthDate",
            "one study has more than one PatientBirthDate",
        )
        self._one_value(
            readable,
            "study",
            "study_date",
            REVIEW,
            "StudyDate",
            "one study has more than one StudyDate; the date shift is not consistent",
        )
        self._one_value(
            readable,
            "patient",
            "patient_name",
            REVIEW,
            "PatientName",
            "one PatientID has more than one PatientName",
        )
        self._one_value(
            readable,
            "frame_of_reference",
            "patient",
            REVIEW,
            "PatientID",
            "files that share a FrameOfReferenceUID have different PatientIDs",
        )
        for index, info in readable:
            self.current = index
            study, acquired = _real_date(info.study_date), _real_date(info.acquisition_date)
            stamp = _real_date(info.acquisition_datetime)
            if acquired and stamp and acquired != stamp:
                self._add(
                    REVIEW,
                    "inconsistent",
                    "AcquisitionDateTime",
                    "names a different day than AcquisitionDate; the date shift is not consistent",
                )
            acquired = acquired or stamp
            if study and acquired and abs((acquired - study).days) > DAYS_APART:
                self._add(
                    REVIEW,
                    "inconsistent",
                    "AcquisitionDate",
                    f"is more than {DAYS_APART} days from StudyDate; one of them may not have been shifted",
                )

    def _one_value(
        self,
        files: list[tuple[int, FileInfo]],
        by: str,
        attribute: str,
        severity: str,
        where: str,
        message: str,
    ) -> None:
        groups: defaultdict[str, defaultdict[str, list[int]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for index, info in files:
            key, value = getattr(info, by), getattr(info, attribute)
            if key and value and not key.startswith("1.2.840.10008."):  # well-known frames
                groups[key][value].append(index)
        for values in groups.values():
            studies = {self.result.files[i].study for members in values.values() for i in members}
            if len(values) < 2 or (by == "frame_of_reference" and len(studies) < 2):
                continue  # within one study the study check already reports it
            # The odd ones out are the files to look at; on a tie, nobody can say which.
            largest = max(len(members) for members in values.values())
            usual = [v for v, members in values.items() if len(members) == largest]
            for value, members in values.items():
                if usual != [value]:
                    for self.current in members:
                        self._add(severity, "inconsistent", where, message, "", value)


# ------------------------------------------------------------------ helpers


class _TooLarge(Exception):
    pass


def _end(path: Path) -> tuple[int, bytes]:
    with path.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - 8))
        return size, handle.read(8)


def _inflated_end(path: Path) -> tuple[int, bytes, bool] | None:
    """Unpack a deflated file without keeping it, because a small one can fill the memory.

    Returns the unpacked size, its last 8 bytes, and whether bytes follow the compressed data.
    """
    with path.open("rb") as handle:
        read_preamble(handle, force=False)
        meta = _read_file_meta_info(handle)
        if meta.get("TransferSyntaxUID") != DeflatedExplicitVRLittleEndian:
            return None
        unpacker = zlib.decompressobj(-zlib.MAX_WBITS)
        size, tail, chunk = 0, b"", b""
        while not unpacker.eof:
            chunk = unpacker.unconsumed_tail or handle.read(2**16)
            out = unpacker.decompress(chunk, 2**20)
            if not chunk and not out:
                raise ValueError("compressed data ends early")
            size += len(out)
            tail = (tail + out)[-8:]
            if size > MAX_INFLATED_BYTES:
                raise _TooLarge
        rest = unpacker.unused_data + handle.read(2)
        return size, tail, rest not in (b"", b"\0")  # one NUL pads to an even length


def _has_block(ds: Dataset, creator_tag: int) -> bool:
    first = (creator_tag & 0xFFFF0000) | (creator_tag & 0xFF) << 8
    return any(first <= int(tag) <= first | 0xFF for tag in ds.keys())  # noqa: SIM118


def _real_date(value: str) -> date | None:
    return None if detect.is_dummy_date(value) else detect.parse_da(value)


def _strings(value: Any) -> list[str]:
    if value is None or isinstance(value, (bytes, bytearray, Sequence)):
        return []
    values = value if isinstance(value, (MultiValue, list, tuple)) else [value]
    return [text for v in values if v is not None and (text := str(v).strip(" \0"))]


def _joined(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return f"{len(value)} bytes of binary data"
    return "\\".join(_strings(value))


def _is_empty(e: Element) -> bool:
    if e.vr == "large":
        return False
    if isinstance(e.value, (bytes, bytearray)):
        return not e.value.strip(b" \0")
    if isinstance(e.value, Sequence):
        return len(e.value) == 0
    return not _strings(e.value)


def _creator(ds: Dataset, tag: int) -> str:
    block = (tag >> 8) & 0xFF
    owner = (tag >> 16, block)
    return str(ds[owner].value).strip() if block >= 0x10 and owner in ds else ""


def _truncated(ds: pydicom.FileDataset, size: int, tail: bytes) -> str:
    """pydicom accepts a file that breaks off, so compare the last element with the size."""
    last, end, closed = 0, 0, True
    for tag in ds.keys():  # noqa: SIM118 - iterating the data set itself decodes it
        raw = ds.get_item(tag, keep_deferred=True)
        if isinstance(raw, RawDataElement):
            start, length, open_ended = raw.value_tell, raw.length, raw.length == 0xFFFFFFFF
        else:  # already parsed by pydicom, which does not keep the length
            start, length, open_ended = raw.file_tell or 0, None, bool(raw.is_undefined_length)
        if start > last:
            last, closed = start, not open_ended
            end = size if length is None or open_ended else start + length
    if not closed and tail not in (b"\xfe\xff\xdd\xe0\0\0\0\0", b"\xff\xfe\xe0\xdd\0\0\0\0"):
        return (
            "the last element is not closed; the file is truncated and was checked only up to there"
        )
    if end > size:
        return "the file ends in the middle of a value; it is truncated and was checked only up to there"
    if end < size:
        return "bytes after the last readable element were not checked; the file may be damaged"
    return ""
