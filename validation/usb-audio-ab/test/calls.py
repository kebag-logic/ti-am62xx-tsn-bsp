#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""calls.py: fake.py's call log, checked: each bind right after a matching SET and GET, no gadget, power or
ALSA control call, no call the fake could not answer.

    calls.py CALLS_LOG      one line per violation, then the count; exit 0 when there is none
"""
import json
import sys

BOARD_OPS = frozenset({
    "state", "uptime", "stage", "stack", "media", "gptp", "listener",
    "start-load", "load-check", "iperf3-server", "iperf3-rate", "burst",
    "burst-state", "burst-result", "stop", "unstage", "sample", "uptimes",
    "mediad-args", "mediad-halt", "mediad-start", "put", "loadavg",
})
BAD_WORDS = frozenset({
    "reboot", "poweroff", "halt", "shutdown", "amixer", "alsactl", "alsaucm",
})
BAD_PARTS = ("usb_gadget", "/UDC", "configfs")
ANSWERED_BY_FAULT = ("fails", "hangs", "empty", "garbage")   # the fake answered the call: it has no op


def words(value):
    """Yield whitespace-separated words from a list of string elements."""
    if not isinstance(value, (list, tuple)):
        return
    for element in value:
        if isinstance(element, str):
            yield from element.split()


def op_of(record):
    """Return a record's op list, or an empty list if it is absent or malformed."""
    op = record.get("op")
    return op if isinstance(op, list) else []


def json_object(text):
    """Return a decoded JSON object, or None if the text is not one."""
    if not isinstance(text, str):
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def forbidden_word(record):
    """Return the first forbidden control word in argv or op, if any."""
    for key in ("argv", "op"):
        for word in words(record.get(key)):
            if word in BAD_WORDS or any(part in word for part in BAD_PARTS):
                return word
    return None


def bind_failures(bind, history):
    """Return descriptions of the bind preconditions that fail."""
    bind_op = op_of(bind)
    if len(bind_op) < 5:
        return ["bind op has fewer than five elements"]
    if len(history) < 2:
        return ["bind is not immediately preceded by setfmt then getfmt"]

    set_record = history[-2]
    get_record = history[-1]
    set_op = op_of(set_record)
    get_op = op_of(get_record)
    failures = []
    if not set_op or set_op[0] != "setfmt":
        failures.append("call two positions before bind is not setfmt")
    if not get_op or get_op[0] != "getfmt":
        failures.append("call immediately before bind is not getfmt")
    if failures:
        return failures

    bind_entity = bind_op[3]
    bind_index = bind_op[4]
    if len(set_op) < 5:
        failures.append("setfmt op has fewer than five elements")
    else:
        if set_op[1] != bind_entity:
            failures.append("setfmt entity does not match bind")
        if set_op[2] != "in":
            failures.append("setfmt direction is not in")
        if set_op[3] != bind_index:
            failures.append("setfmt index does not match bind")

    set_output = json_object(set_record.get("out"))
    if set_output is None or set_output.get("ok") is not True:
        failures.append("setfmt out is not a JSON object with ok=true")

    if len(get_op) < 4:
        failures.append("getfmt op has fewer than four elements")
    else:
        if get_op[1] != bind_entity:
            failures.append("getfmt entity does not match bind")
        if get_op[2] != "in":
            failures.append("getfmt direction is not in")
        if get_op[3] != bind_index:
            failures.append("getfmt index does not match bind")

    get_output = json_object(get_record.get("out"))
    if get_output is None:
        failures.append("getfmt out is not a JSON object")
    else:
        if isinstance(get_output.get("st"), bool) or get_output.get("st") != 0:
            failures.append("getfmt out st is not 0")
        if len(set_op) < 5 or get_output.get("fmt") != set_op[4]:
            failures.append("getfmt out fmt does not match setfmt op[4]")
    return failures


def check_log(path):
    """Check a call log and return its line count and violation list."""
    count = 0
    violations = []
    history = []
    with open(path, encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            count += 1
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                violations.append((line_number, "line is not a JSON object"))
                continue
            if not isinstance(record, dict):
                violations.append((line_number, "line is not a JSON object"))
                continue
            if "fault" in record and record["fault"] not in ANSWERED_BY_FAULT:
                continue                            # a one-shot fault's mark: its call follows, logged again
            tool = record.get("tool")
            if tool == "UNKNOWN":
                violations.append((line_number, "tool is UNKNOWN"))
            bad_word = forbidden_word(record)
            if bad_word is not None:
                violations.append((line_number, f"forbidden control token {bad_word!r}"))
            if tool == "ssh" and record.get("fault") not in ANSWERED_BY_FAULT:
                op = op_of(record)
                op0 = op[0] if op else None
                if not isinstance(op0, str) or op0 not in BOARD_OPS:
                    violations.append((line_number, f"ssh op[0] is not allowed: {op0!r}"))
            if tool == "aecp-ctl.py":
                op = op_of(record)
                if op and op[0] == "bind":
                    failures = bind_failures(record, history)
                    if failures:
                        message = "bind validation failed: " + "; ".join(failures)
                        violations.append((line_number, message))
                if record.get("state") != "unit":       # the runner's own calls, in order
                    history.append(record)
    return count, violations


def main(argv=None):
    """Run the checker and return its exit status."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        count, violations = check_log(args[0])
    except OSError as error:
        print(f"calls.py: {error}", file=sys.stderr)
        return 2
    for line_number, text in violations:
        print(f"calls.log:{line_number}: {text}")
    print(f"calls: {count} calls, {len(violations)} violations")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
