"""Read failing testcase identities from a local JUnit report."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

_MAX_REPORT_BYTES = 4 * 1024 * 1024
CaseKey = tuple[str, str]


def _tag(element: ET.Element) -> str:
    return element.tag.rpartition("}")[2]


def read_junit_failures(path: Path) -> set[CaseKey]:
    """Return only testcase identities, not tracebacks, properties, or paths."""
    if not path.is_file():
        raise ValueError("expected a local JUnit XML file")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_REPORT_BYTES + 1)
    if len(raw) > _MAX_REPORT_BYTES:
        raise ValueError("JUnit XML exceeds the 4 MiB limit")

    try:
        xml = raw.decode("utf-8-sig")
    except UnicodeError as err:
        raise ValueError("expected UTF-8 JUnit XML") from err
    # JUnit reports require neither a document type nor entity declarations.
    # Check the decoded input before giving it to the XML parser.
    if "<!DOCTYPE" in xml or "\x00" in xml:
        raise ValueError("expected UTF-8 JUnit XML without a document type")
    try:
        root = ET.fromstring(xml, parser=ET.XMLParser(encoding="utf-8"))
    except ET.ParseError as err:
        raise ValueError("expected well-formed JUnit XML") from err
    if _tag(root) not in ("testsuite", "testsuites"):
        raise ValueError("JUnit XML must have a testsuite or testsuites root")

    return {
        (case.get("classname", ""), case.get("name", ""))
        for suite in root.iter()
        if _tag(suite) == "testsuite"
        for case in suite
        if _tag(case) == "testcase"
        and case.get("name")
        and any(_tag(child) in ("failure", "error") for child in case)
    }


def junit_case_key(node: str, runner: str) -> CaseKey:
    """Describe a discovered Python test in JUnit classname/name form."""
    if runner == "pytest":
        address, bracket, params = node.partition("[")
        parts = address.split("::")
        if len(parts) > 1:
            module = parts[0].replace("\\", "/").replace("/", ".").removesuffix(".py")
            return ".".join([module, *parts[1:-1]]), parts[-1] + bracket + params
    classname, _, name = node.rpartition(".")
    return classname, name


def match_junit_victims(
    discovered: list[str], failures: set[CaseKey], *, runner: str
) -> list[str]:
    """Select unambiguous discovered IDs in discovery order, never XML strings."""
    nodes = list(dict.fromkeys(discovered))
    keys = [junit_case_key(node, runner) for node in nodes]
    occurrences = Counter(keys)
    return [
        node
        for node, key in zip(nodes, keys)
        if (occurrences[key] == 1 and key in failures) or ("", node) in failures
    ]
