"""Write a synthetic DICOM export with planted identifiers, or a clean one.

    python -m dicom_residue.demo leaky demo/leaky
    python -m dicom_residue.demo clean demo/clean

Every name, number, date and pixel is invented. No patient data is involved.
"""

import argparse
import sys
from pathlib import Path

from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import (
    UID,
    CTImageStorage,
    ExplicitVRLittleEndian,
    SecondaryCaptureImageStorage,
    UltrasoundImageStorage,
)

ROOT = "2.25.7"  # invented UIDs below the UUID-derived root
MRN = "48210937"
ORIGINAL_STUDY = "1.2.826.0.1.99999.5.20230405.1"
ORIGINAL_SOP = "1.2.826.0.1.99999.5.20230405.1.2.77"

KNOWN_CSV = f"""kind,value
name,Quillfeather^Marta
id,{MRN}
date,1961-09-23
uid,{ORIGINAL_STUDY}
uid,{ORIGINAL_SOP}
"""


def clean_file(
    patient: int, study: int, instance: int, sop_class: str = CTImageStorage
) -> FileDataset:
    """One file as a careful Basic Profile de-identifier would leave it."""
    stem = f"{ROOT}.{patient}.{study}"
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = UID(sop_class)
    meta.MediaStorageSOPInstanceUID = UID(f"{stem}.1.{instance}")
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SpecificCharacterSet = "ISO_IR 192"
    ds.SOPClassUID, ds.SOPInstanceUID = sop_class, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = f"{stem}.100", f"{stem}.200"
    ds.FrameOfReferenceUID = f"{stem}.300"
    ds.PatientName = ds.PatientID = f"SUBJ-{patient:03d}"
    ds.PatientBirthDate = ds.PatientSex = ds.AccessionNumber = ds.StudyID = ""
    ds.StudyDate = ds.StudyTime = ds.ReferringPhysicianName = ""
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = "Synthetic Basic Profile de-identifier"
    ds.LongitudinalTemporalInformationModified = "REMOVED"
    ds.Modality = "US" if sop_class == UltrasoundImageStorage else "CT"
    ds.Manufacturer = "Example Imaging"
    ds.SeriesNumber, ds.InstanceNumber = 1, instance
    ds.Rows = ds.Columns = 8
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit, ds.PixelRepresentation = 7, 0
    ds.PixelData = bytes(range(64))
    return ds


