"""Write a synthetic export that has NOT been de-identified, as input for somebody else's tool.

    python tools/make_identified.py out/identified          # also writes out/identified-known.csv
    dicom-anonymizer out/identified out/processed           # or any other de-identifier
    dicom-residue out/processed --known out/identified-known.csv

Each file fills in the attributes of Table E.1-1 that pydicom has a VR for, plus attributes that
may legitimately stay. All values are invented.
"""

import sys
from pathlib import Path

from pydicom.datadict import dictionary_VR
from pydicom.dataset import Dataset

from dicom_residue.demo import clean_file, save
from dicom_residue.table import RULES

PATIENTS = [
    ("Quillfeather^Marta", "48210937", "19610923"),
    ("Oduya^Tobias", "48210938", "19480112"),
    ("Hand^Petra", "48210939", "19770630"),
    ("Lindqvist-Moreau^Ana", "48210940", "20090217"),
]


def fill(ds: Dataset, name: str, mrn: str, birth: str, day: str, uid: str) -> None:
    samples = {
        "PN": name, "DA": day, "DT": day + "101500", "TM": "101500", "AS": "061Y", "DS": "71.5",
        "IS": "7", "CS": "WARD", "US": 7, "UL": 7, "SS": 7, "SL": 7, "FL": 7.5, "FD": 7.5,
        "UR": "https://example.org/" + mrn, "OB": mrn.encode(), "UN": mrn.encode(), "AE": "WARD_THREE",
    }  # fmt: skip
    for number, key in enumerate(RULES):
        if "x" in key or key == "private" or key[:4] in ("0000", "0002", "0004", "FFFA", "FFFC"):
            continue
        tag = int(key, 16)
        try:
            vr = dictionary_VR(tag).split(" ")[0]
        except KeyError:
            continue
        if vr == "OW":
            continue
        if vr == "SQ":
            item = Dataset()
            item.PatientName, item.PatientID = name, mrn
            item.ReferencedSOPInstanceUID = f"{uid}.{number}"
            ds.add_new(tag, vr, [item])
        elif vr == "UI":
            ds.add_new(tag, vr, f"{uid}.{number}")
        else:
            ds.add_new(tag, vr, samples.get(vr, f"{name.split('^')[0]} {mrn}"))
    ds.PatientName, ds.PatientID, ds.PatientBirthDate = name, mrn, birth
    ds.private_block(0x0029, "EXAMPLE CSA HEADER", create=True).add_new(0x10, "LO", name)
    ds.SoftwareVersions, ds.ConvolutionKernel = "syngo CT 20230405", ["Hr40f", "3"]
    ds.BodyPartExamined, ds.ImageType = "HAND", ["ORIGINAL", "PRIMARY", "AXIAL"]
    ds.SliceThickness, ds.KVP = "0.625", "120"
    ds.WindowCenterWidthExplanation = "Soft tissue"


def main() -> None:
    root = Path(sys.argv[1])
    rows = ["kind,value"]
    for patient, (name, mrn, birth) in enumerate(PATIENTS, 1):
        rows += [f"name,{name}", f"id,{mrn}", f"date,{birth}"]
        for study, day in enumerate(("20230405", "20231117"), 1):
            for instance in range(1, 6):
                ds = clean_file(patient, study, instance)
                uid = f"1.2.826.0.1.99999.{patient}.{study}"
                fill(ds, name, mrn, birth, day, f"{uid}.{instance}")
                ds.StudyInstanceUID, ds.SeriesInstanceUID = f"{uid}.100", f"{uid}.200"
                ds.FrameOfReferenceUID = f"{uid}.300"
                ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
                rows += [f"uid,{e.value}" for e in ds if e.VR == "UI" and e.tag != 0x00080016]
                save(ds, root / f"p{patient}" / f"s{study}" / f"IM{instance:04d}.dcm")
    root.with_name(root.name + "-known.csv").write_text("\n".join(dict.fromkeys(rows)), "utf-8")


if __name__ == "__main__":
    main()
