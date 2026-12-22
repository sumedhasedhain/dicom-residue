from pathlib import Path

import pytest

from dicom_residue import detect
from dicom_residue.detect import FAIL, REVIEW, KnownFileError, Terms, load_known


def found(text: str) -> set[tuple[str, str]]:
    hits = [
        *detect.find_patterns(text),
        *(h for h, _, level in detect.find_dates(text) if level == detect.TEXT),
    ]
    return {(hit.severity, hit.rule) for hit in hits}


@pytest.mark.parametrize(
    ("text", "severity", "rule"),
    [
        ("CT chest abdomen pelvis - 55F Dr. Smith", FAIL, "text-name"),  # PS3.15 E.3.5
        ("seen by Mrs Oduya", FAIL, "text-name"),
        ("DR SMITH", REVIEW, "text-name"),  # DR may be digital radiography
        ("Dr. Hand", REVIEW, "text-name"),  # PS3.15 E.3.5 names this very case
        ("Referred by: Oduya", REVIEW, "text-name"),
        ("prior 2023-04-05", FAIL, "text-date"),
        ("prior 2023-04-05T10:30", FAIL, "text-date"),
        ("prior 04/05/2023", FAIL, "text-date"),
        ("5 Apr 2023", FAIL, "text-date"),
        ("05-APR-2023", FAIL, "text-date"),
        ("April 5th, 2023", FAIL, "text-date"),
        ("5.4.2023", REVIEW, "text-date"),
        ("04/05/23", REVIEW, "text-date"),
        ("scan_20230405_b", REVIEW, "text-date"),
        ("call 555-234-5678", FAIL, "text-phone"),
        ("(212) 555-0199", FAIL, "text-phone"),
        ("+44 20 7946 0958", FAIL, "text-phone"),
        ("Tel. 020 7946 0958", FAIL, "text-phone"),
        ("a.person@example.org", FAIL, "text-email"),
        ("MRN: 48210", FAIL, "text-id"),
        ("Patient ID AB-48210937", FAIL, "text-id"),
        ("acc no 7781234", FAIL, "text-id"),
        ("078-05-1120", FAIL, "text-id"),
        ("ref H4821093", REVIEW, "text-id"),
        ("CT_48210937_1.dcm", REVIEW, "text-id"),
        ("x_2023-04-05_ct", FAIL, "text-date"),
    ],
)
def test_patterns_are_found(text: str, severity: str, rule: str) -> None:
    assert (severity, rule) in found(text)


@pytest.mark.parametrize(
    "text",
    [
        "Head^Routine",
        "AXIAL T2 FLAIR 3mm",
        "DR CHEST PA",
        "MS LESION PROTOCOL",
        "MS plaque",
        "Thorax 1.25 B70f",
        "Patient: Supine",
        "Patient ID: SUBJ-0001",
        "1.2.840.10008.5.1.4.1.1.2",
        "2.25.20230405.5552345678",
        "software 4.7.12",
        "TR 2000 TE 100-200",
        "matrix 512x512x300",
        "Window 40/400",
        "b=0/500/1000",
        "13/45/2023",
        "99999999",
        "W/O CONTRAST 3.0 x 1.5",
        "Subject 1 of 3",
        "may repeat 2 x",
    ],
)
def test_ordinary_protocol_text_is_quiet(text: str) -> None:
    hits = found(text)
    if text == "99999999":  # not a date; still an unexplained long number
        assert hits == {(REVIEW, "text-id")}
    else:
        assert hits == set()


def test_false_positives_on_protocol_names() -> None:
    """175 names written for this test, not collected from patients. See docs/evidence."""
    path = Path(__file__).parent / "data" / "protocol_names.txt"
    names = path.read_text("utf-8").splitlines()
    assert len(names) == 175
    flagged = {name: found(name) for name in names if found(name)}
    # Three numbers with slashes can be a date; only a person can tell.
    assert flagged == {
        "Slice 12/14/16 only": {(REVIEW, "text-date")},
        "9/10/11 mm coil": {(REVIEW, "text-date")},
    }


def test_false_positives_on_names_the_detectors_were_not_tuned_on() -> None:
    """Written before the detectors ran on them, and left unfixed to keep the number honest."""
    path = Path(__file__).parent / "data" / "protocol_names_2.txt"
    names = path.read_text("utf-8").splitlines()
    assert len(names) == 103
    assert {name: found(name) for name in names if found(name)} == {
        "Operator: tech": {(REVIEW, "text-name")},
        "Loc 10-20-30": {(REVIEW, "text-date")},
        "Dr. recon 2": {(FAIL, "text-name")},
    }


@pytest.mark.parametrize(
    "value",
    ["SUBJ-001", "ANON^PATIENT", "anonymous", "Removed", "0000", "Site 3 Subject 12", "XXX"],
)
def test_placeholders(value: str) -> None:
    assert detect.is_placeholder(value)
    assert detect.person_shape(value) == 0


