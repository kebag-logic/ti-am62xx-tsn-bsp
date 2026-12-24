# Build and deploy one piece

**Level: Developer**

Change one file, build only that piece, and try it on a running board. Nothing is written to the card: a reboot undoes it.

```mermaid
flowchart LR
    Script[Edit a script] --> Syntax[Syntax check]
    C[Edit daemon source] --> Build[Build the three Milan programs]
    Syntax --> Mount[Temporary bind mount on the board]
    Build --> Mount
    Mount --> Activate[Run it, or restart the stack]
    Activate --> Verify[Check the change]
    Verify --> Reboot[Reboot: the board is as before]
```

*The loop. A lasting change needs a new image: [Build your own card](build-image.md).*

Start on a [prepared build host](host.md), in the repository root, with a board that passes [First sound](../entry/first-sound.md).

Use SSH or the SK's J15 console. On a PB2, disconnect TX and any pulled-up RX before a deploy, a rollback or any reboot.

Keep ground connected until power is off ([why](../entry/first-boot.md#the-serial-adapter-optional)).

## Two names to set

Here `BOARD` names the board's profile: `pb2`, `sk` or `myir`. The `make dev-*` and `deploy-*` targets read it that way.

`HOST` names the board for the `deploy-*` targets: an SSH alias that logs in as root, such as the `bosphorus` [shortcut](../entry/first-boot.md#a-shortcut-for-later).

The release scripts read `BOARD` as an SSH alias instead. Leave it unset for them ([release boundary](#release-boundary)).

## Example 1: a script

The status line of the clock daemon's script gets a marker. One board, the PB2, all the way through.

Edit `br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-gptp.sh`. In `status()`, change the running line to:

```sh
echo "flexptpd: running, test build (pid $(cat "$PIDF"))"
```

Check the syntax, then send the file to the board:

```sh
make dev-overlay BOARD=pb2 FILE=usr/sbin/avb-gptp.sh
make deploy-overlay BOARD=pb2 FILE=usr/sbin/avb-gptp.sh HOST=bosphorus
```

The first runs `sh -n` on the file and prints which file goes where. The second ends with a line that starts `temporary mounts:` and says `(reboot to undo)`.

See it on the board:

```sh
ssh bosphorus avb-gptp.sh status
```

The first line now says `running, test build`. A script takes effect the next time it runs: no restart needed.

Undo it: reboot the board, run the same status command, and see the original line. Then remove your test line from the file.

`git checkout -- br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-gptp.sh` does it too, but only for a file that was clean before: it drops every change in it.

The SK takes the same script from the PB2 overlay. With `BOARD=sk`, `dev-overlay` looks in the SK overlay first, then the PB2 one.

## Example 2: daemon code

`milan-dp` gets one more output line. This rebuilds and restarts the Milan stack: plan a short stop of all streams.

Edit `milan-linux/src/milan_dp.c`. After the `printf` that prints `writer_pid=`, add:

```c
printf("dev_note=test\n");
```

Test it on the build host first: `make sim` builds the programs natively and runs the loop, which reads `milan-dp`'s lines. It ends with `loop: PASS`.

Then build the board's three programs. Export one `BR_OUT` for both steps: the container and the host have different defaults.

```sh
export BR_OUT="$PWD/../buildroot-dev-bb_pocketbeagle2_avb"
tools/in-container.sh make dev-milan BOARD=pb2
make deploy-milan BOARD=pb2 HOST=bosphorus
```

The first build in a new `BR_OUT` also builds the cross toolchain and the dependencies: allow tens of minutes. Later builds take seconds to minutes.

`deploy-milan` sends `milan-ctrld`, `milan-mediad` and `milan-dp`, then runs `/etc/init.d/S95avb restart`. The restart can take `eth0` down for a moment.

So an SSH session over Ethernet can drop. For this step, set `HOST` to an SSH alias for the USB address ([A shortcut for later](../entry/first-boot.md#a-shortcut-for-later)), or wait and log in again.

`HOST` takes an alias name only, not a raw address with `%`.

Check it:

```sh
ssh bosphorus milan-dp | grep dev_note
```

It prints `dev_note=test`. Then repeat the checks of [First sound](../entry/first-sound.md): the streams must run again after the restart.

Undo it: reboot the board, and `milan-dp` prints no `dev_note` line. Remove the added `printf`, or run `git checkout -- milan-linux/src/milan_dp.c` if the file was clean before.

The exported `BR_OUT` stays in this shell. Before an [image build](build-image.md), open a new shell or set the image's own `BR_OUT`.

### What the Milan deploy does not carry

Only the three programs travel. A changed entity profile, `milan-linux/scripts/milan-bridge.sh` or any other file stays as the image has it.

An edit there seems to do nothing after `deploy-milan`. Build an image for those ([Build your own card](build-image.md)), or deploy a script with `deploy-overlay` when it is an overlay file.

Rebuild in a new `BR_OUT` after a change to the defconfig or to a package's patches. Buildroot does not redo work an output folder has done.

## Other pieces

| Piece | Build | Deploy | Takes effect |
|---|---|---|---|
| A shell script in an overlay | `make dev-overlay BOARD=pb2 FILE=usr/sbin/avb-gptp.sh` | `make deploy-overlay`, same arguments, plus `HOST=` | its next run |
| The Milan programs, PB2 or SK | `make dev-milan BOARD=pb2` | `make deploy-milan BOARD=pb2 HOST=bosphorus` | at once: the stack restarts |
| The clock daemon, PB2 or SK | `make dev-flexptpd BOARD=pb2` | `make deploy-flexptpd BOARD=pb2 HOST=bosphorus` | at once: the stack restarts |
| One file of a package | `make dev-pkg BOARD=pb2 PKG=ethtool` | `make deploy-pkg BOARD=pb2 PKG=ethtool FILE=usr/sbin/ethtool HOST=bosphorus` | its next run |
| One kernel module, after `make dev-kernel` for that board | `make dev-module BOARD=sk MODULE=drivers/net/usb/r8152.ko` | `make deploy-module`, same arguments, plus `HOST=` | its next load |
| The kernel or a device tree | `make dev-kernel BOARD=pb2` | on the spare slot: [Try a kernel](deploy-kernel.md) | after a boot of that slot |

Use the same board and file for the build and the deploy. Build the packages, the Milan programs and the clock daemon in the [container](../build/container.md), with `BR_OUT` exported as above.

A module deploy also needs the board to run a kernel of the built release, as `uname -r` shows: otherwise it stops with `kernel mismatch`.

For the SK try `FILE=usr/sbin/sk-jack-mixer.sh`; for MYIR, `FILE=usr/sbin/setup-uac2-gadget.sh`. MYIR has no Milan or clock daemon package profile.

`dev-milan` rebuilds `milan-bridge` for both profiles. Under `per-package/milan-bridge/target/` in `BR_OUT`, the PB2's programs are in `usr/sbin`, the SK's in `usr/share/board/sk-am62b/usr/sbin`.

The developer targets rerun the package's configuration to record its installed files. A plain `make ethtool-rebuild` can leave an empty file list, and then the deploy refuses the file.

For a quick clock-daemon experiment, edit the extracted source under `build/flexptp-gptp-*/linux` in `BR_OUT`. Keep lasting patches in the [package](../../br2-external/package/flexptp-gptp): a rebuild alone skips patch application.

## Which file do I edit?

| Change | PB2 with Ethernet Cap | SK-AM62B-P1 | MYIR MYD-AM62x |
|---|---|---|---|
| Select build script, default DT, PHY, defconfig, overlay and board identity | [pb2.conf](../../boards/pb2.conf) | [sk.conf](../../boards/sk.conf) | [myir.conf](../../boards/myir.conf) |
| Change device wiring | [Ethernet Cap DTS](../../res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dts) | [USB bridge DTS](../../res/tdm8-sk/k3-am625-sk-usb.dts) | [TDM8 nodes](../../res/tdm8/k3-am625x-myd-6254-tdm8.dtsi) injected into the vendor blob |
| Change kernel preparation | [PB2 phases](../../build-tdm8-uac2-pb2.sh) | [SK phases](../../build-tdm8-uac2-sk.sh) forward kernel work to PB2 | [MYIR phases](../../build-tdm8-uac2.sh) |
| Select packages | [Shared defconfig](../../br2-external/configs/bb_pocketbeagle2_avb_defconfig) | Same | [MYIR defconfig](../../br2-external/configs/myir_am62x_avb_defconfig) |
| Change startup or audio defaults | [PB2 overlay](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay) | PB2 base plus [generated board data](../../br2-external/board/ti-sk-am62b/post-build.sh) and [jack setup](../../br2-external/board/ti-sk-am62b/rootfs-overlay/usr/sbin/sk-jack-mixer.sh) | [MYIR overlay](../../br2-external/board/myir-am62x/rootfs-overlay) |
| Change the entity | [PB2 profile](../../milan-linux/config/endstation_pb2_bridge.yaml) | [SK profile](../../milan-linux/config/sk-am62b/endstation_sk_am62b_bridge.yaml) | Pending port |

The [shared overlay](../../br2-external/board/common/rootfs-overlay) supplies the gadget script. Edit [Milan source](../../milan-linux/src) for daemon logic. Regenerate changed profiles with the [generator](../../milan-linux/tools/gen-config.sh).

See the [configuration map](../build/config-map.md) for kernel settings and [shared helpers](../../scripts/lib/board-build.sh) for compilation and staging.

## How a deploy works

The deploy packs the named files only and sends them over SSH. On the board, [`dev-remote.sh`](../../tools/dev-remote.sh) first checks that the board is the profile's board.

Each file goes to a folder under `/run` and is bind-mounted over the existing file of the same path. The file on the card stays as it was.

A second deploy adds another mount on top. A reboot drops them all. Only a regular file that exists already can be replaced.

## Impact

**What can break.** A Milan or clock deploy stops every stream while the stack restarts.

If the restart fails, the deploy removes its own mounts and restarts the stack. Mounts of an earlier deploy stay: those programs come back, not the image's, until a reboot.

A program that starts but misbehaves stays until a reboot.

A module mount changes the next load only; the loaded module keeps running. Never unload an active audio driver.

The temporary programs assume the image's data and settings. A changed profile, library or generated SK configuration needs a whole image.

**What to retest.** The check of the change itself, then [First sound](../entry/first-sound.md). After a Milan or clock deploy, also compare `milan-dp` and `milan-dp -g` with a [baseline](../medium/README.md#save-a-baseline).

**How to undo.** Reboot the board. Then remove your edit in the checkout, or keep it for an image build.

## Release boundary

Use a fresh checkout and fresh Buildroot output for [release builds](../build/reproducible-build.md). Leave `BOARD` unset. Existing release scripts interpret it as an SSH destination.
