"""Terminal, JSON and HTML output. Values and paths are masked unless reveal is set."""

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from html import escape
from re import sub

from dicom_residue import __version__
from dicom_residue.detect import FAIL, REVIEW, mask, mask_path
from dicom_residue.scan import Finding, Result
from dicom_residue.table import SOURCE

DISCLAIMER = (
    "No findings does not mean that the files are anonymous. This is not a statement of "
    "compliance with HIPAA, GDPR, DICOM PS3.15 or any other rule."
)
MAX_FRAMES = 1500
MAX_EXAMPLES = 25


@dataclass
class Group:
    """The same problem in the same attribute, across files."""

    first: Finding
    findings: list[Finding]

    @property
    def files(self) -> list[int]:
        return sorted({f.file for f in self.findings if f.file is not None})


def group_findings(findings: Iterable[Finding]) -> list[Group]:
    groups: dict[tuple[str, str, str, str], Group] = {}
    for f in findings:
        key = (f.severity, f.rule, _any_item(f.where), f.message)
        groups.setdefault(key, Group(f, [])).findings.append(f)
    return sorted(groups.values(), key=lambda g: (g.first.severity != FAIL, -len(g.files)))


def _any_item(where: str) -> str:
    return sub(r"\[\d+\]", "[]", where)


def verdict(result: Result) -> str:
    fails = sum(f.severity == FAIL for f in result.findings)
    if fails:
        files = len({f.file for f in result.findings if f.severity == FAIL})
        return f"Identifiers or forbidden attributes remain in {_n(files, 'file')}."
    if result.findings:
        return "Nothing failed, but some items need a person to decide."
    return "No residue found by the checks that ran."


def coverage(result: Result) -> list[str]:
    lines = [f"{count} {what}" for what, count in sorted(result.unverified.items())]
    hidden = sum(mask_path(f.path)[1] for f in result.files)
    if hidden:
        lines.append(f"{hidden} file paths with words the tool does not know; read them yourself")
    if not result.known:
        lines.append(
            "no --known list was given, so original UIDs and identifiers were not compared"
        )
    return lines


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _paths(result: Result, reveal: bool) -> list[str]:
    if reveal:
        return [info.path for info in result.files]
    found: dict[int, list[str]] = {}
    for f in result.findings:
        if f.where == "file path" and f.file is not None:
            found.setdefault(f.file, []).append(f.value)
    return [mask_path(info.path, found.get(i, ()))[0] for i, info in enumerate(result.files)]


def _value(finding: Finding, reveal: bool) -> str:
    if not finding.value:
        return ""
    return finding.value if reveal else mask(finding.value)


def _tally(result: Result) -> str:
    states = Counter(f.status for f in result.files)
    labels = {"corrupt": "damaged", "not-dicom": "not DICOM", "skipped": "skipped"}
    rest = "".join(f", {states[s]} {label}" for s, label in labels.items() if states[s])
    return f"{_n(len(result.files), 'file')}: {states['ok']} checked{rest}"


# ------------------------------------------------------------------ terminal


def to_text(result: Result, reveal: bool = False) -> str:
    lines = [_tally(result), ""]
    paths = _paths(result, reveal)
    for group in group_findings(result.findings):
        f, files = group.first, group.files
        action = f" [{f.action}]" if f.action else ""
        lines.append(f"{f.severity.upper():6} {f.where}{action}")
        lines.append(f"       {f.message}")
        if value := _value(f, reveal):
            lines.append(f"       value: {_printable(value)}")
        shown = ", ".join(f"#{i + 1} {_printable(paths[i])}" for i in files[:3])
        more = f" and {len(files) - 3} more" if len(files) > 3 else ""
        lines.append(f"       {_n(len(files), 'file')}: {shown}{more}")
    if result.findings:
        lines.append("")
    lines.append("Not decided by this scan:")
    lines += [f"  - {line}" for line in coverage(result)]
    severities = Counter(f.severity for f in result.findings)
    lines += [
        "",
        f"{severities[FAIL]} fail, {severities[REVIEW]} review. {verdict(result)}",
        DISCLAIMER,
    ]
    return "\n".join(lines)


def _printable(text: str) -> str:
    """Values come from untrusted files: keep escape sequences away from the terminal."""
    return "".join(c if c.isprintable() else "\ufffd" for c in text)


# ------------------------------------------------------------------ JSON


