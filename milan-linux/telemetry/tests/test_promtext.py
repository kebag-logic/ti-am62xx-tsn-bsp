# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The checker's own test: a valid page passes, and each kind of fault it exists to catch is caught."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import promtext


VALID = (
    "# TYPE requests_total counter\n"
    "requests_total 2\n"
    "# TYPE temperature gauge\n"
    r'temperature{room="a\"b\\c"} 21.5' "\n"
    "# TYPE request_histogram histogram\n"
    'request_histogram_bucket{le="+Inf"} 1\n'
    "request_histogram_sum 3.5\n"
    "request_histogram_count 1\n"
)

assert promtext.check(VALID) == []
parsed = promtext.parse(VALID)
assert len(parsed) == 5
assert promtext.types(VALID) == {
    "requests_total": "counter",
    "temperature": "gauge",
    "request_histogram": "histogram",
}

INVALID = {
    "missing trailing newline": "# TYPE g gauge\ng 1",
    "timestamp present": "# TYPE g gauge\ng 1 123\n",
    "duplicate series": (
        "# TYPE g gauge\n"
        'g{a="b"} 1\n'
        'g{a="b"} 2\n'
    ),
    "split family": (
        "# TYPE a gauge\n"
        "a 1\n"
        "# TYPE b gauge\n"
        "b 1\n"
        "a 2\n"
    ),
    "sample before TYPE": "g 1\n# TYPE g gauge\n",
    "counter without _total": "# TYPE requests counter\nrequests 1\n",
    "bad escape": "# TYPE g gauge\n" r'g{label="a\x"}' " 1\n",
    "value 1,5": "# TYPE g gauge\ng 1,5\n",
    "label name __x": '# TYPE g gauge\ng{__x="1"} 1\n',
    "duplicate label name": '# TYPE g gauge\ng{a="1",a="2"} 1\n',
}

for case_name, case_text in INVALID.items():
    problems = promtext.check(case_text)
    assert problems, case_name

try:
    promtext.parse("# TYPE g gauge\ng 1 123\n")
except ValueError as error:
    assert str(error).startswith("line ")
else:
    raise AssertionError("parse accepted a timestamp")

print("promtext selftest: all assertions passed")
