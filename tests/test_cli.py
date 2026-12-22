import json
import re
import subprocess
import sys
from html import escape
from pathlib import Path

import pytest

from dicom_residue import demo
from dicom_residue.cli import main

# Every planted identifier, and each word of the planted names.
SECRETS = [
    "Quillfeather", "Marta", "Oduya", "Tobias", "Smith", demo.MRN, demo.ORIGINAL_STUDY,
    demo.ORIGINAL_SOP, "19610923", "20230405", "04/05/2023", "555-234-5678", "CT_WARD3",
    "EXAMPLE CSA",
]  # fmt: skip


@pytest.fixture
def leaky(tmp_path: Path) -> tuple[Path, Path]:
    demo.write_leaky(tmp_path / "export")
    known = tmp_path / "known.csv"
    known.write_text(demo.KNOWN_CSV, "utf-8")
    return tmp_path / "export", known


def run(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "dicom_residue", *map(str, args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_no_output_contains_a_planted_identifier(leaky: tuple[Path, Path], tmp_path: Path) -> None:
    export, known = leaky
    # pydicom would quote this malformed value in a warning.
    bad = demo.clean_file(9, 1, 1)
    bad.add_new(0x00100030, "DA", "19000101")
    demo.save(bad, export / "bad.dcm")
    raw = (export / "bad.dcm").read_bytes()
    (export / "bad.dcm").write_bytes(raw.replace(b"19000101", b"Oduya!!!"))

    json_path, html_path = tmp_path / "r.json", tmp_path / "r.html"
    done = run(export, "--known", known, "--json", json_path, "--html", html_path)
    assert done.returncode == 1
    assert done.stderr == ""
    outputs = {
        "stdout": done.stdout,
        "json": json_path.read_text("utf-8"),
        "html": html_path.read_text("utf-8"),
    }
    for name, content in outputs.items():
        for secret in SECRETS:
            for form in {secret, escape(secret), json.dumps(secret)[1:-1]}:
                assert form.casefold() not in content.casefold(), f"{form} in {name}"
        assert str(tmp_path) not in content

    revealed = run(export, "--known", known, "--reveal").stdout
    assert "Quillfeather^Marta" in revealed
    assert demo.MRN in revealed


PATH_SECRETS = [
    "1961-09-23", "555-234-5678", "078-05-1120", "MRN_4821", "LI_WU", "Young_Mark", "Smith Jo",
    "19610923", "a.person@example.org", "CT_48210937", "1.2.826.0.1.99999.5.2",
]  # fmt: skip


@pytest.mark.parametrize("known", [True, False])
def test_masked_paths_hide_identifiers(tmp_path: Path, known: bool) -> None:
    for secret in PATH_SECRETS:
        demo.save(demo.clean_file(1, 1, 1), tmp_path / "export" / secret / "CT_IM0001.dcm")
    csv_path = tmp_path / "known.csv"
    csv_path.write_text("kind,value\nname,Young^Mark\nname,Smith^Jo\n", "utf-8")
    json_path, html_path = tmp_path / "r.json", tmp_path / "r.html"
    options = ["--known", csv_path] if known else []
    # A date option switches off date findings, but must not switch off the masking of dates.
    options += ["--option", "retain-full-dates", "--json", json_path, "--html", html_path]
    done = run(tmp_path / "export", *options)
    hidden = {part for s in PATH_SECRETS for part in re.split(r"[_ ]", s)} - {"CT", "MRN"}
    page = html_path.read_text("utf-8")
    body = page[page.index("<body>") :]
    for name, content in {
        "out": done.stdout,
        "json": json_path.read_text("utf-8"),
        "html": body,
    }.items():
        assert "file-1" in content
        assert "CT_IM0001" not in content
        for part in hidden:
            assert not re.search(rf"\b{re.escape(part)}\b", content), f"{part} in {name}"


def test_json_report(leaky: tuple[Path, Path], tmp_path: Path) -> None:
    export, known = leaky
    out = tmp_path / "r.json"
    assert main([str(export), "--known", str(known), "--json", str(out)]) == 1
    report = json.loads(out.read_text("utf-8"))
    assert report["rules"]["edition"] == "2026e"
    assert report["values_masked"] is True
    assert report["summary"]["fail"] == sum(f["severity"] == "fail" for f in report["findings"])
    assert len(report["files"]) == report["summary"]["files"] == 21
    numbers = {f["number"] for f in report["files"]}
    assert all(f["file"] in numbers for f in report["findings"])


def test_exit_codes(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    demo.write_clean(clean)
    assert main([str(clean)]) == 0
    (clean / "notes.txt").write_text("x")
    assert main([str(clean)]) == 3
    leaking = demo.clean_file(1, 1, 1)
    leaking.PatientAddress = "1 Example Street"
    demo.save(leaking, clean / "leak.dcm")
    assert main([str(clean)]) == 1


def test_allow_accepts_a_pseudonym_scheme(tmp_path: Path) -> None:
    ds = demo.clean_file(1, 1, 1)
    ds.PatientID = ds.PatientName = "TRIALX-48210937"
    demo.save(ds, tmp_path / "TRIALX-48210937" / "1.dcm")
    assert main([str(tmp_path)]) == 3
    assert main([str(tmp_path), "--allow", r"(TRIALX-)?\d{8}"]) == 0


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["missing"], "does not exist"),
        (["export", "--allow", "("], "not a valid regular expression"),
        (
            ["export", "--option", "retain-full-dates", "--option", "retain-modified-dates"],
            "exclude",
        ),
        (["export", "--json", "export/r.json"], "outside the scanned folder"),
        (["export", "--json", "r", "--html", "r"], "must be different"),
        (["export", "--html", "nowhere/r.html"], "folder for a report does not exist"),
        (["export", "--known", "missing.csv"], "--known"),
        (["export", "--known", "k.csv", "--json", "k.csv"], "overwrite the --known file"),
        (["empty"], "no DICOM files among 0 files"),
        (["texts"], "no DICOM files among 1 files"),
    ],
)
def test_usage_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    expected: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    demo.save(demo.clean_file(1, 1, 1), Path("export/1.dcm"))
    Path("empty").mkdir()
    Path("texts").mkdir()
    Path("texts/a.txt").write_text("a")
    assert main(args) == 2
    assert expected in capsys.readouterr().err


