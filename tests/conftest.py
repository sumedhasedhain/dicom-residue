from collections.abc import Callable
from pathlib import Path

import pytest
from pydicom.dataset import FileDataset

from dicom_residue import demo
from dicom_residue.detect import Terms
from dicom_residue.scan import Finding, scan

ScanOne = Callable[..., list[Finding]]


@pytest.fixture
def scan_one(tmp_path: Path) -> ScanOne:
    """Save one data set and return the findings of a scan of it."""

    def run(
        ds: FileDataset, *options: str, name: str = "IM1.dcm", known: Terms | None = None
    ) -> list[Finding]:
        folder = tmp_path / "export"
        demo.save(ds, folder / name)
        return scan(folder, frozenset(options), known).findings

    return run
