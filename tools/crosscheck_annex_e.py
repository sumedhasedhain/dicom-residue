"""Compare annex_e.json with NEMA's separately rendered HTML page of the same table.

curl -O https://dicom.nema.org/medical/dicom/current/output/chtml/part15/chapter_E.html
python tools/crosscheck_annex_e.py chapter_E.html

The JSON is parsed from the DocBook XML with an XML parser; this reads the HTML with regular
expressions, so a mistake in one path does not hide in the other.
"""

import html
import json
import re
import sys
from pathlib import Path

from build_annex_e import OPTIONS, OUT


def main() -> None:
    page = Path(sys.argv[1]).read_text(encoding="utf-8")
    bodies = re.findall(r"<tbody.*?</tbody>", page, re.S)
    body = max(bodies, key=lambda b: len(re.findall(r"\([0-9A-F]{4},[0-9A-F]{4}\)", b)))
    seen = []
    for row in re.findall(r"<tr.*?</tr>", body, re.S):
        cells = [
            " ".join(html.unescape(re.sub(r"<[^>]+>", "", c)).replace("\u200b", "").split())
            for c in re.findall(r"<td.*?</td>", row, re.S)
        ]
        tag = "private" if "odd" in cells[1] else re.sub(r"[(),]", "", cells[1])
        codes = {o: c for o, c in zip(OPTIONS.values(), cells[5:], strict=True) if c}
        seen.append([tag, cells[0], cells[4], codes])
    ours = json.loads(OUT.read_text(encoding="utf-8"))["rules"]
    differences = [pair for pair in zip(seen, ours, strict=True) if pair[0] != pair[1]]
    print(f"{len(seen)} HTML rows, {len(ours)} JSON rules, {len(differences)} differences")
    for difference in differences[:10]:
        print(difference)
    sys.exit(bool(differences))


if __name__ == "__main__":
    main()
