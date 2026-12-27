# See each pass of the media threads

**Level: Developer**

A board can record every pass of its talker and its listener. These two programs turn the recording into a file that a trace viewer shows.

You see when each pass ran, how much time it had left, and every late, lost or skipped packet.

## The data path

```text
 board: media threads --> /dev/shm/milan-media-tm-talker, -tm-listener     the last 8 s, always written over
                                      |
                                      | record.sh: read over ssh, at the lowest priority
                                      v
 computer:                     media-trace.py --> trace.json --> drag it into ui.perfetto.dev
```

## Make one

You need Python 3, `ssh` to the board, and a board that records: `AVB_MEDIA_TELEMETRY=1` with the diagnostics off ([the switch](../../../docs/developer/media.md#the-threads-that-measure-themselves)).

```sh
host/telemetry/trace/record.sh root@board trace.json
```

That gives about 13 s. A third number, 1 to 9, asks for more or fewer copies, 5 s each.

Open <https://ui.perfetto.dev> and drop the file on the page. It also takes the file packed with `gzip`.

## Where the file goes

The file stays on your computer: the page reads it in the browser. Only the page's own "Share" would send it away.

After a first visit the page also opens without the internet.

The file names no stream, address or board. It has times since its own start only.

## What it shows

| In the viewer | Is |
|---|---|
| lane `talker` | a block from each slot's wake to the end of its send |
| lane `listener` | a block from each wake to the read that found packets; the pass itself goes on after it. A pass that found none has no block |
| curve `talker: time left` | from the end of the send to the slot's time; below 0 is after it |
| curve `listener: time left, input N` | from the read to the packet's presentation time, the least of a pass |
| a mark | a fault: click it for the input, the sequence number and the time left |

Where a thread sleeps instead of owning its core, the board has no length for a pass. Its blocks are then 0 long.

## How to modify

The records are laid out in [`media_tm_thread.h`](../../../milan-linux/src/media_tm_thread.h), the settings in `media_tm.h`. A change there needs the same change in `media-trace.py`: the test compares the two.

Then run `python3 host/telemetry/trace/test-media-trace.py`. It makes rings with each kind of fault and checks every block, curve and mark. It needs a C compiler.

**Impact.** Nothing on the board changes: these programs only read. A copy takes 10 MB over the board's link and a moment of CPU 0.
