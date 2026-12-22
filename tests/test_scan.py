"""Scans of real files written to disk; the planted identifiers are the known answers."""

import hashlib
import random
from pathlib import Path

import pydicom
import pytest
from conftest import ScanOne
from pydicom.datadict import dictionary_VR, keyword_for_tag
from pydicom.dataelem import RawDataElement
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import (
    UID,
    ImplicitVRLittleEndian,
    MediaStorageDirectoryStorage,
    RLELossless,
    SecondaryCaptureImageStorage,
    UltrasoundImageStorage,
)

from dicom_residue import demo
from dicom_residue.demo import clean_file
from dicom_residue.detect import FAIL, REVIEW, Terms, load_known
from dicom_residue.scan import Result, scan
from dicom_residue.table import RULES


@pytest.fixture(scope="module")
def leaky(tmp_path_factory: pytest.TempPathFactory) -> Result:
    root = tmp_path_factory.mktemp("leaky")
    demo.write_leaky(root / "export")
    (root / "known.csv").write_text(demo.KNOWN_CSV, "utf-8")
    return scan(root / "export", known=load_known(root / "known.csv"))


NESTED = "OriginalAttributesSequence[1].ModifiedAttributesSequence[1]."


@pytest.mark.parametrize(
    ("file", "where", "rule", "severity"),
    [
        ("SUBJ-001/IM0003.dcm", "StudyDescription", "annex-e", FAIL),
        ("SUBJ-001/IM0003.dcm", "StudyDescription", "text-name", FAIL),
        ("SUBJ-001/IM0004.dcm", "ImageComments", "text-date", FAIL),
        ("SUBJ-001/IM0004.dcm", "ImageComments", "text-phone", FAIL),
        ("SUBJ-001/IM0006.dcm", "ReferringPhysicianName", "annex-e", FAIL),
        ("SUBJ-001/IM0006.dcm", "DerivationDescription", "surviving-name", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientName", "annex-e", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientName", "known-identifier", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientName", "inconsistent", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientID", "known-identifier", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientID", "inconsistent", FAIL),
        ("SUBJ-001/IM0007.dcm", "PatientBirthDate", "known-identifier", FAIL),
        ("SUBJ-001/IM0007.dcm", "StudyDate", "annex-e", REVIEW),
        ("SUBJ-001/IM0009.dcm", "file meta: MediaStorageSOPInstanceUID", "stale-uid", FAIL),
        ("SUBJ-001/IM0009.dcm", "file meta: SourceApplicationEntityTitle", "file-meta", REVIEW),
        ("SUBJ-002/IM0001.dcm", "(0029,1010)", "private", FAIL),
        ("SUBJ-002/IM0002.dcm", "(0029,1010)", "known-identifier", FAIL),
        ("SUBJ-002/IM0003.dcm", "(0029,1011)", "known-identifier", FAIL),
        ("Quillfeather_Marta/IM0005.dcm", "file path", "known-identifier", FAIL),
        ("Quillfeather_Marta/IM0005.dcm", NESTED + "PatientName", "known-identifier", FAIL),
        ("Quillfeather_Marta/IM0005.dcm", NESTED + "PatientID", "known-identifier", FAIL),
        (
            "Quillfeather_Marta/IM0006.dcm",
            "ReferencedImageSequence[1].ReferencedSOPInstanceUID",
            "known-identifier",
            FAIL,
        ),
        ("SUBJ-003/IM0001.dcm", "StudyInstanceUID", "known-identifier", FAIL),
        ("SUBJ-003/IM0001.dcm", "PixelData", "burned-in-risk", REVIEW),
        ("SUBJ-003/IM0002.dcm", "file", "not-checked", REVIEW),
        ("export_log.txt", "file", "not-checked", REVIEW),
    ],
)
def test_every_planted_item_is_found(
    leaky: Result, file: str, where: str, rule: str, severity: str
) -> None:
    index = next(i for i, f in enumerate(leaky.files) if f.path == file)
    matches = {(f.file, f.where, f.rule, f.severity) for f in leaky.findings}
    assert (index, where, rule, severity) in matches


def test_untouched_files_of_the_leaky_export_stay_quiet(leaky: Result) -> None:
    quiet = {"SUBJ-001/IM0001.dcm", "SUBJ-001/IM0002.dcm", "SUBJ-001/IM0012.dcm"}
    flagged = {leaky.files[f.file].path for f in leaky.findings if f.file is not None}
    assert not quiet & flagged


def test_clean_corpus_has_no_findings(tmp_path: Path) -> None:
    demo.write_clean(tmp_path)
    result = scan(tmp_path)
    assert result.findings == []
    assert (len(result.files), result.exit_code) == (26, 0)
    assert result.elements > 1000


def test_scan_changes_no_file(tmp_path: Path) -> None:
    demo.write_leaky(tmp_path)

    def state() -> dict[str, tuple[str, int]]:
        return {
            str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in tmp_path.rglob("*")
            if p.is_file()
        }

    before = state()
    scan(tmp_path)
    assert state() == before


# ------------------------------------------------------------------ the Annex E table

SAMPLES = {
    "PN": "Quillfeather^Marta", "DA": "20230405", "DT": "20230405101500", "TM": "101500",
    "AS": "061Y", "DS": "71.5", "IS": "7", "CS": "RETIRED", "UI": "1.2.3.4.5", "US": 7, "UL": 7,
    "SS": 7, "FL": 7.5, "FD": 7.5, "UR": "https://example.org/7", "OB": b"\1\2", "OW": b"\1\2",
    "UN": b"\1\2", "AE": "WARD_THREE",
}  # fmt: skip


def test_every_table_attribute_is_reported_when_it_survives(scan_one: ScanOne) -> None:
    """Fill in every attribute of Table E.1-1 at once and expect a finding for each."""
    ds = clean_file(1, 1, 1)
    expected: dict[str, str] = {}
    for key, rule in RULES.items():
        if "x" in key or key == "private" or key[:4] in ("0000", "0002", "0004"):
            continue
        tag = int(key, 16)
        try:
            vr = dictionary_VR(tag).split(" ")[0]
        except KeyError:
            continue
        if vr == "SQ":
            ds.add_new(tag, vr, [Dataset()])
            dummy_allowed = rule.basic != "X"
        else:
            ds.add_new(tag, vr, SAMPLES.get(vr, "Ward three"))
            # Only --known can tell a replaced UID from an original one.
            dummy_allowed = rule.basic == "U" or (vr == "UI" and rule.basic != "X")
        if not dummy_allowed:
            expected[keyword_for_tag(tag)] = FAIL if rule.basic == "X" or vr == "PN" else REVIEW
    ds.file_meta.MediaStorageSOPInstanceUID = UID(str(ds.SOPInstanceUID))
    found = {f.where: f.severity for f in scan_one(ds) if f.rule == "annex-e"}
    assert len(expected) > 450
    assert found == expected


def test_overlays_curves_and_group_four(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0x60023000, "OW", b"\1\2")
    ds.add_new(0x50043000, "OW", b"\1\2")
    ds.add_new(0x00041500, "CS", "IMAGES")
    found = {(f.where, f.rule) for f in scan_one(ds) if f.severity == FAIL}
    assert ("OverlayData", "annex-e") in found
    assert ("CurveData", "annex-e") in found
    assert ("ReferencedFileID", "annex-e") in found


def test_empty_attributes_hold_no_residue(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.PatientAddress = ds.StudyDescription = ""
    ds.OtherPatientIDsSequence = []
    assert scan_one(ds) == []


def test_dummies_of_another_tool_are_not_residue(scan_one: ScanOne) -> None:
    """The replacement values that dicom-anonymizer 2.1.0 writes."""
    ds = clean_file(1, 1, 1)
    ds.AdmittingDate = ds.ContentDate = "00010101"
    ds.AcquisitionDateTime = "00010101010101.000000+0000"
    ds.InstitutionName = ds.PatientComments = "ANONYMIZED"
    ds.SelectorURValue, ds.SelectorASValue = "http://anonymized.invalid", "000Y"
    ds.EncapsulatedDocument = b"Anonymized"
    assert scan_one(ds) == []
    ds.PatientComments = "Patient 48210937"
    ds.PatientWeight = "71"
    assert {f.where for f in scan_one(ds)} == {"PatientComments", "PatientWeight"}


def test_body_part_code_is_not_a_patient_called_hand(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.BodyPartExamined = "HAND"
    terms = known(value="Hand^Petra")
    assert scan_one(ds, known=terms) == []
    ds.BodyPartExamined = "HAND PETRA"
    assert [f.rule for f in scan_one(ds, known=terms)] == ["known-identifier"]


def test_options_silence_the_rule_but_not_the_detectors(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyDescription = "CT chest abdomen pelvis - 55F Dr. Smith"
    assert {f.rule for f in scan_one(ds)} == {"annex-e", "text-name"}
    assert {f.rule for f in scan_one(ds, "clean-descriptors")} == {"text-name"}
    ds.StudyDescription = "CT chest abdomen pelvis"
    assert scan_one(ds, "clean-descriptors") == []


def test_date_options(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyDate, ds.StudyTime = "20230405", "101500"
    ds.DateOfSecondaryCapture = "20230405"
    assert {f.severity for f in scan_one(ds)} == {REVIEW, FAIL}
    assert scan_one(ds, "retain-full-dates") == []
    assert scan_one(ds, "retain-modified-dates") == []


def test_safe_private_option(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    block = ds.private_block(0x0019, "GEMS_ACQU_01", create=True)
    block.add_new(0x23, "DS", "13.75")
    block.add_new(0x01, "LO", "unlisted")
    assert [f.where for f in scan_one(ds)] == ["(0019,1001)", "(0019,1023)"]
    assert [f.where for f in scan_one(ds, "retain-safe-private")] == ["(0019,1001)"]


# ------------------------------------------------------------------ places that are easy to miss


def known(kind: str = "name", value: str = "Quillfeather^Marta") -> Terms:
    terms = Terms()
    if kind == "name":
        terms.add_name(value, "known-identifier", "o")
    else:
        terms.add_id(value, "known-identifier", "o")
    return terms


@pytest.mark.parametrize("encoding", ["ascii", "utf-16-le", "utf-8"])
def test_names_inside_private_binary(scan_one: ScanOne, encoding: str) -> None:
    ds = clean_file(1, 1, 1)
    block = ds.private_block(0x0029, "VENDOR", create=True)
    block.add_new(0x01, "OB", b"\xff\xfe\x01\0" + "Quillfeather".encode(encoding) + b"\x02\0")
    assert "known-identifier" in {f.rule for f in scan_one(ds, known=known())}


def test_patterns_inside_mixed_binary(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    data = b"\x01\x00\x02read by Dr. Smith\n2023-04-05\x00\x02tel 555-234-5678\x07"
    ds.private_block(0x0029, "VENDOR", create=True).add_new(0x01, "OB", data)
    found = {f.rule for f in scan_one(ds)}
    assert found == {"private", "text-name", "text-date", "text-phone"}


@pytest.mark.parametrize("seed", range(3))
def test_random_bytes_do_not_look_like_people(scan_one: ScanOne, seed: int) -> None:
    ds = clean_file(1, 1, 1)
    noise = random.Random(seed).randbytes(4_000_000)  # noqa: S311
    ds.private_block(0x0029, "VENDOR", create=True).add_new(0x01, "OB", noise)
    assert [f.rule for f in scan_one(ds, known=known(value="Lee^Kim"))] == ["private"]


def test_private_sequence_in_implicit_vr(scan_one: ScanOne) -> None:
    """Implicit VR hides the type of a private sequence, so it arrives as raw bytes."""
    ds = clean_file(1, 1, 1)
    ds.file_meta.TransferSyntaxUID = ImplicitVRLittleEndian
    item = Dataset()
    item.PatientName = "Quillfeather^Marta"
    ds.private_block(0x0029, "VENDOR", create=True).add_new(0x01, "SQ", [item])
    assert "known-identifier" in {f.rule for f in scan_one(ds, known=known())}


def test_preamble_is_searched(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.preamble = b"Quillfeather Marta".ljust(128, b"\0")
    found = scan_one(ds, known=known())
    assert [(f.where, f.rule) for f in found] == [("128-byte preamble", "known-identifier")]


def test_original_uid_in_a_file_name(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    assert scan_one(ds, name=f"{ds.StudyInstanceUID}/CT_{ds.SOPInstanceUID}.dcm") == []
    found = scan_one(ds, name="CT_1.2.826.0.1.99999.5.2.dcm")
    assert [(f.rule, f.where, f.value) for f in found] == [
        ("stale-uid", "file path", "1.2.826.0.1.99999.5.2")
    ]


def test_elements_after_pixel_data_are_checked(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.add_new(0xFFFAFFFA, "SQ", [Dataset()])
    assert [f.where for f in scan_one(ds)] == ["DigitalSignaturesSequence"]


def test_name_found_in_one_file_is_searched_in_the_whole_study(tmp_path: Path) -> None:
    first, second = clean_file(1, 1, 1), clean_file(1, 1, 2)
    first.DerivationCodeSequence = [demo._code("1", "99X", "for Oduya")]
    second.OperatorsName = "Oduya^Tobias"
    other_study = clean_file(1, 2, 3)
    other_study.DerivationCodeSequence = [demo._code("1", "99X", "for Oduya")]
    for number, ds in enumerate((first, second, other_study), 1):
        demo.save(ds, tmp_path / f"{number}.dcm")
    found = [(f.file, f.rule) for f in scan(tmp_path).findings]
    assert (0, "surviving-name") in found
    assert not [f for f in found if f[0] == 2]


def test_dicomdir_records_are_checked(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = MediaStorageDirectoryStorage
    ds.file_meta.MediaStorageSOPInstanceUID = UID("2.25.9")
    ds.file_meta.TransferSyntaxUID = UID("1.2.840.10008.1.2.1")
    ds.SOPInstanceUID = "2.25.9"
    del ds.PixelData
    record = Dataset()
    record.DirectoryRecordType = "PATIENT"
    record.PatientName = "Quillfeather^Marta"
    ds.DirectoryRecordSequence = [record]
    demo.save(ds, tmp_path / "DICOMDIR")
    assert [f.where for f in scan(tmp_path).findings] == ["DirectoryRecordSequence[1].PatientName"]


# ------------------------------------------------------------------ consistency and risk flags


def test_inconsistent_date_shift(tmp_path: Path) -> None:
    for instance, day in enumerate(("20230405", "20230405", "20230512"), 1):
        ds = clean_file(1, 1, instance)
        ds.StudyDate = ds.AcquisitionDate = day
        demo.save(ds, tmp_path / f"{instance}.dcm")
    found = scan(tmp_path, frozenset({"retain-modified-dates"})).findings
    assert [(f.file, f.where, f.rule) for f in found] == [(2, "StudyDate", "inconsistent")]


def test_partly_shifted_file(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyDate, ds.AcquisitionDate = "20230405", "20210101"
    ds.AcquisitionDateTime = "20230405120000"
    found = scan_one(ds, "retain-modified-dates")
    assert {f.where for f in found} == {"AcquisitionDate", "AcquisitionDateTime"}


def test_study_across_midnight_is_consistent(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    ds.StudyDate, ds.AcquisitionDate = "20230405", "20230406"
    ds.ContentDate = "20230801"  # a derived object made months later
    assert scan_one(ds, "retain-modified-dates") == []


def test_one_frame_of_reference_two_patients(tmp_path: Path) -> None:
    for patient in (1, 2):
        ds = clean_file(patient, 1, 1)
        ds.FrameOfReferenceUID = "2.25.5"
        demo.save(ds, tmp_path / f"{patient}.dcm")
    assert {f.rule for f in scan(tmp_path).findings} == {"inconsistent"}


@pytest.mark.parametrize(
    ("sop_class", "declared", "flagged"),
    [
        (UltrasoundImageStorage, "", True),
        (UltrasoundImageStorage, "NO", False),
        (SecondaryCaptureImageStorage, "", True),
        ("1.2.840.10008.5.1.4.1.1.2", "", False),
        ("1.2.840.10008.5.1.4.1.1.2", "YES", True),
    ],
)
def test_burned_in_risk(scan_one: ScanOne, sop_class: str, declared: str, flagged: bool) -> None:
    ds = clean_file(1, 1, 1, sop_class)
    ds.BurnedInAnnotation = declared
    assert ("burned-in-risk" in {f.rule for f in scan_one(ds)}) == flagged


def test_missing_declaration(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    del ds.PatientIdentityRemoved, ds.DeidentificationMethod
    assert [f.rule for f in scan_one(ds)] == ["not-declared", "not-declared"]


# ------------------------------------------------------------------ hostile and broken input


def test_a_file_cut_at_any_point_never_passes(tmp_path: Path) -> None:
    whole = tmp_path / "whole.dcm"
    demo.save(clean_file(1, 1, 1), whole)
    data = whole.read_bytes()
    ds = pydicom.dcmread(whole)
    # A file cut exactly between two elements is a valid, shorter DICOM file.
    boundaries = {len(data)}
    for tag in ds.keys():  # noqa: SIM118
        raw = ds.get_item(tag)
        if isinstance(raw, RawDataElement):
            boundaries.add(raw.value_tell + raw.length)
    whole.unlink()
    cuts = [cut for cut in range(0, len(data), 7) if cut not in boundaries]
    for cut in cuts:
        (tmp_path / f"cut{cut:05d}.dcm").write_bytes(data[:cut])
    result = scan(tmp_path)
    assert len(result.files) == len(cuts) > 100
    assert {f.file for f in result.findings} == set(range(len(cuts)))


def test_a_damaged_file_is_checked_as_far_as_it_can_be_read(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    del ds.StudyInstanceUID
    ds.PatientName = "Quillfeather^Marta"
    path = tmp_path / "1.dcm"
    demo.save(ds, path)
    path.write_bytes(path.read_bytes()[:-9])
    assert {(f.where, f.severity) for f in scan(tmp_path).findings} == {
        ("file", REVIEW),
        ("PatientName", FAIL),
    }


@pytest.mark.parametrize("complete", [True, False])
def test_compressed_pixel_data_must_be_closed(tmp_path: Path, complete: bool) -> None:
    ds = clean_file(1, 1, 1)
    ds.file_meta.TransferSyntaxUID = RLELossless
    ds.PixelData = encapsulate([b"\1\2" * 40])
    ds["PixelData"].is_undefined_length = True
    demo.save(ds, tmp_path / "1.dcm")
    if not complete:
        data = (tmp_path / "1.dcm").read_bytes()
        (tmp_path / "1.dcm").write_bytes(data[:-8])
    assert (scan(tmp_path).findings == []) == complete


def test_undefined_length_sequence_at_the_end(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    del ds.PixelData
    item = Dataset()
    item.CodeMeaning = "Hand"
    ds.add_new(0x7FDF0011, "SQ", [])  # keeps the data set order; empty, so no finding
    ds.add_new(0x52009229, "SQ", [item])
    ds["SharedFunctionalGroupsSequence"].is_undefined_length = True
    assert scan_one(ds) == []


def test_random_damage_is_not_fatal(tmp_path: Path) -> None:
    whole = tmp_path / "whole.dcm"
    demo.save(clean_file(1, 1, 1), whole)
    data = whole.read_bytes()
    for seed in range(150):
        damaged = bytearray(data)
        digest = hashlib.sha256(str(seed).encode()).digest()
        for i in range(0, 12, 3):
            position = 132 + int.from_bytes(digest[i : i + 2], "big") % (len(data) - 132)
            damaged[position] = digest[i + 2]
        (tmp_path / f"{seed}.dcm").write_bytes(damaged)
    assert len(scan(tmp_path).files) == 151


def test_deep_nesting_is_reported(scan_one: ScanOne) -> None:
    ds = clean_file(1, 1, 1)
    inner = Dataset()
    inner.PatientName = "Quillfeather^Marta"
    for _ in range(40):
        outer = Dataset()
        outer.DerivationCodeSequence = [inner]
        inner = outer
    ds.DerivationCodeSequence = [inner]
    assert {f.rule for f in scan_one(ds)} & {"too-deep", "not-checked"}


def test_large_value_is_reported_and_counted(tmp_path: Path) -> None:
    ds = clean_file(1, 1, 1)
    ds.private_block(0x0029, "VENDOR", create=True).add_new(0x01, "OB", bytes(9 * 1024 * 1024))
    demo.save(ds, tmp_path / "1.dcm")
    result = scan(tmp_path)
    assert [f.rule for f in result.findings] == ["private"]
    assert result.unverified["values over 8 MB, contents not searched"] == 1