@pytest.mark.parametrize(
    ("value", "parts"),
    [
        ("Quillfeather^Marta", 2),
        ("O'Neil-Smith^J", 1),
        ("PATIENT^SMITH", 1),
        ("SMITH^JOHN^^DR", 2),
        ("\u5c71\u7530^\u592a\u90ce", 2),
        ("9f86d081884c7d65", 0),
        ("P00123", 0),
    ],
)
def test_person_shape(value: str, parts: int) -> None:
    assert detect.person_shape(value) == parts


@pytest.mark.parametrize("value", ["Patient 48210937", "SMITH-001", "48210937", "MR123456"])
def test_record_numbers_are_not_placeholders(value: str) -> None:
    assert not detect.is_placeholder(value)


def test_dummy_dates() -> None:
    assert detect.is_dummy_date("19000101")
    assert detect.is_dummy_date("00010101120000.00")
    assert not detect.is_dummy_date("20230405")
    assert not detect.is_dummy_date("nonsense")


@pytest.mark.parametrize(
    ("text", "severity"),
    [
        ("marta QUILLFEATHER", FAIL),
        ("QuillfeatherMarta.dcm", FAIL),
        ("x_quillfeather_1", FAIL),
        ("for Marta", REVIEW),
        ("Quillfeathers", None),
        ("smartart", None),
    ],
)
def test_name_matching(text: str, severity: str | None) -> None:
    terms = Terms()
    terms.add_name("Quillfeather^Marta", "r", "o")
    hits = list(terms.find(text))
    assert [h.severity for h in hits] == ([severity] if severity else [])


def test_name_matching_ignores_accents_and_word_order() -> None:
    terms = Terms()
    terms.add_name("Jos\u00e9 N\u00fa\u00f1ez", "r", "o")
    assert next(iter(terms.find("report for NUNEZ"))).severity == FAIL


def test_family_name_that_is_an_anatomy_word_is_only_reviewed() -> None:
    terms = Terms()
    terms.add_name("Hand^Peter", "r", "o")
    assert [h.severity for h in terms.find("left hand")] == [REVIEW]
    assert [h.severity for h in terms.find("Hand, Peter")] == [FAIL]


def test_id_matching_ignores_leading_zeros_and_respects_boundaries() -> None:
    terms = Terms()
    terms.add_id("0048210", "r", "o")
    assert len(list(terms.find("no 48210."))) == 1
    assert not list(terms.find("148210"))
    assert not list(terms.find("482109"))


def test_known_file(tmp_path: Path) -> None:
    path = tmp_path / "known.csv"
    path.write_text("kind,value\nuid,1.2.3\ndate,1961-09-23\nname,Smith^Jo\nid,A-1234\n", "utf-8")
    terms = load_known(path)
    assert terms.uids == {"1.2.3"}
    assert len(terms.dates) == 1
    assert list(terms.find("a1234"))


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("name,id\nx,y\n", "columns kind,value"),
        ("kind,value\n", "no rows"),
        ("kind,value\nid,12\n", "line 2: ids need 4"),
        ("kind,value\nid,SECRET99\ndate,SECRET\n", "line 3: write dates"),
        ("kind,value\nuid,SECRET\n", "line 2: not a UID"),
        ("kind,value\nmrn,SECRET\n", "line 2: kind must be"),
        ("kind,value\nname,Q\n", "line 2: no usable name"),
        ("kind,value\nid,\n", "line 2: empty value"),
    ],
)
def test_known_file_errors_name_the_line_not_the_value(
    tmp_path: Path, content: str, expected: str
) -> None:
    path = tmp_path / "known.csv"
    path.write_text(content, "utf-8")
    with pytest.raises(KnownFileError) as error:
        load_known(path)
    assert expected in str(error.value)
    assert "SECRET" not in str(error.value)


def test_masks() -> None:
    assert detect.mask("Smith") == "\u2022\u2022\u2022 (5 characters)"
    assert detect.mask("Q") == "\u2022\u2022\u2022 (1 character)"
    paths = ["a/Smith/1.dcm", "a/Smith/2.dcm", "b/Smith/1.dcm", "top.dcm"]
    assert detect.path_labels(paths) == [
        "folder-1/folder-2/file-1",
        "folder-1/folder-2/file-2",
        "folder-3/folder-4/file-3",
        "file-4",
    ]


@pytest.mark.parametrize("path", ["Ray_Case.dcm", "Pat Head 1961/IM1.dcm", "Case^Pat", "x/Li.dcm"])
def test_paths_with_possible_names_are_counted(path: str) -> None:
    assert detect.has_unknown_word(path)
    assert not detect.has_unknown_word("SUBJ-001/study_2/IM0001.dcm")