def to_json(result: Result, reveal: bool = False) -> str:
    severities = Counter(f.severity for f in result.findings)
    paths = _paths(result, reveal)
    document = {
        "schema": 1,
        "tool": {"name": "dicom-residue", "version": __version__},
        "rules": SOURCE,
        "options": sorted(result.options),
        "values_masked": not reveal,
        "disclaimer": DISCLAIMER,
        "summary": {
            "exit_code": result.exit_code,
            "verdict": verdict(result),
            "files": len(result.files),
            "files_checked": sum(f.status == "ok" for f in result.files),
            "elements": result.elements,
            "fail": severities[FAIL],
            "review": severities[REVIEW],
        },
        "not_decided": coverage(result),
        "files": [
            {
                "number": i,
                "path": paths[i - 1],
                "status": info.status,
                **({"detail": info.detail} if info.detail else {}),
            }
            for i, info in enumerate(result.files, 1)
        ],
        "findings": [
            {
                "severity": f.severity,
                "rule": f.rule,
                "file": None if f.file is None else f.file + 1,
                "where": f.where,
                "action": f.action or None,
                "message": f.message,
                "value": _value(f, reveal) or None,
            }
            for f in result.findings
        ],
    }
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


# ------------------------------------------------------------------ HTML

_CSS = """
:root{--film:#14181b;--film-2:#262d31;--light:#eef1ec;--paper:#fbfcf9;--ink:#1a2023;--soft:#4e595e;
--line:#c5ccc6;--fail:#a3231b;--review:#7a5200;--ok:#2f5d50}
*{box-sizing:border-box}
body{margin:0;background:var(--light);color:var(--ink);font:16px/1.5 "Segoe UI",system-ui,sans-serif}
main,header>div,footer{max-width:1080px;margin:0 auto;padding:0 20px}
header{background:var(--paper);border-bottom:1px solid var(--line);padding:0 0 18px}
header>div{padding-top:22px}
h1{font-size:1.5rem;line-height:1.25;margin:2px 0 6px;max-width:34ch}
h2{font-size:1.05rem;margin:30px 0 8px}
p{margin:0 0 8px;max-width:75ch}
.tool,.note{color:var(--soft);font-size:.875rem}
.reveal{background:var(--fail);color:#fff;padding:8px 20px;margin:0;max-width:none;text-align:center}
code,.film a,.film li>span{font-family:Consolas,ui-monospace,monospace}
code{font-size:.9em;overflow-wrap:anywhere}
.film{background:var(--film);list-style:none;margin:0;padding:12px;display:grid;gap:5px;
grid-template-columns:repeat(auto-fill,minmax(46px,1fr));border-radius:3px}
.film a,.film li>span{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;
height:46px;background:var(--film-2);color:#aebabd;font-size:.75rem;text-decoration:none;line-height:1.2}
.film b{font-size:1rem}
.film .fail{background:#f4ded9;color:var(--fail)}
.film .review{background:#f3e3b8;color:#5f4000}
.key{display:flex;flex-wrap:wrap;gap:4px 20px;margin:8px 0 0;font-size:.875rem;color:var(--soft)}
a{color:#1c4f7c}
:focus-visible{outline:3px solid #2f7fc1;outline-offset:2px}
.finding{background:var(--paper);border:1px solid var(--line);border-left:6px solid var(--review);
padding:12px 16px;margin:0 0 8px}
.finding.fail{border-left-color:var(--fail)}
.finding h3{font-size:1rem;margin:0;font-weight:600;overflow-wrap:anywhere}
.problem{margin-top:8px}
.problem p{margin:0}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.sev{font-weight:700;color:var(--review)}
.problem.fail .sev{color:var(--fail)}
summary{cursor:pointer;margin-top:2px;color:#1c4f7c}
details ul{margin:6px 0 0;padding-left:20px;font-size:.9rem}
details li{overflow-wrap:anywhere}
li:target{background:#fff2c4}
.files{list-style:none;margin:0;padding:0;background:var(--paper);border:1px solid var(--line)}
.files li{padding:6px 14px;border-top:1px solid var(--line);overflow-wrap:anywhere;font-size:.92rem}
.files li:first-child{border-top:0}
footer{padding:20px 20px 40px;color:var(--soft);font-size:.875rem}
footer p{overflow-wrap:anywhere}
@media print{.film{display:none}body{background:#fff}}
"""


