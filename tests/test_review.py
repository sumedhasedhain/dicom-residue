"""Cases an independent review found: identifiers that were missed, or printed. All invented."""

import json
import time
import zlib
from pathlib import Path

import pytest
from conftest import ScanOne
from pydicom.dataset import Dataset
from pydicom.uid import DeflatedExplicitVRLittleEndian
from test_cli import run

from dicom_residue import demo
from dicom_residue import scan as scan_module
from dicom_residue.demo import clean_file
from dicom_residue.detect import FAIL, REVIEW, Terms, load_known
from dicom_residue.scan import Finding, scan
from dicom_residue.table import RULES


def known(tmp_path: Path, *rows: str) -> Terms:
    path = tmp_path / "known.csv"
    path.write_text("\n".join(["kind,value", *rows]), "utf-8")
    return load_known(path)


MARTA = ("name,Quillfeather^Marta", "id,48210937", "date,1961-09-23")


def has(findings: list[Finding], rule: str, severity: str | None = None) -> bool:
    return any(f.rule == rule and severity in (None, f.severity) for f in findings)


# ------------------------------------------------------------------ B1: person names

NAMES = [
    "48210937", "MRN48210937", "19610923", "555-234-5678", "marta@example.org",
    "QUILLFEATHER_MARTA", "Quillfeather/Marta", "Quillfeather;Marta", "Marta(Quillfeather)",
    "QUILLFEATHER01", "QuiIIf3ather^Mar7a", "सीता^शर्मा", "Jose\u0301^Nun\u0303ez", "マルタ・クイル",
    "Case^Pat", "Subject^Case", "Q^M", "Case^Pat 1961", "٤٨٢١٠٩٣٧", "????^????", "Na^De",
]  # fmt: skip


@pytest.mark.parametrize("value", NAMES)
@pytest.mark.parametrize(
    "keyword",
    ["PatientName", "OperatorsName", "ReferringPhysicianName", "PerformingPhysicianName",
     "PatientMotherBirthName", "OtherPatientNames"],
)  # fmt: skip
def test_unrecognised_name_values_are_never_silent(
    scan_one: ScanOne, keyword: str, value: str
) -> None:
    ds = clean_file(1, 1, 1)
    ds.SpecificCharacterSet = "ISO_IR 192"
    setattr(ds, keyword, value)
    assert any(f.where == keyword for f in scan_one(ds))


@pytest.mark.parametrize(
    ("value", "encoding", "declared"),
    [
        ("Müller^Jörg", "utf-8", None),
        ("山田^太郎", "utf-8", None),
        ("山田^太郎", "shift_jis", None),
        ("Иванов^Пётр", "utf-8", "ISO_IR 100"),
    ],
)
def test_name_in_an_undeclared_character_set(
    tmp_path: Path, value: str, encoding: str, declared: str | None
) -> None:
    ds = clean_file(1, 1, 1)
    raw = value.encode(encoding)
    raw += b" " * (len(raw) % 2)
    ds.PatientName = "Z" * len(raw)
    if declared:
        ds.SpecificCharacterSet = declared
    else:
        del ds.SpecificCharacterSet
    demo.save(ds, tmp_path / "1.dcm")
    data = (tmp_path / "1.dcm").read_bytes()
    (tmp_path / "1.dcm").write_bytes(data.replace(b"Z" * len(raw), raw))
    assert "PatientName" in {f.where for f in scan(tmp_path).findings}


