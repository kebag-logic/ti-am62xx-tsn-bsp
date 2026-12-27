# See the passes of the media threads

**Level: Developer**

A board can record the passes of its talker and its listener. These two programs make a file of the recording that a trace viewer shows.

You see when each pass ran, how much time was left, and the packets that were late, lost or skipped.

## What the threads do now

You need Python 3, `ssh` to the board as root, and a board that records ([the switch](../../../docs/developer/media.md#how-to-change-it), then a reboot).

```sh
host/telemetry/trace/record.sh root@board trace.json
```

Open <https://ui.perfetto.dev> and drop the file on the page. It holds the last 8 s. Nothing of it stays on the board.

## What the board kept at its faults

A board that records also saves a file when a fault comes ([which, when and how many](../../../milan-linux/telemetry/README.md#a-file-at-a-fault)).

```sh
host/telemetry/trace/record.sh --faults root@board traces
```

This fetches each file that `traces` does not have yet, and makes its trace beside it. The files stay on the board.

The title of a trace says the fault's number, its date and what was counted.

A board whose clock is not set has no date. This computer's clock gives one, as long as the board has not started again since.

## Where the file goes

It stays on your computer: the page reads it in the browser. Only the page's own "Share" would send it away.

The file names no stream, address or board, and its times count from its start.

## What it shows

| In the viewer | Is |
|---|---|
| lane `talker` | a block from a slot's wake to the end of its send |
| lane `listener` | a block from a wake to its first read; the pass goes on after it. A pass that found no packet has none |
| curve `talker: time left` | from the end of the send to the slot's time; below 0 is after it |
| curve `listener: time left, input N` | from the read to the packet's presentation time, the least of a pass |
| a mark | what a record says of one slot or packet. One fault can make several: click it for more |

Both lanes are on the board's raw clock, which nothing sets. gPTP time is among a block's details, from the lane's start.

Where gPTP time stepped there is a mark `clock changed`. The curves end there and others begin. A block that says `its time is uncertain` is in its order, not at its exact time.

The time left is missing where nobody measured it, and where a packet's own time is not certain.

A pass has places for twelve packets. Of those after them only the number is known.

## How to modify

`avb-tm-save` on the board writes the recording: [`tm_save.h`](../../../milan-linux/src/tm_save.h) has the file, [`media_tm_thread.h`](../../../milan-linux/src/media_tm_thread.h) the records in it.

A change there needs the same change in `media-trace.py`: its test compares the two, with a C compiler.

```sh
python3 host/telemetry/trace/test-media-trace.py
```

**Impact.** A recording by hand takes up to 12 MB of the board's RAM for some seconds, and a moment of CPU 0.