def save(ds: FileDataset, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # enforce_file_format would repair the stale file meta that write_leaky plants.
    ds.save_as(path, enforce_file_format=False)


def write_clean(root: Path) -> None:
    """Correctly de-identified files, filled with values that tempt a naive detector."""
    for patient in (1, 2, 3):
        for study in (1, 2):
            for instance in range(1, 5):
                ds = clean_file(patient, study, instance)
                # Attributes outside Table E.1-1 that may stay, with awkward content.
                ds.SoftwareVersions = ["syngo CT 20230405", "VB20A_12345678"]
                ds.ConvolutionKernel = "Hr40f\\3"
                ds.BodyPartExamined = "HAND"
                ds.ScanOptions = "HELICAL_CT"
                ds.ImageType = ["DERIVED", "SECONDARY", "AXIAL"]
                ds.SliceThickness, ds.KVP = "0.625", "120"
                ds.WindowCenterWidthExplanation = ["Soft tissue", "Long bone 1200-3500"]
                ds.LossyImageCompressionMethod = "ISO_10918_1"
                ds.ImplantName = "Plate 555-20-10"
                ds.DerivationCodeSequence = [_code("113076", "DCM", "Segmentation")]
                ds.AnatomicRegionSequence = [_code("85562004", "SCT", "Hand")]
                ds.PatientOrientationCodeSequence = [_code("102538003", "SCT", "recumbent")]
                # Dummies that Z and D allow.
                ds.ContentDate, ds.ContentTime = "19000101", "000000"
                ds.ContentCreatorName = "Anonymous"
                ds.file_meta.SourceApplicationEntityTitle = "DEIDENT"
                save(ds, root / f"SUBJ-{patient:03d}" / f"study_{study}" / f"IM{instance:04d}.dcm")
    for instance in (1, 2):
        ds = clean_file(4, 1, instance, UltrasoundImageStorage)
        ds.BurnedInAnnotation = "NO"
        save(ds, root / "SUBJ-004" / f"{ds.SOPInstanceUID}.dcm")


def _code(value: str, scheme: str, meaning: str) -> Dataset:
    item = Dataset()
    item.CodeValue, item.CodingSchemeDesignator, item.CodeMeaning = value, scheme, meaning
    return item


def write_leaky(root: Path) -> None:
    """An export where a de-identifier did most of its work and missed the usual places."""
    for instance in range(1, 13):  # a mostly clean series
        ds = clean_file(1, 1, instance)
        if instance in (3, 4):  # free text
            ds.StudyDescription = "CT chest abdomen pelvis - 55F Dr. Smith"
            ds.ImageComments = "Compare 04/05/2023, call 555-234-5678"
        if instance == 6:  # the referring physician survived, and is named in a note
            ds.ReferringPhysicianName = "Oduya^Tobias"
            ds.DerivationDescription = "Reformatted for Oduya"
        if instance == 7:  # one file kept the original header values
            ds.PatientName, ds.PatientID = "Quillfeather^Marta", MRN
            ds.PatientBirthDate, ds.StudyDate = "19610923", "20230405"
        if instance == 9:  # stale file meta information
            ds.file_meta.MediaStorageSOPInstanceUID = UID(ORIGINAL_SOP)
            ds.file_meta.SourceApplicationEntityTitle = "CT_WARD3"
        save(ds, root / "SUBJ-001" / f"IM{instance:04d}.dcm")
    for instance in range(1, 7):  # vendor private blocks and nested sequences
        ds = clean_file(2, 1, instance)
        if instance <= 3:
            block = ds.private_block(0x0029, "EXAMPLE CSA HEADER", create=True)
            block.add_new(0x10, "OB", b"\x01\x00<Patient>Quillfeather^Marta</Patient>\x00\x00")
            block.add_new(0x11, "LO", f"MRN {MRN}")
        if instance == 5:
            attributes = Dataset()
            attributes.PatientName, attributes.PatientID = "Quillfeather^Marta", MRN
            original = Dataset()
            original.ModifiedAttributesSequence = [attributes]
            ds.OriginalAttributesSequence = [original]
        if instance == 6:
            reference = Dataset()
            reference.ReferencedSOPClassUID = CTImageStorage
            reference.ReferencedSOPInstanceUID = ORIGINAL_SOP
            ds.ReferencedImageSequence = [reference]
        folder = "Quillfeather_Marta" if instance > 4 else "SUBJ-002"
        save(ds, root / folder / f"IM{instance:04d}.dcm")
    capture = clean_file(3, 1, 1, SecondaryCaptureImageStorage)
    capture.StudyInstanceUID = ORIGINAL_STUDY
    capture.Modality = "OT"
    save(capture, root / "SUBJ-003" / "IM0001.dcm")
    damaged = root / "SUBJ-003" / "IM0002.dcm"
    save(clean_file(3, 2, 2), damaged)
    damaged.write_bytes(damaged.read_bytes()[:-40])
    (root / "export_log.txt").write_text(
        "Synthetic log line, not a DICOM file.\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dicom_residue.demo", description=__doc__)
    parser.add_argument("kind", choices=("leaky", "clean"))
    parser.add_argument("folder", type=Path, help="a folder that does not exist yet")
    args = parser.parse_args()
    if args.folder.exists():
        print(f"error: {args.folder} already exists; choose a new folder", file=sys.stderr)
        return 2
    if args.kind == "clean":
        write_clean(args.folder)
    else:
        write_leaky(args.folder)
        known = args.folder.with_name(args.folder.name + "-known.csv")
        known.write_text(KNOWN_CSV, encoding="utf-8")
        print(f"Known original identifiers: {known}")
    print(f"Synthetic {args.kind} export: {args.folder}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
