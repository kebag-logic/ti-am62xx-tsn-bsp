# Change one setting

**Level: Medium**

These pages change one thing on a board that already works.

Each page says how the part works and how to change it. It also says what can break, what to retest and how to undo.

Read [First sound](../entry/first-sound.md) first: its checks are the retest for most changes. Words are explained in the [glossary](../glossary.md).

```mermaid
flowchart LR
    Base[Save a baseline] --> Change[Change one thing]
    Change --> Reboot{Needs a reboot?}
    Reboot -->|yes| Boot[Reboot]
    Reboot -->|no| Retest
    Boot --> Retest[Retest]
    Retest --> Keep{Same or better?}
    Keep -->|yes| Done[Keep it]
    Keep -->|no| Undo[Undo, reboot, retest]
```

*One change at a time. Two changes at once hide which one broke something.*

## Pick a task

| Page | You change |
|---|---|
| [Settings files](settings.md) | a value in `local.env`, and where each setting lives |
| [Owner provisioning](../owner-provisioning.md) | the serial, SSH keys, the network setup and the hostname |
| [Channel routing](routing.md) | which PC channel goes to which stream channel |
| [USB audio names](../usb-names.md) | the name of a USB channel |
| [The AVB stream-port loopback](../avb-loopback.md) | send a received channel back to the network |
| [SK headphone jack](sk-jack.md) | play a stream on the SK's jack, or send its microphone |
| [Latency](latency.md) | the USB request depth, 8 or 6 |
| [USB network](usb-network.md) | the address and function of the USB network link |
| [USB network on Windows: RNDIS](../integrator/usb-rndis.md) | switch the USB network function for a Windows PC without NCM |
| [Live numbers](../manager/live-numbers.md) | nothing: read the health numbers before and after |
| [Milan counters](../manager/milan-counters.md) | nothing: read the network counters before and after |
| [Runtime diagnostics](../runtime-diagnostics.md) | the diagnostics mode, on and off |
| [Audio tracing](../audio-tracing.md) | the audio tracing, on and off, with the USER button or a command |

## Save a baseline

Before a change, save what the board says now. Then the retest has something to compare with.

On the **PC**, with the `ssh bosphorus` [shortcut](../entry/first-boot.md#a-shortcut-for-later):

```sh
ssh bosphorus milan-dp > before.txt
ssh bosphorus milan-dp -g > before-clock.txt
```

The two lines work in a Linux or macOS terminal and in PowerShell. Open both files: a failed `ssh` leaves a file empty, and then you have no baseline.

`milan-dp` prints the stream, map and clock numbers, `milan-dp -g` the network clock's. [Live numbers](../manager/live-numbers.md) explains them.

A change to `local.env` keeps its own copy on the board: [Settings files](settings.md#change-one-value) saves it as `local.env.orig` before the first edit.

## What lasts, and when it acts

Settings live in two places: in a slot, which an update replaces, and on `/data`, which both slots share and updates keep.

| Kind of change | Saved in | Acts | Undo |
|---|---|---|---|
| A controller command: a map, a name, a binding, a clock source | the controller journal on `/data` | at once; a name reaches USB at the next boot | the reverse command |
| A line in `local.env` | `/data/etc/avb/local.env` | at the next boot, in both slots | `env_undo`, then reboot |
| The USB network function | `/data/etc/avb/usb-net.env` | at the next boot | put back the earlier file, or remove it, then reboot |
| The diagnostics mode | `/data/etc/avb/diag.env` | at the next boot | `avb-diag off`, then reboot |
| The audio tracing | `/data/etc/avb/tracing.env` | at once: the sound stops for a moment | `avb-tracing off` |
| SSH keys, network setup, hostname | `/data/etc/ssh`, `/data/etc/network`, `/data/etc/hostname` | keys at the next login; the others at the next boot | [Owner provisioning](../owner-provisioning.md) |

A file on `/data` outlives every update. A wrong value there follows the board into the next release too.

## If the board does not come back

Keep a second way in before a change. Which one counts depends on what you change:

| You change | Can stop | Dependable second way in |
|---|---|---|
| `local.env` or `usb-net.env` | Ethernet, the AVB stack and the USB link together | an SK's serial console, or the card on a Linux PC; on a PB2 only the card ([why](settings.md#no-network-left)) |
| the network setup on `/data` | Ethernet | the USB link, an SK's serial console, or the card |
| a controller setting | sound, never a login | Ethernet or USB |

If no way in works, take the card out and fix the file on a Linux PC: [Settings files](settings.md#fix-a-file-from-another-pc).

A board that fails after an update, not after a setting, needs [Recover](../entry/recover.md) instead.