def test_person_name_in_a_structured_report(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    item = Dataset()
    item.PersonName = "QUILLFEATHER_MARTA"
    ds.ContentSequence = [item]
    found = scan_one(ds, "clean-structured-content")
    assert ("ContentSequence[1].PersonName", FAIL) in {(f.where, f.severity) for f in found}


@pytest.mark.parametrize("value", ["SUBJ-001", "ANON^PATIENT", "Anonymous", "De-identified", ""])
def test_documented_stand_ins_are_accepted_as_names(scan_one: ScanOne, value: str) -> None:
    ds = clean_file(1, 1, 1)
    ds.PatientName = value
    assert scan_one(ds) == []


# ------------------------------------------------------------------ B2: masking

PATHS = [
    "482-109-37", "482 109 37", "943 476 591", "61-09-23", "23.9.61", "DOB 23 09 61", "Ray_Case",
    "Case^Pat", "Pat Head 1961", "CT_12",
]  # fmt: skip


def test_no_path_segment_is_printed(tmp_path: Path) -> None:
    export = tmp_path / "export"
    for name in PATHS:
        demo.save(clean_file(1, 1, 1), export / name / f"{name}.dcm")
    (export / "Ray_Case.xyzzy").write_text("x")
    json_path, html_path = tmp_path / "r.json", tmp_path / "r.html"
    done = run(export, "--json", json_path, "--html", html_path)
    outputs = done.stdout + done.stderr + json_path.read_text("utf-8")
    page = html_path.read_text("utf-8")
    outputs += page[page.index("<body>") :]
    for secret in [*PATHS, "Ray", "Pat", "xyzzy"]:
        assert secret not in outputs
    masked = json.loads(json_path.read_text("utf-8"))["files"]
    run(export, "--json", json_path, "--reveal")
    revealed = json.loads(json_path.read_text("utf-8"))["files"]
    assert [f["number"] for f in masked] == [f["number"] for f in revealed]
    assert len({f["path"] for f in masked}) == len(masked)
    assert "Ray_Case.xyzzy" in {f["path"] for f in revealed}


@pytest.mark.parametrize(
    "path", ["482-109-37", "943 476 591", "61-09-23", "23.9.61", "DOB 23 09 61"]
)
def test_numbers_in_a_path_are_findings(scan_one: ScanOne, path: str) -> None:
    assert any(f.where == "file path" for f in scan_one(clean_file(1, 1, 1), name=f"{path}/a.dcm"))


def test_messages_about_arguments_do_not_repeat_them(tmp_path: Path) -> None:
    done = run(tmp_path, "Quillfeather Marta")
    assert done.returncode == 2
    assert "Quillfeather" not in done.stderr
    missing = run(tmp_path / "Quillfeather")
    assert (missing.returncode, "Quillfeather" in missing.stderr) == (2, False)


def test_masked_value_does_not_show_a_family_name(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.PatientName = "王^小明"
    demo.save(ds, tmp_path / "1.dcm")
    assert "王" not in run(tmp_path).stdout


# ------------------------------------------------------------------ B3: --known


@pytest.mark.parametrize(
    "option",
    ["retain-full-dates", "retain-modified-dates", "retain-uids", "clean-descriptors"],
)
def test_known_identifiers_are_found_under_every_option(
    scan_one: ScanOne, tmp_path: Path, option: str
) -> None:
    ds = clean_file(1, 1, 1)
    ds.ImplantName, ds.StudyDate, ds.StudyDescription = "x 23/09/1961", "19610923", "23/09/1961"
    ds.SeriesInstanceUID = "1.2.840.99999.7.1"
    found = scan_one(ds, option, known=known(tmp_path, *MARTA, "uid,1.2.840.99999.7.1"))
    where = {f.where for f in found if f.rule == "known-identifier" and f.severity == FAIL}
    assert where == {"ImplantName", "StudyDate", "StudyDescription", "SeriesInstanceUID"}


@pytest.mark.parametrize(
    "uid",
    ["1.2.840.99999.3.19610923.1", "1.2.840.99999.3.19610923101500.1", "1.2.840.99999.48210937001",
     "1.2.840.99999.48210937"],
)  # fmt: skip
def test_known_values_inside_uids(scan_one: ScanOne, tmp_path: Path, uid: str) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyInstanceUID = uid
    assert has(scan_one(ds, known=known(tmp_path, *MARTA)), "known-identifier")


@pytest.mark.parametrize(
    "text",
    ["23-09-61", "230961", "610923", "23SEP61", "23 Sep 1961", "19610923143000", "1961年9月23日",
     "23 septembre 1961", "23. September 1961", "23 de septiembre de 1961", "23 09 1961", "23.9.61",
     "09/23/61", "482-10-937", "4821-0937", "4821 0937", "0048210937", "QUILLFEATHER,MARTA",
     "MQuillfeather", "marta.quillfeather", "４８２１０９３７"],
)  # fmt: skip
def test_known_values_in_other_spellings(scan_one: ScanOne, tmp_path: Path, text: str) -> None:
    ds = clean_file(1, 1, 1)
    ds.ImplantName = f"x {text}"
    terms = known(tmp_path, *MARTA)
    assert has(scan_one(ds, "retain-full-dates", known=terms), "known-identifier")
    ds.ImplantName = "x"
    ds.OperatorsName = text
    assert has(scan_one(ds, "retain-full-dates", known=terms), "known-identifier")


def test_known_date_in_a_malformed_date_element(scan_one: ScanOne, tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00100030, "DA", "")
    ds["PatientBirthDate"]._value = "23/09/1961"
    assert has(scan_one(ds, known=known(tmp_path, *MARTA)), "known-identifier", FAIL)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("山田^太郎", "患者山田太郎さんの検査"),
        ("김^민준", "김민준님 검사"),
        ("王^小明", "病人王小明的检查"),
        ("सीता^शर्मा", "मरीज सीता शर्मा की जांच"),
        ("สมชาย^ใจดี", "ผู้ป่วยสมชายใจดีมา"),
        ("O'Brien^Ann", "OBRIEN"),
        ("Müller^Jörg", "MUELLER"),
        ("Mueller^Joerg", "Müller"),
        ("Sørensen^Bo", "SORENSEN"),
        ("Sørensen^Bo", "Soerensen"),
        ("van der Berg^Jan", "VANDERBERG"),
        ("Jan van der Berg", "vanderberg"),
        ("Smith-Jones^Al", "SMITHJONES"),
        ("Иванов^Пётр", "пациент ИВАНОВ"),
        ("Jos\u00e9 N\u00fa\u00f1ez", "Nun\u0303ez"),
    ],
)
def test_known_names_in_other_scripts_and_spellings(
    scan_one: ScanOne, tmp_path: Path, name: str, text: str
) -> None:
    ds = clean_file(1, 1, 1)
    ds.ImplantName = text
    found = scan_one(ds, known=known(tmp_path, f"name,{name}"))
    assert has(found, "known-identifier", FAIL)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("Quillfeather^Marta", b"UN\0\0Quillfeather\0Marta\0\0ST\0"),
        ("Quillfeather^Marta", b"\x01" + "Quillfeather".encode("utf-16-be")),
        ("王^小明", b"\x01\x02" + "王小明".encode("gb18030") + b"\0\x07"),
        ("山田^太郎", b"\x01\x02" + "山田太郎".encode("shift_jis") + b"\0\x07"),
        ("山田^太郎", b"\x01\x02" + "山田太郎".encode("utf-16-le") + b"\0\x07"),
        ("Иванов^Пётр", b"\x01\x02" + "Иванов".encode("cp1251") + b"\0\x07"),
        ("Иванов^Пётр", b"\x01\x02" + "Иванов".encode("iso8859-5") + b"\0\x07"),
        ("Иванов^Пётр", b"\x01\x02\x03" + "Иванов".encode("utf-16-le") + b"\0\x07"),
    ],
)
def test_known_names_in_binary_values(
    scan_one: ScanOne, tmp_path: Path, name: str, data: bytes
) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00189999, "UN", data + b"\0" * (len(data) % 2))
    assert has(scan_one(ds, known=known(tmp_path, f"name,{name}")), "known-identifier")


