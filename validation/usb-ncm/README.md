# USB-to-Milan NCM acceptance

The USB-to-Milan profile selects `TDM8_NET_FUNCTION=ncm`.

Other profiles keep ECM unless explicitly changed.

`TDM8_ECM=yes` remains the network enable flag; its two address variables and `TDM8_USB0_IP` retain their existing policy and private overlay overrides.

The builder requests the kernel-required `usb%d` name template and verifies the assigned interface is `usb0` before applying its IP policy.

The product, VID/PID and audio attributes are unchanged.

Both PB2 gadget builders read `VERSION_ID` from `/etc/os-release` before binding.
For a canonical numeric `MAJOR.MINOR.PATCH` with MAJOR below 4, the four
BCD nibbles hold two decimal digits each for minor and patch. Thus 3.96.28
gives `0x9628` and 3.96.5 gives `0x9605`. From MAJOR 4 to 9 they hold the
major, a one-digit minor and a two-digit patch: 4.0.0 gives `0x4000` and
4.1.0 gives `0x4100`. A missing, malformed or duplicate field, a minor or
patch above 99 (including 3.100.1), or a 4.x minor above 9 emits a
diagnostic and uses `0x0000`. Overflow never wraps. A failed descriptor write
stops setup before bind.

UAC2 is linked first, retaining interfaces 0, 1, 2 in the duplex profile.

NCM uses interfaces 3 and 4.

Never reorder the configuration symlinks.

No MS compatible ID is applied to audio: the UAC2 driver binds by class.

## Kernel/build integration

The pinned kernel already has `f_ncm` and `os_desc/interface.ncm`.

Its normal configfs `use`, `b_vendor_code` and `qw_sign` only implement OS 1.0, however.

`res/tdm8-pb2/apply-ncm-kernel.sh` applies `ncm-patches/` in order.

Patch 0001 adds an opt-in `use_ms_os_20` attribute, BOS platform capability and vendor-IN request handling at wIndex 7.

Patch 0002 adds an NCM `if_ctrl_name` attribute: the control interface's string (iInterface). The profile sets it from `TDM8_NCM_NAME`.

Patch 0003 moves u_ether's network work out of the USB completions into a threaded NAPI poll. The completions only queue each transfer. The poll then unwraps and delivers what came in (through GRO), frees what went out and wakes the transmit queue. Before, all of it ran in the USB controller's interrupt thread, on the playout's CPU, ahead of the audio's isochronous requests. `avb-irq.sh usbnet` places the poll's thread (`napi/usb0-*`) on `AVB_USB_NET_CPU`. Only `u_ether.ko` changes.

Patch 0007 keeps each paced request in a slot. Its completion takes no lock: it publishes the request, and the poll takes it under the link's own lock.

Once the link is gone, a request that comes back goes to its free list. The next connect counts it with the others, and disconnect frees it.

Patches 0008 to 0010 add `submit_cpu` to NCM (0009) and RNDIS (0010): a kernel thread on that CPU queues the paced requests. The profile sets 1 from `TDM8_NCM_SUBMIT_CPU`, the USB controller's interrupt CPU.

The queuing of the network's requests is then meant to take the USB controller's lock on CPU 1 only. A holder the audio's refill waits for would run at once there, by priority inheritance.

Each request then costs CPU 1 one wakeup of that thread: up to about 12 k a second each way with small packets at 50 Mbit/s.

The thread stops with the net device. Removing the function frees both.

Patch 0011 changes the USB controller's driver. Switching an endpoint off ends its transfer, and the driver then waited 1 ms with the controller's lock held. The audio's refill, which has about 375 us, waited too.

The host sets this off when it leaves the network interface, and so does `ip link set usb0 down` on the board. An endpoint without traffic waits as well: its transfer is started when it is enabled.

On a DWC_usb3 controller of revision 3.10a or later, the wait now ends when the command has completed, or after 1 ms. The AM62x has 3.30a or 3.30b by TI's manual (SPRUIV7D, `GSNPSID`). Others wait the full 1 ms.

The command's end shows only while the mode bit `GUCTL2.Rst_actbitlater` is set. Each start of the gadget (at boot, after a resume, at error recovery) resets the controller. By the manual that clears the bit, so the driver now sets it after every reset. Plugging the cable resets nothing. If it reads 0 all the same, the wait is the full 1 ms.

Limits:

