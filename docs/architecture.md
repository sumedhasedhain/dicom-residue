# How it works

```
folder -> survey every file -> check every file -> compare files -> text, JSON, HTML
          (names, dates)       (rules, patterns)
```

| Module | Job |
| --- | --- |
| `annex_e.json` | 657 attribute rules and 479 safe private elements, generated |
| `table.py` | Looks up a rule and applies the selected options |
| `detect.py` | Patterns, identifier matching, placeholders, masking. All heuristics |
| `scan.py` | Reads files, applies the rules, compares files |
| `report.py` | Terminal, JSON and HTML output |
| `cli.py` | Arguments and exit codes |
| `demo.py` | Synthetic exports, also used by the tests |

Every file is parsed twice, because a name in the last file of a study must be searched for in the
first. Pixel data is skipped on disk. A folder of 2000 files with 512 x 512 16-bit images took
2.9 s on the development machine; real files with more elements take longer.

## Rules from the standard

Source: DICOM PS3.15, edition **2026e**, Annex E, Tables E.1-1 and E.3.10-1, retrieved 2026-12-22 from
<https://dicom.nema.org/medical/dicom/current/source/docbook/part15/part15.xml>, SHA-256
`b748cd75a4d8dd3a637d8383a68f9f17ce18f13b3fa232a82a9b923afef7b0a7`. The `current` address moves with
each edition, and on that day no address with `2026e` in it existed yet, so the hash identifies the
text. `tools/build_annex_e.py` generates the JSON. `tools/crosscheck_annex_e.py` reads NEMA's HTML
rendering of the same table by other means; it reported 657 rows and 0 differences.

What the action codes mean for somebody who sees only the output:

| Code | The standard asks for | This tool reports |
| --- | --- | --- |
| X | removal | fail if a value is present. Empty attributes and recognised dummies hold no residue and are counted, not reported |
| Z, D and combinations such as X/Z/D | an empty or dummy value | fail if it looks like a person's name with two or more parts; review if it is not a recognised dummy |
| U | a replaced UID | fail if it is in the `--known` list; otherwise counted as undecided |
| K (option) | keep | counted; the content is still searched |
| C (option) | clean | counted; the content is still searched |

If two selected options disagree, C wins over K. An option overrides the Basic Profile (E.1.1).
Sequences are always walked, to 32 levels, whatever happens to the sequence itself.

Further rules, with their sources:

- Patient Identity Removed must be YES, and a method must be stated (PS3.15 E.1.1).
- Group 0004 is allowed only in a DICOMDIR (PS3.15 E.1.1).
- File meta information must be replaced (PS3.15 E.1.1). Whether an application entity title names the
  de-identifier or the scanner cannot be told, so it is a review finding.
- Media Storage SOP Instance UID identifies the data set in the file
  ([PS3.10 7.1](https://dicom.nema.org/medical/dicom/current/output/chtml/part10/chapter_7.html)), so it
  must equal SOP Instance UID.
- Dates and times outside the table are reported by their value representation, which a note in E.1.1
  suggests.
- If Burned In Annotation is absent, "the image may or may not contain burned in annotation"
  ([PS3.3 C.7.6.1](https://dicom.nema.org/medical/dicom/current/output/chtml/part03/sect_C.7.6.html)).
  PS3.15 E.3.1 names ultrasound as a modality that routinely burns in text. The other modalities on the
  list are this project's judgement.

## Heuristics

None of these come from a standard.

- **Dummies:** dates up to 1900 or from 2100, times and ages of zero, and words such as ANON or SUBJ
  with at most five digits. More digits could be a record number.
- **Names:** letters separated by `^`, spaces or commas. One part is a review finding, two are a fail.
- **Name matches:** a full name in either order, or a family name of three or more letters, is a fail.
  A given name, or a family name that is also an imaging word such as Hand, is for review.
- **"DR" and "MS"** in capitals are more often digital radiography and multiple sclerosis than titles.
- **Dates:** forms such as 04/05/2023 are a fail; 20230405, 5.4.2023 and 04/05/23 are for review.
- **Consistency:** more than 7 days between study and acquisition date. When files disagree, the
  smaller group is reported.

## Masking

Values are cut to the first character and the length. Paths are masked by allow-list, since no detector
knows every surname: everything a pattern or another check found becomes `#`, a word that is not
imaging vocabulary becomes dots, and a number from 1000 becomes `#`. pydicom quotes bad values in warnings and log lines, so both are off during a scan,
and errors name only the exception type. Hashes are not offered as a substitute, because E.1.1 warns that
unencrypted hashes are open to dictionary attacks.
