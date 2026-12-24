# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""licence.py - T_svc, graded from milan-ctrld's log (tests/aecp-mrp-storm.py, #150).

With diagnostics, milan-ctrld logs each licence it publishes and each it withdraws, with the time it published it
on CLOCK_MONOTONIC ("source N: licensed (...), published at T us", "source N: licence withdrawn, published at T
us"). A source's T_svc runs from the first Listener Ready sent for its stream to the licence that answers it:
the first one granted after that Ready. The source's log must also show:
  - no licence granted before that Ready, even one withdrawn again: no Listener had asked for it;
  - no withdrawal of the answer before the run's end, while its Listener is still Ready;
  - a publication time on each of its lines, in the order the daemon logged them.
"""

import re

LINE = re.compile(r"^source (\d+): (licensed \(a Listener registered, reserved\)|licence withdrawn)"
                  r"(?:, published at (\d+) us)?$", re.M)


def events(text, n):
    """Source n's licence lines in log order: [(monotonic s or None, granted)]."""
    return [(int(m.group(3)) / 1e6 if m.group(3) else None, m.group(2).startswith("licensed"))
            for m in LINE.finditer(text) if int(m.group(1)) == n]


def delay(ev, sent, end):
    """T_svc in ms for a source's events ev (events()), its Ready sent at `sent` and the run ended at `end`
    (monotonic s), or None and why it cannot be graded."""
    if sent is None:
        return None, "no Listener Ready seen on the wire"
    if not ev:
        return None, "never licensed"
    if any(t is None for t, _g in ev):
        return None, "a licence line without its publication time"
    if any(b[0] < a[0] for a, b in zip(ev, ev[1:])):
        return None, "publication times out of order"
    early = [t for t, g in ev if g and t < sent]
    if early:
        return None, f"licensed {(sent - early[0]) * 1e3:.1f} ms before its Ready"
    answer = next((t for t, g in ev if g), None)
    if answer is None:
        return None, "not licensed after its Ready"
    gone = [t for t, g in ev if not g and answer < t <= end]
    if gone:
        return None, f"withdrawn {(gone[0] - answer) * 1e3:.1f} ms after, while Ready"
    return (answer - sent) * 1e3, None
