# Documentation

**Level: Entry**

The guides come in three reading levels: pick the one for your job today. Each page names its level under the title.

```mermaid
flowchart TD
    Home[Repository README] --> Start[Start here]
    Start --> Use[Entry: hear a peer]
    Start --> Update[Entry: update and recover]
    Use --> Tune[Medium: change one setting]
    Tune --> Build[Developer: change one file and rebuild]
    Build --> Reference[Component and test references]
    Use --> Help[Help by symptom]
    Update --> Help
```

*The reading map. Most people stop after the Entry level.*

In the Entry guides, each command block says where it runs: on the **PC**, on the **board** or on the **build host**. Build host commands run from the repository root.

Words are explained in the [glossary](glossary.md).

## Entry: use it

You have a board and want sound. No BSP build is needed. On Linux, the PC's USB tools come from the release's "Source code" archive, as [Linux PC](linux-hosts.md#log-in-over-usb) shows.

| Order | Page | You end with |
|---|---|---|
| 1 | [Start here](start-here.md) | the right board, cables and files |
| 2 | [Flash the card](FLASH.md) | a verified microSD card |
| 3 | [First boot](entry/first-boot.md) | a login, a new password and a healthy slot |
| 4 | [Windows PC](windows-hosts.md) or [Linux PC](linux-hosts.md) | the PC sees the sound card and the network link |
| 5 | [First sound](entry/first-sound.md) | audio from the PC heard on another Milan device |
| 6 | [How it works](integrator/product.md) | one sample followed from the PC to the network and back |
| Update | [Update safely](build/safe-update.md) | a new version installed, with the old one kept |
| Recover | [Recover](entry/recover.md) | a working board after a bad update |
| Help | [Help](entry/help.md) | the first failed check, or a good problem report |

## Medium: change one setting

You change a setting on a working board and can undo it. Start at [Change one setting](medium/README.md): it saves a baseline first.

| Page | Change |
|---|---|
| [Settings files](medium/settings.md) | a value in `local.env`, and which file wins |
| [Owner provisioning](owner-provisioning.md) | identity, SSH keys, network and hostname on `/data` |
| [Channel routing](medium/routing.md) | which PC channel goes to which stream channel |
| [USB audio names](usb-names.md) | rename a USB channel |
| [The AVB stream-port loopback](avb-loopback.md) | return a received channel to the network |
| [SK headphone jack](medium/sk-jack.md) | play a stream on the SK's jack, or send its microphone |
| [Latency](medium/latency.md) | the USB request depth, 8 or 6 |
| [USB network](medium/usb-network.md) | the USB link's addresses |
| [USB network on Windows: RNDIS](integrator/usb-rndis.md) | switch the USB network function for a Windows PC without NCM |
| [Live numbers](manager/live-numbers.md) | read the board's health numbers |
| [Milan counters](manager/milan-counters.md) | read the network counters |
| [Runtime diagnostics](runtime-diagnostics.md) | turn the diagnostics mode on and off |
| [Audio tracing](audio-tracing.md) | turn the audio tracing on and off, with the USER button or a command |

## Developer: modify and rebuild

You change the software, rebuild a piece or a card, and test it. Start at the [Developer guide](developer/README.md).

| Order | Page | You end with |
|---|---|---|
| 1 | [Prepare a build host](developer/host.md) | a checkout and a checked build host |
| 2 | [Run the bridge without a board](developer/simulation.md) | a passing loop on the PC |
| 3 | [Build and deploy one piece](developer/build-one-piece.md) | one change on a running board, undone by a reboot |
| 4 | [Try a kernel or device tree](developer/deploy-kernel.md) | a kernel on the spare slot, and the way back |
| 5 | [Build your own card](developer/build-image.md) | a bench card with your own signing pair |
| 6 | [Offline tests](developer/offline-tests.md) and [CI](developer/ci.md) | the checks a pull request must pass |

The [Developer guide](developer/README.md) also lists the component references, the debugging pages and the [findings](findings/README.md).

The [Integrator guide](integrator/README.md) covers porting and image composition; [Related projects](related-projects.md) the outside projects; the [diagram sources](diagrams/render.sh) regenerate the figures.

## Placeholders

Uppercase names in commands stand for values of your own setup; replace them before running a command.

| Placeholder | Stands for |
|---|---|
| `BOARD` | an ssh host alias that reaches the board; `BOARD` is the variable the `build-tdm8-uac2*.sh` scripts read for their live-board phases (default `pb2`, `sk` or, for the MYIR board, `board`). Two other meanings: `./build.sh` takes an uppercase loader selector, the developer targets a lowercase profile ([three kinds of board name](build/config-map.md#three-kinds-of-board-name)) |
| `TARGET` | another ssh host alias for the board, in a command that names it directly |
| `ETH0_ADDRESS` | the board's address on Ethernet, as your router's DHCP list shows it |
| `USB0_ADDRESS` | the board's address on the USB gadget network link usb0 |
| `PREFIX` | the prefix length of that address's IPv4 subnet, such as `24` |
| `KERNEL_DIR` | a Linux tree with the BSP's kernel patches applied |
| `FLEXPTP_DIR` | a clone of the flexPTP fork that holds the pinned revision |
| `USB_SERIAL` | the board's USB serial number, as `host/linux/check.sh` prints it |
| `NEWDIR` | a directory that does not exist yet, for test receipts |
| `X.Y.Z` | the release version from the VERSION file |
| `BUILD` | a release's full build ID, `X.Y.Z+` and 12 characters of its commit, as its release page names it |
| `YOUR_KEY` | the RAUC signing key of the release certificate, a PEM file; a bench card uses a pair of its own |
| `PR_NUMBER` | the number of the pull request under test |
| `LOADER_DIR` | a directory holding the release's three pinned loaders, `tiboot3.bin`, `tispl.bin` and `u-boot.img` |
| `SK_LOADER_DIR` | the same for the SK-AM62B-P1's loaders, in a folder of its own, as [`sk-loaders.sha256`](../res/sdcard/sk-loaders.sha256) lists them |