# ------------------------------------------------------------------ M1, M3, M4: not examined


@pytest.mark.parametrize("option", ["", "clean-descriptors", "clean-structured-content"])
def test_values_too_large_to_search_prevent_a_pass(scan_one: ScanOne, option: str) -> None:
    for vr, tag, value in (
        ("OB", 0x00420011, b"%PDF-1.4 (Quillfeather)".ljust(9 * 2**20)),
        ("UT", 0x00221095, "a " * (9 * 2**19) + "Quillfeather"),
    ):
        ds = clean_file(1, 1, 1)
        ds.add_new(tag, vr, value)
        found = scan_one(ds, *([option] if option else []))
        assert [(f.rule, f.severity) for f in found] == [("not-examined", REVIEW)]


def test_structured_content_is_reported(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    item = Dataset()
    item.TextValue = "Marta Quillfeather attended"
    ds.ContentSequence = [item]
    assert [(f.where, f.severity) for f in scan_one(ds)] == [("ContentSequence", REVIEW)]
    item.TextValue = "ANONYMIZED"
    ds.ContentSequence = [item]
    assert scan_one(ds) == []


def deflated(path: Path, extra: bytes = b"") -> None:
    ds = clean_file(1, 1, 1)
    ds.file_meta.TransferSyntaxUID = DeflatedExplicitVRLittleEndian
    demo.save(ds, path)
    path.write_bytes(path.read_bytes() + extra)


def test_deflated_files(tmp_path: Path) -> None:
    deflated(tmp_path / "1.dcm")
    assert scan(tmp_path).findings == []
    deflated(tmp_path / "1.dcm", b"Quillfeather Marta")
    assert [f.rule for f in scan(tmp_path).findings] == ["not-checked"]


def test_decompression_stops_at_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    deflated(tmp_path / "1.dcm")
    monkeypatch.setattr(scan_module, "MAX_INFLATED_BYTES", 500)
    result = scan(tmp_path)
    assert [f.rule for f in result.findings] == ["not-checked"]
    assert "not examined" in result.findings[0].message
    assert result.exit_code == 3


def test_decompression_bomb_is_not_inflated_in_memory(tmp_path: Path) -> None:
    import tracemalloc

    deflated(tmp_path / "1.dcm")
    data = (tmp_path / "1.dcm").read_bytes()
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    bomb = b"".join(packer.compress(bytes(2**20)) for _ in range(300)) + packer.flush()
    start = data.index(DeflatedExplicitVRLittleEndian.encode()) + 22
    (tmp_path / "1.dcm").write_bytes(data[:start] + bomb)
    tracemalloc.start()
    result = scan(tmp_path)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert result.exit_code == 3
    assert peak < 50 * 2**20


# ------------------------------------------------------------------ M2: free text


@pytest.mark.parametrize(
    "text",
    ["20230405143000", "Dr.Quillfeather", "dr quillfeather", "Patient: quillfeather", "23-09-61",
     "23.09.61", "23SEP61", "23 f\u00e9vrier 1961", "23. Oktober 1961", "DOB 230961", "Tel. 030/901820",
     "020 7946 0958", "48-21-09-37"],
)  # fmt: skip
def test_common_forms_in_free_text(scan_one: ScanOne, text: str) -> None:
    ds = clean_file(1, 1, 1)
    ds.ImplantName = text
    assert [f.where for f in scan_one(ds)] == ["ImplantName"]


def test_timestamp_in_a_file_name(scan_one: ScanOne) -> None:
    found = scan_one(clean_file(1, 1, 1), name="CT_20230405143000.dcm")
    assert [f.rule for f in found] == ["text-date"]


# ------------------------------------------------------------------ M5: false alarms


def test_title_of_the_deidentifier_can_be_accepted(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.file_meta.SourceApplicationEntityTitle = "CLEANER_7"
    demo.save(ds, tmp_path / "1.dcm")
    assert scan(tmp_path).exit_code == 3
    assert run(tmp_path, "--allow", "CLEANER_7").returncode == 0
    ds.file_meta.SourceApplicationEntityTitle = "DEIDENT"
    demo.save(ds, tmp_path / "1.dcm")
    assert scan(tmp_path).exit_code == 0


def test_listed_private_creator_is_not_a_person(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    block = ds.private_block(0x0019, "SIEMENS MR HEADER", create=True)
    block.add_new(0x0C, "IS", "1000")
    assert scan_one(ds, "retain-safe-private") == []


# ------------------------------------------------------------------ minor findings


def test_many_matches_take_linear_time(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00221095, "UT", "2023-04-05 " * 100_000)
    start = time.perf_counter()
    found = scan_one(ds)
    assert time.perf_counter() - start < 90  # quadratic work would take many minutes
    assert len(found) == 100_000


def test_file_name_that_is_not_valid_unicode(tmp_path: Path) -> None:
    demo.save(clean_file(1, 1, 1), tmp_path / "export" / "a\udc80.dcm")
    out = tmp_path / "r.json"
    done = run(tmp_path / "export", "--reveal", "--json", out, "--html", tmp_path / "r.html")
    assert (done.returncode, done.stderr) == (0, "")
    assert len(json.loads(out.read_text("utf-8"))["files"]) == 1


def test_unproven_uids_stay_undecided_with_a_known_list(tmp_path: Path) -> None:
    demo.save(clean_file(1, 1, 1), tmp_path / "x" / "1.dcm")
    without = [v for k, v in scan(tmp_path / "x").unverified.items() if k.startswith("UIDs")]
    terms = known(tmp_path, "uid,1.2.3.4")
    result = scan(tmp_path / "x", known=terms)
    assert [v for k, v in result.unverified.items() if k.startswith("UIDs")] == without == [5]


def test_date_inside_a_uid_is_mentioned(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyInstanceUID = "1.2.840.99999.48210937.19610923.1"
    demo.save(ds, tmp_path / "1.dcm")
    assert any("reads as a date" in line for line in scan(tmp_path).unverified)


def test_private_creator_without_a_block(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00290010, "LO", "Quillfeather Marta")
    assert [(f.rule, f.severity) for f in scan_one(ds)] == [("private", FAIL)]


@pytest.mark.parametrize(
    ("keyword", "vr", "value"),
    [
        ("StudyDate", "DA", "19000101 Quillfeather Marta"),
        ("StudyTime", "TM", "SMITH"),
        ("SeriesInstanceUID", "UI", "QUILLFEATHER"),
        ("SelectorASValue", "AS", "SMTH"),
    ],
)
def test_text_in_place_of_a_dummy(scan_one: ScanOne, keyword: str, vr: str, value: str) -> None:
    ds = clean_file(1, 1, 1)
    setattr(ds, keyword, "")
    ds[keyword]._value = value
    assert keyword in {f.where for f in scan_one(ds)}


def test_every_file_meta_element_is_searched(scan_one: ScanOne, tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.file_meta.ImplementationVersionName = "QUILLFEATHER"
    found = scan_one(ds, known=known(tmp_path, *MARTA))
    assert [f.where for f in found] == ["file meta: ImplementationVersionName"]


def test_clean_wins_over_keep() -> None:
    rule = RULES["00400275"]  # Request Attributes Sequence or any other rule with both codes
    both = next(r for r in [rule, *RULES.values()] if {"K", "C"} <= set(r.options.values()))
    assert both.action(frozenset(both.options)) == "C"


def test_review_matches_in_multi_line_binary_text(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00189999, "UN", b"line one\r\nscan 20230405\r\nx")
    assert [(f.rule, f.severity) for f in scan_one(ds)] == [("text-date", REVIEW)]


def test_large_known_lists_load_and_search_in_linear_time() -> None:
    terms = Terms()
    start = time.perf_counter()
    for number in range(2000):
        terms.add_name(f"Fam\u00fc{number:04d}q^Given", "known-identifier", "x")
        terms.add_id(str(10_000_000 + number * 37), "known-identifier", "x")
    assert list(terms.find("0 " * 20_000)) == []
    assert list(terms.find_bytes(bytes(range(256)) * 2000)) == []
    assert time.perf_counter() - start < 60


def test_short_known_ids_must_have_the_same_breaks(tmp_path: Path) -> None:
    terms = known(tmp_path, "id,00481")
    assert [h.severity for h in terms.find("no 481")] == [FAIL]
    assert list(terms.find("4 81")) == []
    six = known(tmp_path, "id,481200")
    assert [h.severity for h in six.find("48 1200")] == [REVIEW]


def test_known_name_in_text_of_an_undeclared_character_set(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    del ds.SpecificCharacterSet
    ds.ImplantName = "Z" * 12
    path = tmp_path / "export" / "1.dcm"
    demo.save(ds, path)
    path.write_bytes(
        path.read_bytes().replace(b"Z" * 12, "\u0418\u0432\u0430\u043d\u043e\u0432".encode())
    )
    found = scan(
        tmp_path / "export",
        known=known(tmp_path, "name,\u0418\u0432\u0430\u043d\u043e\u0432^\u041f\u0451\u0442\u0440"),
    )
    assert has(found.findings, "known-identifier", FAIL)


def test_digits_in_a_known_name_are_not_a_term_of_their_own(tmp_path: Path) -> None:
    assert list(known(tmp_path, "name,Quill 2000^Marta").find("TR 2000")) == []


# ------------------------------------------------------------------ found while checking the fixes


@pytest.mark.parametrize(
    "value", ["1961092310", "19610923101560", "19610923", "19610923101500.123456+0100"]
)
def test_known_date_in_every_date_time_form(scan_one: ScanOne, tmp_path: Path, value: str) -> None:
    ds = clean_file(1, 1, 1)
    ds.AcquisitionDateTime = ""
    ds["AcquisitionDateTime"]._value = value
    found = scan_one(ds, "retain-full-dates", known=known(tmp_path, *MARTA))
    assert [(f.rule, f.severity) for f in found] == [("known-identifier", FAIL)]


def test_damaged_element_in_a_sequence_does_not_hide_later_ones(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    item = Dataset()
    item.add_new(0x0040A30A, "US", 7)
    ds.ContentSequence = [item]
    ds.add_new(0x40004000, "LT", "Quillfeather")  # Text Comments, after the sequence
    path = tmp_path / "export" / "1.dcm"
    demo.save(ds, path)
    data = path.read_bytes()
    assert data.count(b"\x40\x00\x0a\xa3US") == 1
    # Two bytes cannot be a 64-bit number, so decoding this element fails.
    path.write_bytes(data.replace(b"\x40\x00\x0a\xa3US", b"\x40\x00\x0a\xa3FD"))
    where = {(f.where, f.severity) for f in scan(tmp_path / "export").findings}
    assert ("TextComments", FAIL) in where
    assert ("ContentSequence", REVIEW) in where


def test_another_match_does_not_hide_an_undeclared_character_set(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    del ds.SpecificCharacterSet
    ds.StudyDescription = "2023-04-05 " + "Z" * 13
    path = tmp_path / "export" / "1.dcm"
    demo.save(ds, path)
    name = "\u0418\u0432\u0430\u043d\u043e\u0432"
    path.write_bytes(path.read_bytes().replace(b"Z" * 13, name.encode() + b" "))
    terms = known(tmp_path, f"name,{name}^\u041f\u0451\u0442\u0440")
    found = scan(tmp_path / "export", frozenset({"clean-descriptors"}), known=terms).findings
    assert {f.rule for f in found} == {"text-date", "known-identifier"}


@pytest.mark.parametrize("data", [b"Lee\0Kim\0", b"\0L\0e\0e\0 \0K\0i\0m", b"L\0e\0e\0"])
def test_short_names_in_values_that_are_all_text(
    scan_one: ScanOne, tmp_path: Path, data: bytes
) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x00189999, "UN", data + b"\0" * (len(data) % 2))
    assert has(scan_one(ds, known=known(tmp_path, "name,Lee^Kim")), "known-identifier", FAIL)
