# Security

Report a vulnerability through GitHub's private vulnerability reporting: the **Security** tab of this
repository, then **Report a vulnerability**. Do not open a public issue, and never attach patient data;
describe the file structure or build a synthetic example.

An identifier that appears in an output without `--reveal` counts as a vulnerability. So does a DICOM file
that makes the tool change data, run code, or finish with exit code 0 without being checked.

Only the latest version gets fixes.
