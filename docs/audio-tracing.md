# Audio tracing on and off

**Level: Medium**

Audio tracing records what the board's audio programs do, packet by packet. You switch it on to find out why the sound had a fault.

You read it on the computer at the board's USB cable: [Prometheus and Grafana](../host/telemetry/README.md) show it. What the figures mean: [the timing windows](../milan-linux/telemetry/README.md#the-timing-windows).

At a fault the board also saves a file with every pass around it. [Fetch it and look at it](../host/telemetry/trace/README.md) in the browser.

It is off in every release. The board remembers your choice after a restart and after an update.

> **The sound stops for a moment at each change.** The media service has to start again to take the new setting. How long that takes is not measured yet.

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

The blinking goes on until the media service is back. That takes a few seconds, longer if another start is under way. After 60 s LED4 stops waiting for it.

If the board is just saving a file of a fault, the blinking lasts up to 20 s longer. The sound is back before that.

When LED4 then shows the new state, it is saved, also if the power fails right after. If LED4 had to stop waiting, the saving may still be under way.

If the card does not confirm the saving, the command and the log say so.

Afterwards LED4 shows the state, until the next press:

| LED4 | Meaning |
|---|---|
| dark | tracing is off |
| a brief flash every 3 s | tracing is on |
| slowly on and off, 1.5 s each, for longer than a few seconds | **the media service did not come back: no sound** |

A change from the command line can show the last look for a few seconds. That is normal.

If it stays, hold the button for 5 s again. It turns the switch back and tries to start the service. If LED4 still blinks slowly, reboot the board.

In two cases nothing is switched:

- With the [diagnostics mode](runtime-diagnostics.md) on, LED4 goes dark at 5 s instead of blinking.
- During an update, and as long as the board has not found its start healthy, it blinks as usual. After you let go it shows the old state again.

Let go too early or changed your mind? Before 5 s nothing is switched. After that, hold on until 30 s are over.

**Do not hold the button while you connect the power.** It is wired to one of the pins that tell the chip where to boot from.

By TI's manual (SPRUIV7, Tables 5-2 and 5-5), that pin only selects the second place the chip looks, after the first one failed.

So a normal start should not change. This is read in the manual, not tried on a board.

A button that is held already when `milan-ctrld`, the control service, starts does nothing until you let go and press again.

A restart of the media service alone does not matter to it.

The SK-AM62B-P1 has no such button. Use the command there.

## With the command

On the **board**, over SSH:

| Task | Command |
|---|---|
| Read the switch | `avb-tracing enabled && echo on \|\| echo off` |
| Turn it on | `avb-tracing on` |
| Turn it off | `avb-tracing off` |

`on` when it is on already, and `off` when it is off, change nothing, and the sound goes on. On a board without the media service each call restarts the telemetry exporter.

The command refuses, says why and changes nothing in four cases:

- An update is being installed. Try again after it.
- The board has just started and is still checking its health. That takes up to 2 minutes.
- The check found the start [unhealthy](entry/recover.md#unhealthy-boot). Waiting does not help: `grep bootgood /var/log/messages` says why.
- The [diagnostics mode](runtime-diagnostics.md) is on. It excludes audio tracing. Turn it off and reboot first: the running services keep that mode until they start again.

The button is refused in the same cases. The reason is in the log: `grep -E 'avb-tracing|button:' /var/log/messages`.

## What can break

The sound stops for a moment at each change, on every stream. Do not switch during a recording or a show.

The setting outlives updates. A board left with tracing on runs the next release with tracing on too.

**Counters start again.** A stream's connection goes on, but its counters on the board begin at zero.

Do not compare a reading from before a change with one from after it.

**No sound afterwards?** If the media service does not come back, the command says so and fails. The switch is set all the same.

Give the same command again: it tries to start the service once more. If that fails too, or the sound stays away, reboot the board.

If only the telemetry exporter did not come back, the same command starts that alone. The sound goes on.

"Back" means that the service runs. Whether every stream runs as before, `/etc/init.d/S95avb status` tells.

**A cable plugged in during a change** waits until the media service is back.

## Check and undo

After a change, read the switch back and listen: the sound must have returned. [Live numbers](manager/live-numbers.md) should look as before.

To undo, run `avb-tracing off`, or hold the button for 5 s again. If the command fails, reboot the board and listen again.

## For developers

`avb-tracing` writes one line, `AVB_MEDIA_TELEMETRY=1` or `=0`. A missing file means off. `/etc/avb/avb.env` reads the file last, so a program that reads `avb.env` at its start has the switch.

That file alone decides. A line `AVB_MEDIA_TELEMETRY=1` in `local.env` has no effect.

The new file is on the card before it replaces the old one, so a power cut leaves one of the two whole.

The replacement is on the card too before anything restarts.

After writing, the command runs `S95avb restart-media` and `S98telemetry restart`. The first starts `milan-mediad` alone again.

`milan-ctrld`, time sync and the Ethernet port go on, so controllers keep the board in their lists.

A `milan-mediad` that somebody has stopped stays stopped, and without a running `milan-ctrld` nothing is restarted. The command then says so and fails. `/etc/init.d/S95avb restart` starts them all again.

| Part | Where |
|---|---|
| The command | [`avb-tracing`](../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-tracing) |
| How long a press is, and what it comes to | [`identify_button.c`](../milan-linux/src/identify_button.c), its times in [`identify.h`](../milan-linux/src/identify.h) |
| LED4's patterns, and the button's call of the command | [`tracing_switch.c`](../milan-linux/src/tracing_switch.c) |
| The LEDs' labels | [the Ethernet Cap's device tree](../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts) |
| Tests | [`test-avb-tracing.sh`](../validation/pb2-tsn/test-avb-tracing.sh) and `make -C milan-linux check-identify check-identify-integration` |

To let another program follow the switch, read `AVB_MEDIA_TELEMETRY` from `avb.env` at its start, and restart that program in `avb-tracing` too.
