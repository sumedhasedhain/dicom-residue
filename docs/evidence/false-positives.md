# False positives, measured

All data is synthetic. No patient file was used, so these numbers say nothing certain about your
export: real protocols, vendors and pseudonyms are more varied.

## 1. A clean corpus written for this project

`python -m dicom_residue.demo clean demo/clean`: 26 files, 1484 elements. They hold what tempts a
naive detector: SNOMED code values that look like record numbers, software versions with dates,
the body part HAND, dummy dates, the de-identifier's own title, pseudonyms repeated in paths, and ultrasound with Burned In
Annotation set to NO. **0 findings.** [Output](clean-export.txt). The test
`test_clean_corpus_has_no_findings` repeats this.

## 2. The output of somebody else's de-identifier

A corpus from the same author as the detector proves little, so the second one is the output of
[dicom-anonymizer](https://github.com/KitwareMedical/dicom-anonymizer) 2.1.0.
`tools/make_identified.py` writes 40 files in which nearly every attribute of Table E.1-1 holds an
invented identifier. Scanned as they are, they give 44780 fail and 11980 review with the list of originals.

| Table selected in dicom-anonymizer | Elements | Fail | Review |
| --- | --- | --- | --- |
| `dicomfields_2026c` | 14080 | 0 | 0 |
| `dicomfields_2023` (its default) | 15280 | 2270 | 410 |

The findings with the 2023 table are not false. They sit in 21 top-level attributes, such as
Issuer of Clinical Trial Protocol ID and ROI Creator Sequence, that still hold the original names
and numbers. None of the 21 is in the 2023 table of that tool, and all of them are in its 2026c table. This is a
reason to choose the newer table, not a defect of the anonymiser.

This corpus was not held out. Its first scan led to changes: the replacement values
`00010101`, `000Y`, `http://anonymized.invalid` and binary `Anonymized` are now accepted as
dummies, UIDs with action D are counted instead of reported, and a one-word name match in a code
string is ignored. The zero was measured after those changes.

To repeat it, install `dicom-anonymizer==2.1.0` in a separate environment:

```python
from pathlib import Path
from dicomanonymizer.simpledicomanonymizer import anonymize_dicom_file, initialize_actions

actions = initialize_actions("dicomfields_2026c")
for source in Path("out/identified").rglob("*.dcm"):
    target = Path("out/processed") / source.relative_to("out/identified")
    target.parent.mkdir(parents=True, exist_ok=True)
    anonymize_dicom_file(str(source), str(target), base_rules_gen=lambda: actions)
```

```
python tools/make_identified.py out/identified
python -m dicom_residue out/processed --known out/identified-known.csv
```

## 3. Protocol names

`tests/data/protocol_names.txt` has 175 series and study descriptions in the style of several
vendors, written from general knowledge before the detectors were run on them.

- First run: 9 flagged for review (5.1 %), 0 fail. Examples: "MR ENTEROGRAPHY" as a title and a name,
  "Operator: Auto", "T1rho_TSL_0/10/20/40/60" as a date.
- After fixing the 7 that a rule can tell apart: 2 for review (1.1 %), 0 fail. "Slice 12/14/16 only"
  and "9/10/11 mm coil" can be dates, and stay.

The second number is measured on the list that the fixes were made for. After the detectors were
extended to more date and number forms, "TE 14-28-42-56" was flagged too, and evenly spaced numbers
were exempted.

So a second list, `protocol_names_2.txt`, was written before the extended detectors ran on it: 103
names, partly German, French, Spanish and Italian. **3 flagged (2.9 %): 2 for review and 1 fail.**
"Operator: tech", "Loc 10-20-30" as a date, and "Dr. recon 2" as a titled name. These are left as they
are, so this is the better estimate. Two tests keep both results from getting worse.
