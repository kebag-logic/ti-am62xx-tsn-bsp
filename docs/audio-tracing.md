# Audio tracing on and off

**Level: Medium**

Audio tracing records what the board's audio programs do, packet by packet. You switch it on to find out why the sound had a fault.

It is off in every release. The board remembers your choice after a restart and after an update.

> **The sound stops for a moment at each change.** The media service has to start again to take the new setting.

## How it works

```mermaid
flowchart LR
    Button[USER button held 5 s] --> Command[avb-tracing on or off]
    You[You, over SSH] --> Command
    Command --> File["/data/etc/avb/tracing.env"]
    Command --> Restart[media service restarts]
    File --> Restart
```

*There is one switch: one file, and one command that writes it. The button runs that command.*

## With the button

The PocketBeagle 2 has a USER button. Its fourth LED, LED4, shows what the button does.

| You do | LED4 | What happens when you let go |
|---|---|---|
| press it | lit at once | under 1 s: [Identify](../milan-linux/IDENTIFY.md), as before |
| keep holding | stays lit | 1 to 5 s: nothing |
| hold it for 5 s | blinks quickly, 5 times a second | tracing goes **on** |
| hold it for 5 s while tracing is on | blinks slowly, once a second | tracing goes **off** |
| hold it for 30 s or more | as before the press | nothing: the button counts as stuck |

The blinking goes on until the media service is back, a few seconds.

While tracing is on, LED4 then flashes briefly every 3 seconds. While it is off, LED4 is dark.

Let go too early or changed your mind? Before 5 s nothing is switched. After that, hold on until 30 s are over.

**Do not hold the button while you connect the power.** It is wired to one of the pins that tell the chip where to boot from.

By TI's manual (SPRUIV7, Tables 5-2 and 5-5), that pin only selects the second place the chip looks, after the first one failed.

So a normal start should not change. This is read in the manual, not tried on a board.

A button that is held already when the media service starts does nothing until you let go and press again.

The SK-AM62B-P1 has no such button. Use the command there.

## With the command

On the **board**, over SSH:

| Task | Command |
|---|---|
| Read the switch | `avb-tracing enabled && echo on \|\| echo off` |
| Turn it on | `avb-tracing on` |
| Turn it off | `avb-tracing off` |

`on` when it is on already, and `off` when it is off, change nothing, and the sound goes on.

The command refuses, says why and changes nothing in two cases:

- An update is being installed. Try again after it.
- The [diagnostics mode](runtime-diagnostics.md) is on. It excludes audio tracing. Turn it off first.

The button is refused in the same cases. The reason is in the log: `grep -E 'avb-tracing|button:' /var/log/messages`.

## What can break

The sound stops for a moment at each change, on every stream. Do not switch during a recording or a show.

The setting outlives updates. A board left with tracing on runs the next release with tracing on too.

If the command says that the media service did not restart, the switch is set all the same. Reboot the board: it takes the switch at its start.

## Check and undo

After a change, read the switch back and listen: the sound must have returned. [Live numbers](manager/live-numbers.md) should look as before.

To undo, run `avb-tracing off`, or hold the button for 5 s again.

## For developers

`avb-tracing` writes one line, `AVB_MEDIA_TELEMETRY=1` or `=0`. A missing file means off. `/etc/avb/avb.env` reads the file after `local.env`, so a program that reads `avb.env` at its start has the switch.

The new file is on the card before it replaces the old one, so a power cut leaves one of the two whole.

After writing, the command runs `S95avb restart-media` and `S98telemetry restart`. The first starts `milan-mediad` alone again. `milan-ctrld`, time sync and the Ethernet port go on, so controllers keep the board in their lists.

| Part | Where |
|---|---|
| The command | [`avb-tracing`](../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-tracing) |
| How long a press is, and what it comes to | [`identify_button.c`](../milan-linux/src/identify_button.c), its times in [`identify.h`](../milan-linux/src/identify.h) |
| LED4's patterns, and the button's call of the command | [`tracing_switch.c`](../milan-linux/src/tracing_switch.c) |
| The LEDs' labels | [the Ethernet Cap's device tree](../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts) |
| Tests | [`test-avb-tracing.sh`](../validation/pb2-tsn/test-avb-tracing.sh) and `make -C milan-linux check-identify check-identify-integration` |

To let another program follow the switch, read `AVB_MEDIA_TELEMETRY` from `avb.env` at its start, and restart that program in `avb-tracing` too.