def test_html_escapes_values_from_files(tmp_path: Path) -> None:
    ds = demo.clean_file(1, 1, 1)
    ds.PatientComments = "<script>alert(1)</script>&\"'<img src=x onerror=alert(1)>"
    demo.save(ds, tmp_path / "export" / "a&b.dcm")
    out = tmp_path / "r.html"
    assert main([str(tmp_path / "export"), "--html", str(out), "--reveal"]) == 1
    page = out.read_text("utf-8")
    assert "<script" not in page
    assert "<img" not in page
    assert "&lt;script&gt;alert(1)" in page
    assert "a&amp;b.dcm" in page
    assert "Protect it like the" in page
    assert not re.search(r"(src|href)=['\"](?!#)", page)  # nothing is fetched from elsewhere


def test_terminal_output_has_no_control_characters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ds = demo.clean_file(1, 1, 1)
    ds.PatientComments = "red \x1b[31m text\nsecond line"
    demo.save(ds, tmp_path / "1.dcm")
    main([str(tmp_path), "--reveal"])
    assert "\x1b" not in capsys.readouterr().out


def test_demo_command(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "dicom_residue.demo", "leaky", str(tmp_path / "d")]
    assert subprocess.run(command, capture_output=True, check=False).returncode == 0
    assert (tmp_path / "d-known.csv").exists()
    assert subprocess.run(command, capture_output=True, check=False).returncode == 2
