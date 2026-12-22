"""Rebuild src/dicom_residue/annex_e.json from the DocBook source of DICOM PS3.15.

    curl -O https://dicom.nema.org/medical/dicom/current/source/docbook/part15/part15.xml
    python tools/build_annex_e.py part15.xml 2026-12-22

Only tags, attribute names, action codes and private creator names are extracted; the
standard's prose is not copied. `current` moves when NEMA publishes a new edition, so the
edition string and the SHA-256 of the exact input are stored with the table.
"""

import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NS = "{http://docbook.org/ns/docbook}"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
URL = "https://dicom.nema.org/medical/dicom/current/source/docbook/part15/part15.xml"
OUT = Path(__file__).parents[1] / "src" / "dicom_residue" / "annex_e.json"

# Column heading in Table E.1-1 -> command line option that selects the column.
OPTIONS = {
    "Rtn. Safe Priv. Opt.": "retain-safe-private",
    "Rtn. UIDs Opt.": "retain-uids",
    "Rtn. Dev. Id. Opt.": "retain-device-identity",
    "Rtn. Inst. Id. Opt.": "retain-institution-identity",
    "Rtn. Pat. Chars. Opt.": "retain-patient-characteristics",
    "Rtn. Long. Full Dates Opt.": "retain-full-dates",
    "Rtn. Long. Modif. Dates Opt.": "retain-modified-dates",
    "Clean Desc. Opt.": "clean-descriptors",
    "Clean Struct. Cont. Opt.": "clean-structured-content",
    "Clean Graph. Opt.": "clean-graphics",
}


def text(node: ET.Element) -> str:
    return re.sub(r"\s+", " ", "".join(node.itertext()).replace("\u200b", "")).strip()


def table(root: ET.Element, xml_id: str) -> list[dict[str, str]]:
    node = next(t for t in root.iter(f"{NS}table") if t.get(XML_ID) == xml_id)
    rows = [[text(cell) for cell in row] for row in node.iter(f"{NS}tr")]
    return [dict(zip(rows[0], row, strict=True)) for row in rows[1:]]


def main() -> None:
    source, retrieved = Path(sys.argv[1]), sys.argv[2]
    raw = source.read_bytes()
    root = ET.fromstring(raw)  # noqa: S314 - developer tool, input is the published standard
    edition = re.search(r"\b20\d\d[a-z]\b", root.findtext(f"{NS}subtitle") or "")
    if edition is None:
        sys.exit("No edition found in the subtitle; is this the PS3.15 DocBook file?")

    rules = []
    for row in table(root, "table_E.1-1"):
        # "(0008,0050)" -> "00080050", "(50xx,xxxx)" -> "50xxxxxx", odd groups -> "private"
        tag = re.fullmatch(r"\(([0-9A-Fx]{4}),([0-9A-Fx]{4})\)", row["Tag"])
        if tag is None and "gggg is odd" not in row["Tag"]:
            sys.exit(f"Unrecognised tag {row['Tag']!r}")
        codes = {opt: row[column] for column, opt in OPTIONS.items() if row[column]}
        key = tag[1] + tag[2] if tag else "private"
        rules.append([key, row["Attribute Name"], row["Basic Prof."], codes])

    safe = []
    for row in table(root, "table_E.3.10-1"):
        tag = re.fullmatch(r"\(([0-9A-Fa-f]{4}),xx([0-9A-Fa-f]{2})\)", row["Data Element"])
        if tag is None:
            sys.exit(f"Unrecognised private tag {row['Data Element']!r}")
        safe.append([tag[1].upper(), tag[2].upper(), row["Private Creator"]])

    source_info = {
        "standard": "DICOM PS3.15, Annex E, Tables E.1-1 and E.3.10-1",
        "edition": edition[0],
        "url": URL,
        "retrieved": retrieved,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    lines = ",\n".join(json.dumps(r) for r in rules)
    safe_lines = ",\n".join(json.dumps(r) for r in safe)
    OUT.write_text(
        f'{{"source": {json.dumps(source_info)},\n"rules": [\n{lines}\n],\n'
        f'"safe_private": [\n{safe_lines}\n]}}\n',
        encoding="utf-8",
        newline="\n",
    )
    print(f"{OUT.name}: {len(rules)} rules, {len(safe)} safe private elements, {edition[0]}")


if __name__ == "__main__":
    main()
