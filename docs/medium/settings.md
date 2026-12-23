# Settings files

**Level: Medium**

The board reads its settings from shell files at boot. This page shows which file wins, how to change one value safely and how to get back.

A slot is one of the card's two copies of the system ([glossary](../glossary.md#updates-and-boot)). `/data` is the partition both slots share; updates never touch it.

## How it works

```mermaid
flowchart LR
    Slot["Slot defaults<br/>/etc/avb/avb.env<br/>/etc/avb/uac2-milan.env"] --> Id["Identity<br/>/run/avb/identity.env"]
    Id --> Local["Owner settings<br/>/data/etc/avb/local.env"]
    Local --> Stack[AVB stack]
    Local --> Net["USB function<br/>/data/etc/avb/usb-net.env"]
    Net --> Gadget[USB gadget]
    Diag["/data/etc/avb/diag.env"] --> Tools[Diagnostics consumers]
```

*Later files win. The USB gadget reads one file more than the stack.*

Each slot has two default files. `/etc/avb/avb.env` sets the AVB stack, the programs that send and receive streams. `/etc/avb/uac2-milan.env` sets the USB gadget, the board's USB sound card and network link.

At its end, each default file reads two more files. First `/run/avb/identity.env`, which [provisioning](../owner-provisioning.md) writes at every boot. Then `/data/etc/avb/local.env`, the owner's file.

A value set in a later file replaces the earlier one. So a line in `local.env` beats the slot's default, in both slots.

The gadget file then reads `/data/etc/avb/usb-net.env`, which only selects the USB network function ([USB network](usb-network.md)).

The diagnostics switch has a file of its own, `/data/etc/avb/diag.env` ([Runtime diagnostics](../runtime-diagnostics.md)). The time and CPU-speed startup scripts read `local.env` themselves.

### The SK board

An SK card runs the same image as a PB2. At boot, `board-detect.sh` sees the SK in the device tree and mounts the SK's own files over the PB2's.

| File | What the SK changes |
|---|---|
| `/etc/avb/avb.env` | no identify button; adds `AVB_JACK_PCM`, `AVB_JACK_SETUP` for the headphone jack, and `UBOOT_ENV_MIGRATE=bootdelay:2:0` |
| `/etc/avb/uac2-milan.env` | `TDM8_CHANNEL_NAMES_EXTRA_INPUTS=2`, `TDM8_CHANNEL_NAMES_EXTRA_OUTPUTS=1`: the jack's channel names |
| `/etc/milan/entity.conf` | the SK entity model, with the jack's clusters |
| `/etc/inittab` | the console on `ttyS2` |

The SK's files are in `/usr/share/board/sk-am62b`. `board-detect.sh --dry-run` prints the board it found and each file it mounts.

`local.env` still wins over both boards' defaults.

## Which file for what

| You want to set | File | Page |
|---|---|---|
| a stack or gadget value, such as `TDM8_REQ_NUMBER` | `local.env` | [Latency](latency.md) |
| the USB serial, the USB MACs, the journal file | `local.env` | [Owner provisioning](../owner-provisioning.md) |
| an IPv4 address on `usb0` | `local.env`, `TDM8_USB0_IP` | [USB network](usb-network.md) |
| NCM or RNDIS | `usb-net.env`, never `local.env` | [RNDIS](../integrator/usb-rndis.md) |
| time servers | `local.env`, `NTP_SERVERS` | below |
| the CPU speed | `local.env`, `PB2_CPU_KHZ` | below |
| diagnostics on or off | `diag.env`, with `avb-diag` | [Runtime diagnostics](../runtime-diagnostics.md) |

The slot's default files hold a comment above each value. Read it before you set the value, for example on the board: `grep -n -B 10 '^TDM8_REQ_NUMBER=' /etc/avb/uac2-milan.env`.

`NTP_SERVERS` lists time servers for the board's wall clock; empty, the default, runs no NTP. It never touches the network clock that streams use.

`PB2_CPU_KHZ` picks the fixed CPU speed in kHz, `1250000` by default, on both boards. A speed the kernel does not offer takes the highest one, and says so at boot.

## Change one value

The example sets `TDM8_REQ_NUMBER=6`. On the **board**, as root:

```sh
cp /data/etc/avb/local.env /data/etc/avb/local.env.before
echo 'TDM8_REQ_NUMBER=6' >> /data/etc/avb/local.env
sh -n /data/etc/avb/local.env && echo syntax ok
sh -c '. /etc/avb/uac2-milan.env; echo "[$TDM8_REQ_NUMBER]"'
```

The first line saves the file. `sh -n` reads it without running it and stops at a syntax error.

The last line prints the value the gadget will read, in brackets so an empty value shows.

For a stack value, read `avb.env` in the last line instead. Then reboot, and retest as the page for that setting says.

Write each value once. If a name appears twice, the last line wins, so remove the old line rather than add a second.

## What can break

`local.env` is shell code that every startup script of the stack and the gadget runs. A line the shell cannot read stops those scripts: no audio, and no USB network.

An unknown value can also stop a part. For example, a wrong `TDM8_NET_FUNCTION` stops the whole USB gadget, audio included.

Both slots read the same `local.env`. A value only the new release knows also reaches the old release after a fallback, and the old one may refuse it.

That is why the USB network function has a file of its own, `usb-net.env`: a release that does not know it never reads it.

After a change, retest what the setting touches, then [First sound](../entry/first-sound.md). [Live numbers](../manager/live-numbers.md) gives the numbers to compare with your baseline.

## Undo

On the **board**, put the saved copy back and reboot:

```sh
cp /data/etc/avb/local.env.before /data/etc/avb/local.env
reboot
```

Without a saved copy, remove only your line, then reboot. Do not delete `local.env`: first boot wrote the board's identity into it, and it may hold your other settings.

## Fix a file from another PC

If the board does not come back, you still have Ethernet or the serial console: log in there and undo as above.

If neither works, run `poweroff` if you can, and wait a few seconds. Take the card out and put it in a Linux PC.

The card's fourth partition, labelled `data`, is `/data` on the board. On the **PC**:

```sh
lsblk -o name,label,size
sudo mount /dev/disk/by-label/data /mnt
sudo cp /mnt/etc/avb/local.env.before /mnt/etc/avb/local.env
sudo umount /mnt
```

Check in the `lsblk` list that only one partition is labelled `data`. Windows and macOS cannot write this partition: it is ext4.

> **To be verified on hardware:** this repair on a real card, with the PC's desktop mounting the partition by itself.
