# USB audio names

**Level: Medium**

The bridge names its USB audio streams and every USB channel. The channel names are the AVDECC channel names: the same text, in the same order.

## What a computer sees

| USB item | Name | Direction |
|---|---|---|
| Input stream (terminal and interface) | `AVB In` | network to computer |
| Output stream (terminal and interface) | `AVB Out` | computer to network |
| Input channels 1 to 32 | `AVB In 01` to `AVB In 32` | network to computer |
| Output channels 1 to 32 | `AVB Out 01` to `AVB Out 32` | computer to network |
| Network-side terminals | `AVB In Network`, `AVB Out Network` | board side |
| Clocks | `AVB In Clock`, `AVB Out Clock` | per direction |

No `Inactive` or `Active` string is left in the descriptors. Both settings of each streaming interface carry the stream's name.

## Renaming a channel

```mermaid
flowchart LR
    Ctl[Controller SET_NAME] --> Journal[Journal on /data]
    Journal --> File[Names file per model]
    File --> Boot[Next boot]
    Boot --> Desc[USB descriptors]
    Desc --> Cache{PC cache?}
```

*Why a rename waits: the USB side reads names only when the gadget is built, at boot.*

A controller renames a channel with `SET_NAME` on its `AUDIO_CLUSTER`. milan-ctrld saves the name in its journal on the persistent partition, as it saves every name.

The new name reaches USB at the next boot of the bridge. Until then the computer keeps the name it read at enumeration.

| Step | When | What happens |
|---|---|---|
| 1 | `SET_NAME` | AVDECC controllers see the new name at once |
| 2 | about 1 s later | the journal saves it; milan-ctrld writes `/var/lib/milan/cluster-names-<model>` |
| 3 | next boot, early | `tdm8-uac2.sh` builds the gadget with that file's names |
| 4 | enumeration | the computer reads the new names, unless it serves them from its cache |

The gadget is never rebuilt while the bridge runs. Rebuilding it would drop the computer's audio and network, so a rename waits for the boot.

Wait a few seconds after a rename before rebooting. A name saved only by the store's last write at shutdown is kept, but reaches USB one boot later.

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before rebooting.

Keep ground connected until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)).

## Computers and cached names

The descriptors keep the vendor and product. A rename changes strings only.

The device revision (`bcdDevice`) follows the release. A new release is a new revision to the computer: 32 input channels from 4.0.4, where 4.0.3 had 34.

A computer may keep the names it read for that device and revision.

> **To be verified on hardware:** whether macOS and Windows read the names again after a bridge reboot alone, or after a new release ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).

