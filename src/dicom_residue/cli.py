"""Command line interface."""

import argparse
import re
import sys
from pathlib import Path
from typing import NoReturn

from dicom_residue import __version__
from dicom_residue.detect import KnownFileError, Terms, load_known
from dicom_residue.report import to_html, to_json, to_text
from dicom_residue.scan import scan
from dicom_residue.table import OPTIONS, SOURCE

EPILOG = """\
exit codes:
  0  no findings
  1  at least one FAIL: an identifier, or an attribute that must not be there
  2  the scan could not run (wrong arguments, nothing to scan, report not writable)
  3  only REVIEW findings, including files that could not be read
"""


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """argparse repeats what was typed, which can be a folder named after a patient."""
        quoting = r"(unrecognized arguments|invalid choice|explicit argument|ambiguous option).*"
        super().error(re.sub(quoting, r"\1 (not repeated here)", message, flags=re.DOTALL))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may not be UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except UsageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="dicom-residue",
        description="Check de-identified DICOM files for identifiers that survived. "
        "Reads only; never changes a DICOM file.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", type=Path, help="folder to scan, with everything below it")
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        choices=OPTIONS,
        metavar="NAME",
        help="a PS3.15 Annex E option that the de-identification used; repeat for more. "
        f"One of: {', '.join(OPTIONS)}",
    )
    parser.add_argument(
        "--known",
        type=Path,
        metavar="CSV",
        help="original identifiers that must not reappear: columns kind,value; "
        "kind is uid, id, name or date",
    )
    parser.add_argument(
        "--allow",
        metavar="REGEX",
        help="values that match this completely are accepted as pseudonyms or dummies",
    )
    parser.add_argument("--json", type=Path, metavar="FILE", help="write a JSON report")
    parser.add_argument("--html", type=Path, metavar="FILE", help="write an HTML report")
    parser.add_argument(
        "--reveal", action="store_true", help="show values and paths in full in every output"
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"dicom-residue {__version__} (rules: PS3.15 {SOURCE['edition']})",
    )
    return parser


def _run(args: argparse.Namespace) -> int:
    root: Path = args.folder
    if not root.is_dir():
        raise UsageError("the folder to scan does not exist or is not a folder")
    if {"retain-full-dates", "retain-modified-dates"} <= set(args.option):
        raise UsageError("retain-full-dates and retain-modified-dates exclude each other (E.3.6)")
    allow = None
    if args.allow is not None:
        try:
            allow = re.compile(args.allow)
        except re.error as error:
            at = f" (position {error.pos})" if error.pos is not None else ""
            raise UsageError(f"--allow is not a valid regular expression{at}") from None
    outputs = [path for path in (args.json, args.html) if path is not None]
    _check_outputs(outputs, root, args.known)
    try:
        result = scan(root, frozenset(args.option), _known(args.known), allow)
    except OSError as error:
        raise UsageError(f"a folder could not be listed: {error.strerror}") from None
    if all(f.status in ("not-dicom", "skipped") for f in result.files):
        raise UsageError(
            f"no DICOM files among {len(result.files)} files, so nothing was checked. "
            "Unpack archives first; files need the DICM marker of PS3.10"
        )
    print(to_text(result, args.reveal))
    for path, render in ((args.json, to_json), (args.html, to_html)):
        if path is not None:
            # File names need not be valid Unicode; write the odd part as an escape.
            document = render(result, args.reveal).encode("utf-8", "backslashreplace")
            try:
                path.write_bytes(document)
            except OSError as error:
                raise UsageError(f"could not write a report: {error.strerror}") from None
    return result.exit_code


def _known(path: Path | None) -> Terms | None:
    if path is None:
        return None
    try:
        return load_known(path)
    except KnownFileError as error:
        raise UsageError(f"--known: {error}") from None
    except OSError as error:
        raise UsageError(f"--known: {error.strerror}") from None


def _check_outputs(outputs: list[Path], root: Path, known: Path | None) -> None:
    resolved = [path.resolve() for path in outputs]
    if len(set(resolved)) < len(resolved):
        raise UsageError("--json and --html must be different files")
    for path in resolved:
        if path.is_relative_to(root.resolve()):
            raise UsageError("write reports outside the scanned folder, so they are not exported")
        if known is not None and path == known.resolve():
            raise UsageError("a report would overwrite the --known file")
        if not path.parent.is_dir():
            raise UsageError("the folder for a report does not exist")