- A Setup packet not taken yet can hold the command back for more than 1 ms. The driver then gives the network's buffers back too early, as it did before. While the mode bit is set, the kernel log now names the endpoint: `End Transfer still active after 1ms` ([#280](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/280)). With the bit clear, a silent log says nothing.
- On a board, search the kernel log for `End Transfer still active`, `end transfer failed` and `No resource`. The last one means that an endpoint was started again too soon.
- The bit counts for every End Transfer. When the host stops its playback or its recording, the driver takes the audio's requests back with the same command and reads the same bit, with the lock held. That now lasts until the command has completed, or for 5000 register reads; with the bit clear it ended at once. The other direction's refill waits for it.
- A more urgent thread can preempt the wait and lengthen it.
- Neither the bit after the gadget's start, nor the command's duration, nor the effect on the audio is measured on a board yet ([#273](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/273)).

Kernels after 7.3 change this path (`e616d91e0288`, `1338410c21a5`): with a kernel that has them, both the wait and `test-end-transfer.py` must be adapted. The test fails until then.

Patch 0012 changes the same driver. The controller fetches the data of all IN endpoints over one path to memory, in turn. TI's manual (SPRUIV7D, `GTXFIFOPRIDEV`) demands that isochronous and interrupt endpoints go first; the driver never did that. It now sets their bit when they are enabled and clears it when they are disabled. With the board's gadget:

| Bit | Endpoint |
|---|---|
| 1 (`0x02`) | audio feedback, while the host plays |
| 2 (`0x04`) | audio to the host, while the host records |
| 4 (`0x10`) | the network's notifications |

- Only DWC_usb3 controllers are changed; TI's manual covers no other.
- It is no cure for the lost packet of [#301](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/301): on a board, one came with the audio's bit set.
- It has run on a board in a 4.1.0 test image, together with patch 0013: no packet was lost there. What this patch adds by itself is not measured.
- Known, and older than the patch: after a failed start, the driver keeps an endpoint marked as enabled ([#306](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/306)). The next try then reports success without setting it up. Not seen on a board.

Patch 0013 prepares the controller for the host's next control request sooner ([#301](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/301)). Before, the driver handled the end of a request only after two threads had woken, and only then prepared for the next one. A host's next request can come 13 to 17 µs later.

Now the thread that starts a request's last step, the status stage, stays for its end, up to 50 µs. An end that comes later is looked for after each event in hand. A reset, or another event of the control endpoint that came first, is still handled first.

```mermaid
flowchart LR
    S[Status stage started] --> W{Ends within 50 µs?}
    W -->|yes| A[Prepare for the next request at once]
    W -->|no| L{Seen after an event in hand?}
    L -->|yes| A
    L -->|no| T[In its turn, as before] --> A
```

Limits:

- The time is `DWC3_EP0_STATUS_WAIT_US` in the patch. A longer wait serves slower hosts; the driver's lock is held longer.
- **A slow host can cost an audio packet.** If it ends its requests after about 40 µs or later, and one turn of the audio playout is late as well, the audio's next packet can miss its time. Beyond 50 µs, each request also costs the full wait and gains almost nothing.
- By calculation, the driver then comes to it after 386 µs at worst, and it has 375 µs. Without the patch it is 276 µs; with a host whose ends come within 32 µs, as on the computer tried, 308 µs.
- The wait makes an unprepared controller rare, not impossible: the playout can cut in. In the runs, 0.3 % of the requests still found it unprepared for 100 µs or more; without the patch it was 43 %.
- On a 4.1.0 test image, 0 audio packets were lost in 1951 bursts of control requests and 1163 openings of the playback. An image without the patch lost 11 packets in 2020 bursts the same day. Those losses came in only 4 events, so these runs alone do not prove the difference.
- Tried with one computer, at high speed. Not shown: a second host, a hub, a bus reset, suspend, full speed, SuperSpeed.
- The wait runs at every speed. At full speed the ends probably come too late for it.
- On a kernel without PREEMPT_RT the wait runs with interrupts off on that CPU. This project ships PREEMPT_RT only.
- Tracing changes what it shows: with dwc3's trace events on, each look of the wait writes a line. The event of an end handled early appears in the trace only at its turn; what is done for it appears before that.

Patch 0014 brings the USB link back when the controller has lost the host at a reset of the port ([#341](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/341)). In place of the reset, the controller then reports an erratic error every 4.4 ms, and nothing else. The driver ignored that, and USB was gone until somebody intervened.

After 64 such errors in a row, the driver now disconnects from the host and connects again. In the losses seen, that takes some 280 ms.

```mermaid
flowchart LR
    E[Erratic error] --> N{64 in a row, no other event?}
    N -->|no| W[Wait]
    N -->|yes| M{Fewer than 3 restarts in the last 60 s?}
    M -->|no| W
    M -->|yes| R[Disconnect, connect, one line in the log]
```

- **A link that works is not touched.** A reset, a request or a packet of any stream between two errors starts the count again. So does a pause of more than 50 ms: a stray error now and then never adds up.
- A healthy reset leaves room for 49 errors at most, if the host holds it for 200 ms. The traced ones had none.
- Switching USB off or on by hand waits for a restart that is under way.
- The interrupt thread only asks for the restart and goes on. The restart runs at normal priority. While it stops the transfers it holds the driver's lock, as at any disconnect.
- The kernel log has one line for each: `no bus reset but erratic errors: disconnected (0) and connected (0), time 1`. The numbers in brackets are error codes. The last one counts the restarts asked for since the boot; one that a reset made needless has a number but no line.
- To change it: `DWC3_ERRATIC_ERRORS_MAX`, `DWC3_ERRATIC_GAP_MS`, `DWC3_ERRATIC_RESTARTS` and `DWC3_ERRATIC_PERIOD_MS` in the patch. Below 50 errors, a long healthy reset full of errors could set it off.

Limits:

- What it did on a board stands in [#343](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/pull/343). By hand, the same disconnect and connect brought the host back in every loss it was tried in.
- **A loss while sound plays or is recorded.** The patch was written for losses with no sound open. An open sound stream that still gave events then would start the count again each time, and the board would stay lost as before.
- It does not prevent the loss: the host sees the board leave and come back, and a sound that was playing stops.
- Why the controller sees erratic errors is not known. Keeping the USB PHY from its sleep (`snps,dis_u2_susphy_quirk`) did not prevent them.
- It is not known whether a pulled plug, a charger or a sleeping computer causes them. If one does, the board restarts USB 3 times a minute for as long as that lasts.
- Mainline, linux-next and TI's 6.12 kernel ignore the event.

`res/tdm8-pb2/apply-uac2-kernel.sh` then applies `uac2-patches/`. Its 0001 adds f_uac2's `c_req_number`: the requests queued on the host-to-board endpoint alone. The profile sets 16 from `TDM8_OUT_REQ_NUMBER`; the board-to-host endpoint keeps `TDM8_REQ_NUMBER`.

The PocketBeagle build's `shim` step applies both.

Custom builds bypassing `shim` must patch their kernel build tree explicitly. Merge the NCM gadget/host symbols from `res/kernel/bosphorus_am62x_defconfig`.

Rebuild the kernel and matching modules, then stage them together with the new rootfs.

The extension projects compatible IDs from the existing per-function table, using interface numbers assigned at bind.

It rejects extended properties rather than silently omitting them, and supports no alternate enumeration.

It is disabled by default and leaves OS 1.0 available when enabled.

The gadget builder refuses an NCM setup if the kernel lacks the new attribute.

With `TDM8_NCM_NAME` set, it also refuses a kernel lacking `if_ctrl_name`, before binding.

Windows still names the adapter after its in-box INF ("UsbNcm Host Device"). Only a signed INF of our own changes that.

**Private overlays:** if they replace `/etc/avb/uac2-milan.env`, add `TDM8_NET_FUNCTION=ncm` there too, preserving the existing addresses, serial, audio settings and product string. Keep its `usb-net.env` line too: it reads the owner's RNDIS selection (docs/integrator/usb-rndis.md).

Inspect the final assembled rootfs, not only the public source profile.

Deploy through the normal next-boot image process; these tests do not require restarting a live gadget.

## Desk tests

From the BSP root, with an isolated patched kernel tree:

```sh
res/tdm8-pb2/apply-ncm-kernel.sh /path/to/kernel
res/tdm8-pb2/apply-uac2-kernel.sh /path/to/kernel
validation/usb-ncm/selftest.sh /path/to/kernel /path/to/new-results
```

No root or USB access is used.

The production shell builder runs against a regular-file configfs emulator with all system paths redirected and all hardware commands stubbed.

A second emulated kernel lacks `if_ctrl_name`: the builder must stop before binding.

Scratch output is retained.

The C test compiles the actual kernel descriptor serializer with ASan/UBSan and host stubs.

It checks short and oversized reads, wrong recipient/direction/index/value, function scope, invalid configuration and buffer limits.

The Python parser checks the resulting bytes independently and rejects eight mutations.

`test-end-transfer.py` compiles the driver's reset and endpoint-disable functions against a model of the controller, for an OUT and an IN endpoint. After the gadget's start, it checks:

- no buffer is given back before the controller is done, unless 1 ms is over;
- the wait is no longer than the command, if the mode bit is set;
- the wait is the full 1 ms if the bit reads 0;
- the warning comes when it should, and only then;
- a stop with the completion interrupt holds the lock no longer than the command, or 5000 register reads.

The model has no lock, no second CPU and no real timing.

`test-tx-priority.py` compiles the driver's functions that enable and disable an endpoint, and takes them through a host's connect, recording, playback and reconnect. After each single step it compares the registers with what was asked for: exactly the periodic IN endpoints have their priority bit, each by the number of its own FIFO, and other cores' register is left alone. It cannot show what the controller does with the bits.

`test-ep0-status.py` compiles the driver's event loop and control endpoint functions against a model of the controller. It ends the status stage at different times and places of the event buffer, and checks:

- the next SETUP is prepared at once if the stage ends within the wait;
- a reset, or another event of the control endpoint that came first, ends the wait and is handled first;
- the end of a status stage is handled once, ahead of its turn if it came in time; every other event once and in its order;
- the controller's interrupt stays masked for the whole batch, and a broken event count is not used.

It says nothing of how soon a real host ends a status stage, nor of what the driver does after a reset.

`test-erratic-errors.py` compiles the driver's event dispatch and its restart against made-up streams of events, with the times of a traced loss. It checks:

- one disconnect and one connect after 64 erratic errors in a row, and none after 63;
- none in healthy resets, at a suspend and a disconnect, or with one packet of a stream after each 63 errors;
- none for errors that come one now and then, 51 ms apart or a minute;
- at most 3 restarts in any 60 s;
- none if a reset came, or the driver's own recovery took over, before the restart began;
- the state the user wants, when USB is switched off, or off and on, during a restart;
- a loss without any reset before it, while the board is configured;
- the errors of both steps in the log line;
- no restart left over when the driver goes, and a new count when it comes back.

It cannot say whether a disconnect brings a real host back.

`fixtures/pre-ncm.json` came from the unmodified builder: the checker rejects it.

`fixtures/ncm-ms-os-20.json` combines the changed builder's configfs dump with the patched kernel serializer's BOS and control-response bytes.

These are **desk fixtures, not a physical USB capture**.

The baseline failure log is in the private handoff.

To check a fixture:

```sh
python3 validation/usb-ncm/check-descriptors.py fixture.json
```

Device acceptance needs a read-only configfs export with the same `files` keys. Confirm function bind order using `lsusb -v`.

Retain actual BOS and OS 2.0 bytes from a host enumeration capture.

Put the complete BOS response in `bos_hex`, the 8-byte setup request in `setup_hex`, and the vendor request's data response in `ms_os_20_hex`.

Use the full 46-byte read, not its preliminary short read.

`lsusb -v` shows BOS but does **not** by itself prove the vendor response; capture that response with USBPcap/usbmon or a host read-only control transfer.

Retain the raw capture privately.

Confirm the NCM IAD/control interface is class 02/subclass 0d, its data interface class 0a, and the CDC NCM functional descriptor is present.

## Linux host acceptance (board test)

The host needs `CONFIG_USB_USBNET` and `CONFIG_USB_NET_CDC_NCM` (built-in or modules); `cdc_ncm` should load from the USB modalias.

An ECM-only explicit module list needs `cdc_ncm` added.

Do not unload `cdc_ether`: other links may still need it.

Keep the existing host MAC-matched static address profile.

Find the actual interface by its provisioned host MAC and USB path, then run:

```sh
validation/usb-ncm/check-linux-host.sh HOST_NETDEV DEVICE_CONTROL_IP [NCM_NAME]
```

Give the profile's `TDM8_NCM_NAME` as `NCM_NAME`: the host's sysfs must show that string for the NCM control interface.

Repeat on each Linux host role, including a peer board when it is actually a USB host.

A board merely serving as an Ethernet peer is not exercising `cdc_ncm`.

Read `lsusb -t`/`ethtool -i` for the bound driver and `lsusb -v` for the NCM/audio layout.

Test ordinary MTU 1500 unicast and AVDECC multicast in both directions with the control bridge enabled.

Re-run the bit-exact USB soak under control traffic: NCM changes the bulk transfer path and batching.

Desk tests and compilation do not establish link or audio performance.

See [Windows acceptance](WINDOWS.md) for laptop checks and source references.

## NCM bulk pacing

Build the kernel with the bridge NCM patches. In a disposable Linux VM with
`dummy_hcd`, `cdc_ncm`, configfs, network namespaces and veth, install the
the bridge overlay's `usb-net-priority.sh` and both `usb-net-*.bpf` files in their
normal locations. Apply the test-only bulk/dummy-hcd-meter.patch to the guest kernel source, build its dummy HCD module, and load it with ref_mbps equal to the rate under test in a fresh guest. Mount configfs and run as root. The test discovers the
host half of its own NCM function by MAC and binds only to `dummy_udc.0`.

```sh
cd validation/usb-ncm/bulk
cc -O2 -Wall -Wextra -Werror markers.c -o markers
cc -O2 -Wall -Wextra -Werror gso-priority.c -o gso-priority
cc -O2 -Wall -Wextra -Werror rt-probe.c -o rt-probe
mkdir run50
./run.sh run50 50
python3 grade.py run50
```

Repeat in a fresh VM with `run2 2` to exercise a lower configfs setting.
The grader can run on the build host if the VM lacks Python. It checks TCP
receiver goodput, gadget byte counters, control delivery in both directions
and captured frame order during saturation. Capture directories survive
the test. Single-direction TCP and 64-byte unlimited UDP exercise both
endpoints. The independent HCD meter tracks the maximum byte excess above
the configured slope across every interval of bulk copies, in each direction.
The allowed excess is one request. The 2 Mbit/s run also captures ADP sent
during a 32-segment UDP send. Only one selected datagram may precede it.
The VM also exercises close/open and USB unbind/rebind. The fake-configfs
and serializer selftests require a C compiler, zlib development headers and Python.

With three vCPUs, repeat in separate boots with a fresh output directory
and a third argument of `rt-spin` or `rt-duty` at 50 Mbit/s. These rows
pin gadget NAPI at FIFO 20 and contend for CPU 0 at FIFO 2. They check
all 1,100 AECP markers both at dequeue and on host receipt, and bound p99
at 50 ms. The host receiver signals readiness before the hog starts.

## Paced links: lifecycle and submit thread

`paced/lifecycle.sh` runs the paced links through their life on `dummy_hcd`, with lockdep, KASAN and kmemleak where the kernel has them. Build a guest kernel with the bridge NCM patches, `dummy_hcd`, the NCM, RNDIS and ECM functions, and the `cdc_ncm`, `rndis_host` and `cdc_ether` host drivers. Boot it in a disposable VM with configfs mounted, iproute2 and Python, and run as root:

```sh
mkdir run
validation/usb-ncm/paced/lifecycle.sh run ecm ncm:1:5
```

Then run `ecm ncm:-1:5`, `ecm rndis:1:5` and `rndis:-1`, each in a fresh boot. Build the guest kernel with `CONFIG_LOCKDEP_CHAINS_BITS=18`.

Lockdep has too few chains at 16: it switches itself off partway through a case, and the dmesg check fails. Even at 18, run at most two cases in one boot.

A case is `function:submit_cpu:bulk_mbps`. An empty `submit_cpu` leaves the attribute alone, for a kernel without it. Put an uncapped case first (here `ecm`): the cap's floor is judged against it.

Apply the test-only `paced/dummy-hcd-late-giveback.patch` to the guest kernel as well. At the host driver rebind, `dummy_hcd` then gives the queued requests back 10 ms after the function's disconnect returned, as dwc3 does when it delays an End Transfer. Without the patch, the run says so and they come back at once.

Each case checks:

- the attribute: -1 at first, a CPU out of range refused, refused while linked, writable again once unlinked, and a link after the rewrite running on the new thread;
- `u_ether/<cpu>` at SCHED_FIFO 1 on that CPU, running under traffic, and gone with the function;
- verified TCP both ways with small UDP beside it, steady, after five interface downs and ups, a gadget unbind and bind, a host driver unbind and bind, an unplug (the root hub unbound and bound) and a host suspend attempt;
- without a `bulk_mbps`, one transfer alone each way uncapped, the reference for the cases after it;
- with a `bulk_mbps`, one transfer alone each way at most at the cap, and at least 70 % of it when an uncapped case in this boot ran at twice the cap or more: headers take about 5 %, and a late refill gets no credit. A slower VM, as on a loaded host, gets "floor not judged" and its rate.

After the last case, dmesg must hold no BUG, WARNING, lockdep or KASAN report, and kmemleak no object allocated through the gadget's network. The results are in `run/result.txt`; the exit status is 0 only when every check passed.

If a link stops with the host at `NO-CARRIER` and the gadget `LOWER_UP`, the result says the host's `usbnet` missed the link-up. The fault is on the host side, not in the gadget.

`__handle_link_change()` can lose a link-up that lands while it runs. In a VM about 1 unplug in 200 hits it, with or without the submit thread.

`dummy_hcd` gives every request back at once and has no controller lock or interrupt threads. The run shows locking and lifetime on its orderings, not timing on the board.