- On Windows, the [cached-descriptor steps](windows-hosts.md#cached-descriptors) remove the cached device, so it is set up again.
- On Linux, ALSA does not show these names; `lsusb -v -d 1d6b:0104` reads them from the device.

## Undo a rename

Before a rename, note the channel's current name, even a custom one. The controller shows it; on the **board**, this lists every name with its line number:

```sh
cat -n "$(milan-bridge.sh cluster-names-path)"
```

Line n holds cluster n - 1. No file means every channel still has its default name, from [the table below](#the-avdecc-side).

To undo, rename the channel back to the name you noted with `SET_NAME`, and wait a few seconds.

Then reboot the bridge as for the rename: over SSH or the SK's J15 console, with no TX or pulled-up RX on a PB2's header.

Retest: the controller shows the default name at once. After the reboot, check the board with the commands in [Check on a board](#check-on-a-board), then the PC's view.

A name over 64 bytes, or an empty one, gives that USB channel its default name.

Whatever the names, the USB channels and their order stay the same, so audio routing does not change.

## Check on a board

```sh
milan-bridge.sh cluster-names-path
cat "$(milan-bridge.sh cluster-names-path)"
tdm8-uac2.sh status | grep ch_names
```

On a Linux computer, `lsusb -v -d 1d6b:0104` shows each terminal's `iChannelNames` and the first channel's name. The input terminal points at `AVB In 01`, the output at `AVB Out 01`.

## The AVDECC side

The table gives PB2 indices.

On SK, Jack Out L and R are clusters 32 and 33. The later ones are 2 higher, up to `AVB Out 32` at 67.

On SK, Jack In is 68, and the output loopback's clusters are 69 and 70.

There is one stream port per direction. The [loopback's clusters](avb-loopback.md#clusters-per-board) are the last two of each port on both boards.

| AVDECC object | Default names | USB counterpart |
|---|---|---|
| `STREAM_INPUT` 0 to 3 | `AVB In 01-08` to `AVB In 25-32` | input channels, 8 per stream |
| `AUDIO_CLUSTER` 0 to 33, `STREAM_PORT_INPUT` 0 | `AVB In 01` to `AVB In 32`, then `Loopback In 01`, `Loopback In 02` | input channel n is cluster n - 1; none for the loopback's |
| `STREAM_OUTPUT` 0 to 3 | `AVB Out 01-08` to `AVB Out 25-32` | output channels, 8 per stream |
| `AUDIO_CLUSTER` 34 to 67, `STREAM_PORT_OUTPUT` 0 | `AVB Out 01` to `AVB Out 32`, then `Loopback Out 01`, `Loopback Out 02` | output channel n is cluster 33 + n; none for the loopback's |
| `STREAM_INPUT` 4, `STREAM_OUTPUT` 4 | `CRF In`, `CRF Out` | none: clock reference only |

The defaults come from `milan-linux/config/endstation_pb2_bridge.yaml` (`cluster_names`, the stream names, `crf_sink_name`, `crf_output`). The milan-fpga builder patch `0020-builder-cluster-names` reads them.

## The names file

| Item | Value |
|---|---|
| Path | `/var/lib/milan/cluster-names-<model>`, as `milan-bridge.sh cluster-names-path` prints it |
| Written by | milan-ctrld `-C` (`milan-linux/src/cluster_names.c`), at start and after each saved name |
| Read by | `tdm8-uac2.sh` with `TDM8_CHANNEL_NAMES=milan` (`uac2-milan.env`) |
| Format | 68 lines in cluster order: the 32 input names and the loopback's two, then the 32 output names and the loopback's two |
| Lines no USB channel takes | the loopback's (`TDM8_CHANNEL_NAMES_PORT_CHANNELS=32`, `TDM8_CHANNEL_NAMES_PORT_EXTRA=2`, `uac2-milan.env`) |
| SK-AM62B-P1 format | 71 lines: "Jack Out L" and "Jack Out R" before the input loopback names, "Jack In" before the output ones |
| SK lines no USB channel takes | the jack's three as well (`TDM8_CHANNEL_NAMES_EXTRA_INPUTS=2`, `TDM8_CHANNEL_NAMES_EXTRA_OUTPUTS=1`, set by the SK post-build) |
| Writes | a new file, synced, renamed over the old one |

Rules on reading:

- No file means the defaults. The first boot, and the first boot after updating from 4.0.1, have none.
- A file with another line count is another model's: the defaults, with a warning on the console.
- An empty line, or one over 64 octets, keeps that channel's default.
- If f_uac2 refuses the names, that direction gets the defaults; the gadget still comes up.

The file is per entity model, as the journal is. A slot with another model never takes these names.

## The loopback

The bridge is 32 × 32 on USB. Its loopback is between its AVB streams, not on USB ([the AVB stream-port loopback](avb-loopback.md)).

A controller maps a received stream channel onto "Loopback In", and "Loopback Out" onto a sent one.

4.0.3 had a USB loopback instead: input channels 33 and 34, "Loopback 01" and "Loopback 02". From 4.0.4 the computer has 32 input channels.

## iPhone and iPad

The `ios` USB profile keeps 32 × 32 on PB2 or SK. It marks the first two channels the iPhone sends as front left and right. It also accepts its sample-rate request.

The [gadget builder](../br2-external/board/common/rootfs-overlay/usr/sbin/tdm8-uac2.sh) sets both. Other computers were validated without the profile, so set it only for an iPhone or iPad.

Paste the `env_set` helper from [Change a setting](medium/settings.md#change-one-value), then run the line below. Run both over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)).

```sh
env_set TDM8_USB_PROFILE=ios && reboot
```

After the reboot, check it:

```sh
cat /sys/kernel/config/usb_gadget/g/functions/uac2.0/clk_set_cur
tdm8-uac2.sh status | grep chmask
```

The first line prints `1`. If the file is missing, the kernel lacks the patch and the profile was left out with a warning in the boot log.

What can break: write `ios` in lower case. Any other value stops the USB gadget at boot, and with it Ethernet and the AVB stack.

Then only an SK's serial console or [the card](medium/settings.md#fix-a-file-from-another-pc) reach the file. A PB2 has only the card ([No network left](medium/settings.md#no-network-left)).

Retest playback and recording on the iPhone or iPad, then on your other computers.

To keep the profile, run `env_keep` ([Keep a change](medium/settings.md#keep-a-change)).

Undo: in a new login, paste the [Settings commands](medium/settings.md#change-one-value) again, then run `env_undo && reboot`, the same way. The first line then prints `0`.

> **To be verified on hardware:** the profile on a current iPhone and iPad, and that a computer already paired sees no change ([#139](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/139)).
