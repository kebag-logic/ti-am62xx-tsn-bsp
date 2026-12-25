# The playout's horizons

**Level: Developer**

Each input writes its frames into the playout ring. The first write of a frame wins, so every write must know the last frame already written.

That position is a *horizon*. This page explains how the listener keeps the horizons, and how to change them safely.

## What is kept

The code is in [`playout.c`](../../milan-linux/src/playout.c), in `eligible()` and `committed()`. The state is in `struct playout`. Only the listener's thread uses it, so it needs no atomics.

| Field | One per | What it holds |
|---|---|---|
| `wl_row` | row (an input) | the last frame the row wrote |
| `wl_out` | output (a USB channel) | the last frame written there, by any row |
| `wl_last` | row | the outputs of the row's last write |
| `wl_own` | row | the outputs the row was the last to write |

A write may store only the frames past its row's horizon and past the horizon of each of its outputs.

## The short path

An input writes the same outputs packet after packet, and mostly no other input writes them. All those outputs then end where the row ends.

So the write reads `wl_row` alone, and moves `wl_row` alone. `wl_out` is left behind for these outputs.

```mermaid
flowchart TD
    W[A write: a row and its outputs] --> Q{"Same outputs as the row's last write,<br>all still its own?"}
    Q -->|yes| S["Horizon: wl_row<br>After: move wl_row"]
    Q -->|no| B["Bring wl_out up to date (settle)"]
    B --> L["Horizon: the latest of wl_row and each wl_out<br>After: move them, take the outputs over"]
```

With 8 outputs, the check and the update take 41 instructions a write on the short path. Without it they took 149.

These are counts of arm64 code in an emulator, not times from a board.

An input whose output another input also writes may lose the short path. A write that loses it costs a little more than before.

## The rules

1. Only the outputs in both `wl_last` and `wl_own` of a row may be behind in `wl_out`. Their horizon is that row's `wl_row`.
2. The short path needs the same outputs as the row's last write, and the row must still own all of them.
3. Any other write first brings `wl_out` up to date, and only for the outputs of rule 1. An output the row owns but has left keeps its own, earlier horizon.
4. `wl_last` and `wl_own` change only when a write stored frames. A write that stored none takes nothing over.
5. A new placement of the playout clears all four before the first check.

## How to modify

Change the rules and the test together:

- `make -C milan-linux check-playout-horizon` compares each write with the plain rule, which keeps every horizon written out. It runs fixed cases, then 300 000 random writes.
- `make -C milan-linux check-playout-mutants` breaks each rule in turn. The case named for that rule must fail.

## Impact

**What can break.** A horizon too early lets a write replace a frame that the playout may be reading: a sample is doubled or torn.

A horizon too late refuses frames that were free: a short silence, counted as late.

**What does not change.** The horizons decide which frames are stored. They take no part in the memory ordering between the listener and the playout's thread.
