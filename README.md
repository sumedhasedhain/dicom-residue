# dicom-residue

Checks DICOM files that are supposed to be de-identified for identifiers that survived.

You have an export that somebody's anonymiser has already processed, and you have to sign it off.
`dicom-residue` reads the whole folder, compares every attribute with the rules of DICOM PS3.15
Annex E, looks for names, dates and record numbers in the places that anonymisers miss, and says
which files to look at. It is for imaging researchers and data stewards. It is not an anonymiser:
it opens files for reading only and never changes one.

![Report for a leaky synthetic export: a contact sheet with one frame per file, and findings grouped by attribute](docs/screenshots/report.png)

## Quick start

Needs Python 3.12 or newer.

```
git clone https://github.com/sumedhasedhain/dicom-residue
cd dicom-residue
python -m venv .venv
```

Activate the environment with `.venv\Scripts\activate` on Windows or `. .venv/bin/activate`
elsewhere, then:

```
python -m pip install .
python -m dicom_residue.demo leaky demo/leaky
python -m dicom_residue demo/leaky --known demo/leaky-known.csv --html report.html
```

The demo export is synthetic; every name and number in it is invented. The last command exits with
1 and writes the report shown above. If your system blocks generated launchers, keep using
`python -m dicom_residue`; otherwise the command `dicom-residue` does the same.

## Use

```
dicom-residue EXPORT_FOLDER [--known CSV] [--option NAME]... [--allow REGEX]
                            [--json FILE] [--html FILE] [--reveal]
```

**`--known CSV`** is the strongest check. Give it the original identifiers and it reports every
place where one reappears. Without it, nobody can tell a replaced UID from an original one.

```
kind,value
name,Quillfeather^Marta
id,48210937
date,1961-09-23
uid,1.2.826.0.1.99999.5.20230405.1
```

**`--option NAME`** says which Annex E options the de-identification used, for example
`retain-modified-dates` or `clean-descriptors`. Without options the strict Basic Profile applies.
An option allows the attribute to be present; its content is still searched. Options that a file
claims for itself are ignored on purpose. `--help` lists all ten.

**`--allow REGEX`** describes your own pseudonyms, for example `--allow "TRIAL-\d{8}"`.
Values like `SUBJ-001` or `ANONYMIZED` are recognised without it.

**`--reveal`** prints values in full. By default every output masks values to their first character
and length. In file paths it shows only imaging vocabulary and numbers below 1000.

| Exit code | Meaning |
| --- | --- |
| 0 | no findings |
| 1 | at least one **fail**: an identifier, or an attribute that must not be there |
| 2 | the scan could not run |
| 3 | only **review** findings: a person has to decide, or a file could not be read |

A finished scan looks like this (complete output for the
[leaky](docs/evidence/leaky-export.txt) and the [clean](docs/evidence/clean-export.txt) demo):

```
FAIL   ReferencedImageSequence[1].ReferencedSOPInstanceUID [U]
       holds an original UID from the --known list
       value: 1••• (35 characters)
       1 file: #3 ##################/IM0006.dcm
```

The HTML report is one file without scripts or external requests.

| A finding opened | Clean export | 390 px wide |
| --- | --- | --- |
| ![Problems found in ImageComments, with masked values](docs/screenshots/finding-open.png) | ![Report without findings, listing what was not decided](docs/screenshots/clean-export.png) | ![The report on a narrow screen](docs/screenshots/mobile-390.png) |

## What it checks

- All 657 rows of PS3.15 Table E.1-1 (edition 2026e) at every nesting level, with the ten options of
  the table. Private elements are findings unless `retain-safe-private` is on and Table E.3.10-1
  lists them.
- Free text, private text and readable strings inside private binary values: calendar dates,
  telephone numbers, e-mail addresses, labelled and long record numbers, titles followed by a name.
- Names that survived in one file, searched in the text and paths of the whole study.
- File meta information and the 128-byte preamble, including a stale Media Storage SOP Instance UID.
- File and folder names, including a UID in the name that is not a UID of the file.
- Contradictions between files: one study with two patient IDs, names, birth dates or study dates; an
  acquisition date that does not fit the study date.
- A **risk flag** for burned-in text, from Burned In Annotation, the modality and the secondary capture
  SOP classes. The pixels are not analysed and there is no OCR.

Truncated, corrupt and non-DICOM files are listed as findings, so they never count as clean.

[How it works](docs/architecture.md) explains the rules, and which of them are heuristics.

## How often it is wrong

Measured on synthetic data only; [details and limits](docs/evidence/false-positives.md).

| Corpus | Findings |
| --- | --- |
| 26 correctly de-identified files with awkward but harmless content | 0 |
| 40 files processed by dicom-anonymizer 2.1.0 with its 2026c table | 0 |
| The same 40 files with that tool's default 2023 table | 2270 fail, 370 review, in 21 top-level attributes that the 2023 table lacks and the 2026c table has |
| 175 protocol names, first run | 9 review, 0 fail |
| 175 protocol names, after fixing 7 of them | 2 review, 0 fail |

## Limits

- **No findings does not mean anonymous.** The tool does not establish compliance with HIPAA, GDPR,
  PS3.15 or anything else.
- It cannot see text or faces in pixels, and does not read encapsulated PDFs or archives.
- A name in free text is found only if it follows a title or label, survived in another attribute of
  the study, or is in the `--known` list. "Discussed with Tobias" and a folder called `SMITH_JOHN` are
  missed otherwise. The report counts paths with words it does not know.
- A replaced date looks like a real one. Without originals, a uniform but wrong shift is invisible.
- Codes with Z or D allow dummy values, so unfamiliar pseudonyms are reported for review until you
  describe them with `--allow`.
- Structured report content is searched as text; the concept codes of Table E.3.4-1 are not applied.
- Masked reports still describe your data. Treat them as confidential.

## Alternatives

**[dicomqc](https://github.com/CNAG-Biomedical-Informatics/dicomqc)** (0.3.0, Apache-2.0) is the
closest equivalent: also a read-only auditor with HTML and JSON reports and exit codes. It has a
desktop app, YAML project policies, MultiQC output and a source-to-output comparison that this tool
lacks. Choose it if you want those. Its documentation does not describe the following, which is where
`dicom-residue` puts its effort: rules generated from the full Annex E table with its options,
detection of identifiers in free text and private binary values, a search for a list of original
identifiers, checks of file meta information, and a burned-in risk flag.

| Tool | What it does |
| --- | --- |
| [dicomlock](https://pypi.org/project/dicomlock/) | Scans for malicious DICOM files and rebuilds them; has an optional PHI audit |
| [dicom-anonymizer](https://github.com/KitwareMedical/dicom-anonymizer) | Anonymises files by the standard's action codes |
| [RSNA DICOM Anonymizer](https://github.com/RSNA/anonymizer) | Desktop application that anonymises |
| [CTP](https://github.com/johnperry/CTP) | Clinical trial pipeline with an anonymiser stage |

The last three produce the files that this tool checks. Their pages were read in December 2026.

## Development

```
python -m pip install -e ".[dev]"
python -m pytest -n 2
python -m ruff check . && python -m ruff format --check . && python -m mypy
cd e2e && npm ci && npm test
```

The browser tests use an installed Chrome. See [CONTRIBUTING.md](CONTRIBUTING.md).

MIT licence. DICOM is a registered trademark of NEMA, which has no part in this project.
