# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""A strict checker of the Prometheus text format 0.0.4, for the exporter's host test.

The test fails on any line Prometheus would reject or misread: a family split in two, a sample before its TYPE line,
a duplicate series, a bad label escape, a timestamp (the exporter never sends one), a counter without _total.

Usage: python3 promtext.py FILE|-      (exit 1 and one line per problem, or exit 0)
"""

import math
import re
import sys


_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_LABEL_NAME_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
_TYPE_LINE_RE = re.compile(
    r"# TYPE ([a-zA-Z_:][a-zA-Z0-9_:]*) "
    r"(counter|gauge|histogram|summary|untyped)"
)
_HELP_LINE_RE = re.compile(r"# HELP ([a-zA-Z_:][a-zA-Z0-9_:]*) (.*)")
_TYPE_PREFIX_RE = re.compile(r"# TYPE(?:[ \t]|$)")
_HELP_PREFIX_RE = re.compile(r"# HELP(?:[ \t]|$)")
_TIMESTAMP_RE = re.compile(r"\S+ [+-]?[0-9]+")


def _parse_labels(line, start):
    """Parse labels starting at an opening brace and return their end position."""
    labels = []
    errors = []
    seen_names = set()
    index = start + 1

    if index < len(line) and line[index] == "}":
        return labels, index + 1, errors, True

    while index < len(line):
        match = _LABEL_NAME_RE.match(line, index)
        if match is None:
            errors.append("invalid label name")
            return labels, None, errors, False
        label_name = match.group(0)
        if label_name.startswith("__"):
            errors.append("label name may not start with __")
        if label_name in seen_names:
            errors.append("duplicate label name " + label_name)
        seen_names.add(label_name)
        index = match.end()

        if index >= len(line) or line[index] != "=":
            errors.append("expected '=' after label name")
            return labels, None, errors, False
        index += 1
        if index >= len(line) or line[index] != '"':
            errors.append("label value must be in double quotes")
            return labels, None, errors, False
        index += 1

        value_chars = []
        closed = False
        while index < len(line):
            char = line[index]
            if char == '"':
                closed = True
                index += 1
                break
            if char == "\\":
                if index + 1 >= len(line):
                    errors.append("lone backslash in label value")
                    index += 1
                    break
                escaped = line[index + 1]
                if escaped not in ("\\", '"', "n"):
                    errors.append("invalid escape in label value")
                    value_chars.append(escaped)
                elif escaped == "n":
                    value_chars.append("\n")
                else:
                    value_chars.append(escaped)
                index += 2
                continue
            if char in ("\r", "\n"):
                errors.append("raw newline in label value")
            value_chars.append(char)
            index += 1

        if not closed:
            errors.append("unterminated label value")
            return labels, None, errors, False
        labels.append((label_name, "".join(value_chars)))

        if index >= len(line):
            errors.append("missing '}' after labels")
            return labels, None, errors, False
        if line[index] == "}":
            return labels, index + 1, errors, not errors
        if line[index] != ",":
            errors.append("expected ',' or '}' after label value")
            return labels, None, errors, False
        index += 1
        if index >= len(line) or line[index] == "}":
            errors.append("trailing comma in labels")
            return labels, None, errors, False

    errors.append("unterminated labels")
    return labels, None, errors, False


def _parse_sample(line):
    """Return name, labels, value, errors, and whether labels were valid."""
    match = _NAME_RE.match(line)
    if match is None:
        return None, [], None, ["invalid metric name"], False

    name = match.group(0)
    index = match.end()
    labels = []
    labels_valid = True
    errors = []

    if index < len(line) and line[index] == "{":
        labels, index, label_errors, labels_valid = _parse_labels(line, index)
        errors.extend(label_errors)
        if index is None:
            return name, labels, None, errors, False

    if index >= len(line):
        errors.append("missing value")
        return name, labels, None, errors, labels_valid
    if line[index] != " ":
        errors.append("expected one space before value")
        return name, labels, None, errors, labels_valid

    index += 1
    if index >= len(line):
        errors.append("missing value")
        return name, labels, None, errors, labels_valid
    if line[index] in (" ", "\t"):
        errors.append("expected exactly one space before value")
        return name, labels, None, errors, labels_valid

    value_text = line[index:]
    if " " in value_text or "\t" in value_text:
        if _TIMESTAMP_RE.fullmatch(value_text):
            errors.append("timestamps are not allowed")
        else:
            errors.append("invalid sample syntax")
        return name, labels, None, errors, labels_valid

    try:
        value = float(value_text)
    except (TypeError, ValueError):
        errors.append("invalid value " + repr(value_text))
        value = None
    return name, labels, value, errors, labels_valid


def _family_for(name, type_map):
    for family, family_type in type_map.items():
        if family_type == "histogram" and name in (
            family + "_bucket",
            family + "_sum",
            family + "_count",
        ):
            return family
        if family_type == "summary" and name in (
            family,
            family + "_sum",
            family + "_count",
        ):
            return family
    return name


def _analyze(text):
    problems = []
    samples = []
    type_map = {}

    if not isinstance(text, str):
        return ["line 1: text must be a string"], samples, type_map
    if text == "":
        return ["line 1: text is empty"], samples, type_map

    if not text.endswith("\n"):
        problems.append(
            "line " + str(text.count("\n") + 1) + ": text must end with exactly one newline"
        )
    elif text.endswith("\n\n"):
        problems.append(
            "line " + str(text.count("\n")) + ": text must end with exactly one newline"
        )

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    for line_number, line in enumerate(lines, 1):
        if line == "":
            problems.append("line " + str(line_number) + ": empty line")
        if "\r" in line:
            problems.append("line " + str(line_number) + ": carriage return is not allowed")

    current_family = None
    closed_families = set()
    sample_families = set()
    series_seen = set()

    for line_number, line in enumerate(lines, 1):
        if line == "":
            continue

        if line.startswith("#"):
            if _TYPE_PREFIX_RE.match(line):
                match = _TYPE_LINE_RE.fullmatch(line)
                if match is None:
                    problems.append("line " + str(line_number) + ": malformed TYPE directive")
                    continue
                family, family_type = match.groups()
                if family in type_map:
                    problems.append(
                        "line " + str(line_number) + ": duplicate TYPE for family " + family
                    )
                else:
                    type_map[family] = family_type
                if family in sample_families:
                    problems.append(
                        "line "
                        + str(line_number)
                        + ": TYPE for family "
                        + family
                        + " after a sample"
                    )
                if current_family is not None and current_family != family:
                    closed_families.add(current_family)
                    current_family = None
                continue

            if _HELP_PREFIX_RE.match(line):
                if _HELP_LINE_RE.fullmatch(line) is None:
                    problems.append("line " + str(line_number) + ": malformed HELP directive")
                continue

            # All other comments are ignored.
            continue

        name, labels, value, sample_errors, labels_valid = _parse_sample(line)
        for message in sample_errors:
            problems.append("line " + str(line_number) + ": " + message)
        if name is None:
            continue

        family = _family_for(name, type_map)
        if family not in type_map:
            problems.append(
                "line " + str(line_number) + ": no TYPE for family " + family
            )

        if family in closed_families:
            problems.append(
                "line " + str(line_number) + ": family " + family + " is split"
            )
        if current_family is not None and current_family != family:
            closed_families.add(current_family)
        current_family = family
        sample_families.add(family)

        family_type = type_map.get(family)
        if family_type == "counter":
            if not name.endswith("_total"):
                problems.append(
                    "line " + str(line_number) + ": counter sample name must end in _total"
                )
            if value is not None and (math.isnan(value) or value < 0):
                problems.append(
                    "line " + str(line_number) + ": counter value must be non-negative and not NaN"
                )

        if labels_valid:
            series_key = (name, tuple(sorted(labels)))
            if series_key in series_seen:
                problems.append("line " + str(line_number) + ": duplicate series")
            else:
                series_seen.add(series_key)

        if value is not None and labels_valid:
            samples.append((name, labels, value))

    return problems, samples, type_map


def check(text):
    """Return all validation problems as line-numbered strings."""
    return _analyze(text)[0]


def parse(text):
    """Parse valid exposition text into (name, sorted labels) to float keys."""
    problems, samples, _ = _analyze(text)
    if problems:
        raise ValueError(problems[0])
    result = {}
    for name, labels, value in samples:
        result[(name, tuple(sorted(labels)))] = value
    return result


def types(text):
    """Return family names and types from valid TYPE directives."""
    return dict(_analyze(text)[2])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: promtext.py FILE|-", file=sys.stderr)
        sys.exit(2)

    source_path = sys.argv[1]
    try:
        if source_path == "-":
            source_text = sys.stdin.read()
        else:
            with open(source_path, "r", encoding="utf-8") as source_file:
                source_text = source_file.read()
    except OSError as error:
        print("promtext: " + str(error), file=sys.stderr)
        sys.exit(2)

    problems = check(source_text)
    if problems:
        for problem in problems:
            print(problem)
        sys.exit(1)

    print("promtext: " + str(len(parse(source_text))) + " samples OK")
    sys.exit(0)
