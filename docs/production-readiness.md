# Production readiness

Version 0.1.0 is usable as one check among several before a release. It is not enough on its own.

**Solid**

- The rule table is generated from the published standard and cross-checked against a second rendering.
- One test fills in every attribute of the table that pydicom has a type for, and expects a finding for
  each one that a scan can decide.
- Files cut at any byte that is not an element boundary, randomly damaged files, deep nesting and large
  values are tested. None ends the scan.
- A test runs the command on planted identifiers and searches all outputs for them.

**Not proven**

- It has never been run on real patient data by its author. All measurements use synthetic files.
- Names in free text without a title, a label or a known list are missed. How often is unknown.
- Private sequences in implicit VR arrive as raw bytes. They are searched as text, not walked.
- In binary values that are not text throughout, only strong matches are reported, because random bytes
  contain short names and ambiguous dates by chance.
- Values over 8 MB are reported as not searched.
- A file cut exactly between two elements is a valid shorter DICOM file and is not noticed.
- The patterns assume Western dates and North American or international telephone numbers. E-mail
  and record number labels are English.
- Only Python 3.13 on Windows was run during development. CI is configured for Linux and Python
  3.12 but has not run yet.
- Nobody outside the project has reviewed the code.

**Operating it**

- Memory grows with the number of findings. An export where everything fails gives a large JSON report.
- The `--known` file holds real identifiers. Keep it, and any `--reveal` report, with the originals.
- When NEMA publishes a new edition, run `tools/build_annex_e.py` and read the difference.
