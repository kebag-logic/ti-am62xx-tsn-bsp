#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check a bench-intpoll-sample.sh CSV of an idle link: per column the first value, the last, and the rise per hour.

Usage: bench-intpoll-summary.py CSV [--minutes N] [--max-reads-per-hour N] [--forced | --baseline]

The record must be a whole run of the sampler for --minutes (default 60): an "epoch" column first, each MDIO bus's
reads_0 column (at least one bus other than the kernel's fixed-link bus fixed-N, which has no real PHY: its column is
printed, never checked), then every counter of the driver (the 22 of 0053 and 0055; with --baseline, the 12 of 0053),
each column named once; every row as long as the header and of whole numbers; at least MINUTES + 1 samples, the last at
least MINUTES minutes after the first, none more than 90 s after the one before; no counter going back (a reboot or a
driver reload in the record). The sampler stops at its first failed read, so a record cut short is caught here too; its
exit status must still be 0.

Exit status 1 (FAIL), with the INT pin: int_poll_state other than 1 in a sample (the pin not armed); an MDIO bus's
reads_0 rising faster than --max-reads-per-hour (default 1900; 3000 with --forced), or by fewer than 5 reads per safety
poll (8 with --forced; a flat or missing bus); fewer than 13500 or more than 14500 polls an hour (int_polls_skipped +
int_polls_event + int_polls_safety: phylib's 250 ms tick, 256 ms at HZ 1000 with the timer's rounding, is 14062); fewer
than 300 or more than 400 safety polls an hour (351 at 10.24 s with the link up); fewer than 95 % of the polls skipped;
or a counter rising that stays still on an idle link: the MDIO faults (mdio_check_bit_late, mdio_check_bit_early,
mdio_check_no_answer, mdio_check_other, mdio_wedge_resets), the readings 0048 to 0050 could not use
(mdio_invalid_bmcr_seen, mdio_invalid_bmcr_repaired, link_down_debounced, link_down_vetoed_rx), int_polls_event,
int_polls_unconfirmed, int_missed_changes, int_full_runs, int_arm_failures, int_isr_invalid and int_mode_mismatch; and,
in a record that has them (0057), the loss counters int_link_down_flagged, int_link_down_unflagged and
int_link_down_unsampled: a loss on an idle link fails the record however it was found, a set-up's poll included. With
--forced: a link with autonegotiation off (ethtool -s ... autoneg off), whose safety polls make 8 reads, not 5: genphy's
shortcut for a link that stays up is for autonegotiation only, so CTRL1000, STAT1000 and BMCR again are read too. With
--baseline (an image without the pin, for comparison): FAIL on the MDIO faults and the readings above, or on fewer MDIO
reads than one a second; otherwise the rates are printed as RECORDED: a baseline has no pass of its own. Exit status 2:
a record not whole as above; 0 otherwise (PASS, or RECORDED with --baseline).
Stream integrity, link losses and their timing are not in this record: BENCH.md, separate evidence.
docs/link-policy.md, "The INT pin".
"""

import argparse
import csv
import re
import sys

MDIO_COUNTERS = (
    "mdio_invalid_bmcr_seen",
    "mdio_invalid_bmcr_repaired",
    "link_down_debounced",
    "link_down_vetoed_rx",
    "mdio_check_reads",
    "mdio_check_bit_late",
    "mdio_check_bit_early",
    "mdio_check_no_answer",
    "mdio_check_other",
    "mdio_read_ns_min",
    "mdio_read_ns_max",
    "mdio_wedge_resets",
)
PIN_COUNTERS = (
    "int_poll_state",
    "int_polls_skipped",
    "int_polls_event",
    "int_polls_safety",
    "int_polls_unconfirmed",
    "int_missed_changes",
    "int_full_runs",
    "int_arm_failures",
    "int_isr_invalid",
    "int_mode_mismatch",
)
MDIO_FAULTS = (
    "mdio_check_bit_late",
    "mdio_check_bit_early",
    "mdio_check_no_answer",
    "mdio_check_other",
    "mdio_wedge_resets",
)
MDIO_IDLE_STILL = (
    "mdio_invalid_bmcr_seen",
    "mdio_invalid_bmcr_repaired",
    "link_down_debounced",
    "link_down_vetoed_rx",
)
# with the pin, on an idle link: still
PIN_STILL = (
    "int_polls_event",
    "int_polls_unconfirmed",
    "int_missed_changes",
    "int_full_runs",
    "int_arm_failures",
    "int_isr_invalid",
    "int_mode_mismatch",
)
# 0057's loss counters, checked when the record has them: an older record without them stays readable
LOSS_COUNTERS = ("int_link_down_flagged", "int_link_down_unflagged", "int_link_down_unsampled")
PIN_POLLS = ("int_polls_skipped", "int_polls_event", "int_polls_safety")
# values, not counters: they may go down
GAUGES = ("int_poll_state", "mdio_read_ns_min", "mdio_read_ns_max")
POLLS_PER_HOUR = (13500, 14500)
SAFETY_PER_HOUR = (300, 400)
READS_PER_SAFETY_POLL = 5
FORCED_READS_PER_SAFETY_POLL = 8
MAX_READS_PER_HOUR = 1900
FORCED_MAX_READS_PER_HOUR = 3000
BASELINE_READS_PER_HOUR = 3600
MIN_SKIPPED = 0.95
MAX_GAP_S = 90
# the kernel's fixed-link MDIO bus: no real PHY, its reads stay 0
FIXED_BUS = re.compile(r"fixed-[0-9]+/reads_0")


def checked_buses(header):
    """The reads_0 columns of the buses with a real PHY."""
    return [name for name in header if name.endswith("/reads_0") and not FIXED_BUS.fullmatch(name)]


def load(path, minutes, baseline):
    """The header and the rows as integers; raises ValueError on a record that is not whole."""
    with open(path, newline="", encoding="ascii") as stream:
        rows = [row for row in csv.reader(stream) if row]
    if not rows:
        raise ValueError("empty")
    header, samples = rows[0], rows[1:]
    if header[0] != "epoch" or len(set(header)) != len(header):
        raise ValueError(f"the header must start with epoch and name each column once: {header}")
    if not checked_buses(header):
        raise ValueError("no MDIO bus reads_0 column other than the fixed-link bus")
    need = MDIO_COUNTERS if baseline else (*MDIO_COUNTERS, *PIN_COUNTERS)
    missing = [name for name in need if name not in header]
    if missing:
        raise ValueError(f"columns missing: {', '.join(missing)}")
    values = []
    for number, row in enumerate(samples, 2):
        if len(row) != len(header) or not all(field.isdigit() for field in row):
            raise ValueError(f"line {number}: {len(row)} fields, not {len(header)} whole numbers: {row}")
        values.append([int(field) for field in row])
    for number, (before, after) in enumerate(zip(values, values[1:]), 3):
        if after[0] <= before[0]:
            raise ValueError(f"line {number}: the time does not rise")
        if after[0] - before[0] > MAX_GAP_S:
            raise ValueError(f"line {number}: {after[0] - before[0]} s after the sample before, more than {MAX_GAP_S}")
        for column, name in enumerate(header):
            if name not in GAUGES and after[column] < before[column]:
                raise ValueError(f"line {number}: {name} went back from {before[column]} to {after[column]}")
    if len(values) < minutes + 1:
        raise ValueError(f"{len(values)} samples, not the {minutes + 1} of a {minutes}-minute run")
    if values[-1][0] - values[0][0] < minutes * 60:
        raise ValueError(f"{values[-1][0] - values[0][0]} s from the first sample to the last, "
                         f"less than {minutes} minutes")
    return header, values


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv", help="bench CSV path")
    parser.add_argument("--minutes", type=int, default=60, help="the sampler's MINUTES: the length of the run")
    parser.add_argument("--max-reads-per-hour", type=float,
                        help=f"maximum rise per hour of each MDIO bus's reads_0 (with the pin; default "
                             f"{MAX_READS_PER_HOUR}, {FORCED_MAX_READS_PER_HOUR} with --forced)")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--forced", action="store_true",
                      help=f"a link with autonegotiation off: {FORCED_READS_PER_SAFETY_POLL} reads per safety poll")
    kind.add_argument("--baseline", action="store_true",
                      help="an image without the INT pin: no int_* column needed or checked")
    args = parser.parse_args()
    if args.minutes < 1:
        parser.error("--minutes must be 1 or more")
    if args.max_reads_per_hour is None:
        args.max_reads_per_hour = FORCED_MAX_READS_PER_HOUR if args.forced else MAX_READS_PER_HOUR
    per_safety = FORCED_READS_PER_SAFETY_POLL if args.forced else READS_PER_SAFETY_POLL

    try:
        header, values = load(args.csv, args.minutes, args.baseline)
    except ValueError as error:
        print(f"{args.csv}: not a whole record: {error}", file=sys.stderr)
        return 2

    hours = (values[-1][0] - values[0][0]) / 3600
    rise = {}
    for column, name in enumerate(header[1:], 1):
        rise[name] = (values[-1][column] - values[0][column]) / hours
        print(f"{name:32} first {values[0][column]:>12} last {values[-1][column]:>12} per hour {rise[name]:>12.1f}")
    print(f"{len(values)} samples over {hours * 60:.1f} minutes")
    buses = checked_buses(header)

    fails = []
    losses = tuple(name for name in LOSS_COUNTERS if name in header)
    for name in (*MDIO_FAULTS, *MDIO_IDLE_STILL) if args.baseline else (*MDIO_FAULTS, *MDIO_IDLE_STILL, *PIN_STILL,
                                                                        *losses):
        column = header.index(name)
        if values[-1][column] > values[0][column]:
            fails.append(f"{name}: rose by {values[-1][column] - values[0][column]}")
    if args.baseline:
        for name in buses:
            if rise[name] < BASELINE_READS_PER_HOUR:
                fails.append(f"{name}: {rise[name]:.0f} reads per hour, fewer than one a second")
    else:
        column = header.index("int_poll_state")
        states = sorted({row[column] for row in values})
        if states != [1]:
            fails.append(f"int_poll_state {states}, not 1 (the pin armed) in every sample")
        safety_rate = rise["int_polls_safety"]
        safety_column = header.index("int_polls_safety")
        safety = values[-1][safety_column] - values[0][safety_column]
        for name in buses:
            column = header.index(name)
            reads = values[-1][column] - values[0][column]
            if rise[name] > args.max_reads_per_hour:
                fails.append(f"{name}: {rise[name]:.0f} reads per hour, more than {args.max_reads_per_hour:.0f}")
            if reads < per_safety * safety:
                fails.append(f"{name}: {reads} reads, fewer than {per_safety} for each of {safety} safety polls")
        if not SAFETY_PER_HOUR[0] <= safety_rate <= SAFETY_PER_HOUR[1]:
            fails.append(f"{safety_rate:.0f} safety polls per hour, not {SAFETY_PER_HOUR[0]} to {SAFETY_PER_HOUR[1]}")
        polls = sum(rise[name] for name in PIN_POLLS)
        if not POLLS_PER_HOUR[0] <= polls <= POLLS_PER_HOUR[1]:
            fails.append(f"{polls:.0f} polls per hour, not {POLLS_PER_HOUR[0]} to {POLLS_PER_HOUR[1]}")
        elif rise["int_polls_skipped"] < MIN_SKIPPED * polls:
            fails.append(f"{rise['int_polls_skipped'] / polls:.1%} of the polls skipped, fewer than {MIN_SKIPPED:.0%}")

    for line in fails:
        print(f"FAIL {line}")
    if fails:
        return 1
    print("RECORDED (baseline: no pass of its own)" if args.baseline else "PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
