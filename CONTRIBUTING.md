# Contributing

- **Never attach or commit real DICOM files**, even if they look anonymous. Build a synthetic one with
  `dicom_residue.demo.clean_file`.
- A new rule needs its source in the standard, cited in `docs/architecture.md`. A new pattern is a
  heuristic: say so, and add lines that it must not match.
- For a missed identifier, add a failing test first.
- Do not edit `annex_e.json` by hand. Change `tools/build_annex_e.py` and run it.

Set up and check with the commands under "Development" in the README. All of them must pass.
After a change to the HTML report, run `npm run screenshots` in `e2e/` and look at the images.
