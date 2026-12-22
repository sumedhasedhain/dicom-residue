from collections import Counter

import pytest

from dicom_residue.table import OPTIONS, RULES, SAFE_PRIVATE, SOURCE, is_safe_private, rule_for


def test_table_is_complete() -> None:
    # Counts of the "Basic Prof." column, taken from the published Table E.1-1 of 2026e.
    assert SOURCE["edition"] == "2026e"
    assert Counter(rule.basic for rule in RULES.values()) == {
        "X": 417, "D": 93, "U": 55, "Z": 42, "X/D": 23, "X/Z": 11, "X/Z/D": 8, "Z/D": 6, "X/Z/U*": 2,
    }  # fmt: skip
    assert len(RULES) == 657
    assert {option for rule in RULES.values() for option in rule.options} == set(OPTIONS)


@pytest.mark.parametrize(
    ("tag", "name", "basic", "options"),
    [  # read off the HTML rendering of the standard by hand
        (0x00100010, "Patient's Name", "Z", {}),
        (0x00100020, "Patient ID", "Z/D", {}),
        (0x00100030, "Patient's Birth Date", "Z", {}),
        (0x00101010, "Patient's Age", "X", {"retain-patient-characteristics": "K"}),
        (0x00080018, "SOP Instance UID", "U", {"retain-uids": "K"}),
        (0x00080020, "Study Date", "Z", {"retain-full-dates": "K", "retain-modified-dates": "C"}),
        (0x0008103E, "Series Description", "X", {"clean-descriptors": "C"}),
        (0x00080080, "Institution Name", "X/Z/D", {"retain-institution-identity": "K"}),
        (0x0040A730, "Content Sequence", "D", {"clean-structured-content": "C"}),
        (0x0040A124, "UID", "U", {}),
        (0xFFFAFFFA, "Digital Signatures Sequence", "X", {}),
    ],
)
def test_rules_match_the_standard(tag: int, name: str, basic: str, options: dict[str, str]) -> None:
    rule = rule_for(tag)
    assert rule is not None
    assert (rule.name, rule.basic, rule.options) == (name, basic, options)


def test_repeating_and_private_groups() -> None:
    assert rule_for(0x60023000) is RULES["60xx3000"]
    assert rule_for(0x60024000) is RULES["60xx4000"]
    assert rule_for(0x60020010) is None  # Overlay Rows is not identifying
    assert rule_for(0x50043000) is RULES["50xxxxxx"]
    assert rule_for(0x00291010) is RULES["private"]
    assert rule_for(0x00280010) is None


def test_options_override_the_basic_profile() -> None:
    study_date = RULES["00080020"]
    assert study_date.action(frozenset()) == "Z"
    assert study_date.action(frozenset({"retain-full-dates"})) == "K"
    assert study_date.action(frozenset({"retain-modified-dates", "retain-uids"})) == "C"


def test_safe_private_elements() -> None:
    assert len(SAFE_PRIVATE) > 400
    assert is_safe_private(0x00191023, "GEMS_ACQU_01")
    assert is_safe_private(0x0019A023, "GEMS_ACQU_01")  # any block
    assert not is_safe_private(0x00191023, "SOMEONE ELSE")
    assert not is_safe_private(0x00191001, "GEMS_ACQU_01")