def to_html(result: Result, reveal: bool = False) -> str:
    """One self-contained page without scripts. Every inserted string goes through escape()."""
    groups = group_findings(result.findings)
    paths = _paths(result, reveal)
    worst: dict[int, str] = {}
    per_file: Counter[int] = Counter()
    for f in result.findings:
        if f.file is not None:
            per_file[f.file] += 1
            if worst.get(f.file) != FAIL:
                worst[f.file] = f.severity

    # Files with findings always get a frame; clean ones fill what is left of the sheet.
    flagged = [i for i in range(len(result.files)) if i in worst]
    clean = [i for i in range(len(result.files)) if i not in worst]
    shown = sorted(flagged[:MAX_FRAMES] + clean[: max(0, MAX_FRAMES - len(flagged))])
    frames = "".join(_frame(i, worst.get(i)) for i in shown)
    omitted = len(result.files) - len(shown)
    sheet_note = f"<p class='note'>{omitted} more files are not drawn.</p>" if omitted else ""

    listed = "".join(
        f"<li id='file-{i + 1}'>#{i + 1} <code>{escape(paths[i])}</code> "
        f"{_n(per_file[i], 'finding')}</li>"
        for i in flagged[:MAX_FRAMES]
    )
    if not result.findings:
        body = "<p>None of the checks that ran found anything. Read the next section first.</p>"
    else:
        panels: dict[str, list[Group]] = {}
        for group in groups:  # sorted by severity, so the first group sets the panel's colour
            panels.setdefault(_any_item(group.first.where), []).append(group)
        body = "".join(_panel(paths, members, reveal) for members in panels.values())
    options = ", ".join(sorted(result.options)) or "none"
    banner = (
        "<p class='reveal'>This report shows identifiers in full (--reveal). Protect it like the "
        "original data.</p>"
        if reveal
        else ""
    )
    undecided = "".join(f"<li>{escape(line)}</li>" for line in coverage(result))
    files_section = f"<h2>Files with findings</h2><ol class='files'>{listed}</ol>" if listed else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="referrer" content="no-referrer">
<title>dicom-residue report</title>
<style>{_CSS}</style>
</head>
<body>
<header>{banner}<div>
<p class="tool">dicom-residue {__version__}</p>
<h1>{escape(verdict(result))}</h1>
<p>{escape(_tally(result))}. {_n(result.elements, "element")} read. Options: {escape(options)}.</p>
</div></header>
<main>
<h2>Contact sheet</h2>
<ul class="film" aria-label="One frame per file">{frames}</ul>
{sheet_note}<p class="key"><span>F fail: must not be there</span><span>? review: a person decides</span>
<span>&middot; no finding</span></p>
<h2>Findings, grouped by attribute</h2>
{body}
<h2>Not decided by this scan</h2>
<ul>{undecided}</ul>
{files_section}
</main>
<footer>
<p>{escape(DISCLAIMER)}</p>
<p>Attribute rules: {escape(SOURCE["standard"])}, edition {escape(SOURCE["edition"])}, retrieved
{escape(SOURCE["retrieved"])} from {escape(SOURCE["url"])}. The code in brackets after a
finding is the action that the table requires. Text patterns are heuristics of this tool.</p>
</footer>
</body>
</html>
"""


def _frame(index: int, severity: str | None) -> str:
    number = index + 1
    if severity is None:
        return f"<li><span><b aria-hidden='true'>&middot;</b>{number}</span></li>"
    mark = "F" if severity == FAIL else "?"
    return (
        f"<li><a class='{severity}' href='#file-{number}'><b aria-hidden='true'>{mark}</b>"
        f"<span class='vh'>File </span>{number}<span class='vh'> {severity}</span></a></li>"
    )


def _panel(paths: list[str], groups: list[Group], reveal: bool) -> str:
    """Everything that was found in one attribute."""
    where = escape(_any_item(groups[0].first.where))
    return (
        f"<section class='finding {groups[0].first.severity}'><h3><code>{where}</code></h3>"
        f"{''.join(_problem(paths, g, reveal) for g in groups)}</section>"
    )


def _problem(paths: list[str], group: Group, reveal: bool) -> str:
    f = group.first
    action = f" [{escape(f.action)}]" if f.action else ""
    items = []
    for item in group.findings[:MAX_EXAMPLES]:
        value = _value(item, reveal)
        shown = f": <code>{escape(value)}</code>" if value else ""
        path = escape(paths[item.file]) if item.file is not None else ""
        items.append(f"<li>#{(item.file or 0) + 1} <code>{path}</code>{shown}</li>")
    rest = len(group.findings) - len(items)
    if rest > 0:
        items.append(f"<li>{rest} more; the JSON report lists all of them</li>")
    return (
        f"<div class='problem {f.severity}'><p><span class='sev'>{f.severity.capitalize()}</span> "
        f"{escape(f.message)}{action}</p>"
        f"<details><summary>{_n(len(group.files), 'file')}</summary>"
        f"<ul>{''.join(items)}</ul></details></div>"
    )
