# Changelog

**Level: Entry**

## 4.1.1 (unreleased)

Hosts see USB device revision 41.01 (`0x4101`).

### The Ethernet Cap's device tree

- A new card finds the fitted Ethernet Cap by its PHY's ID and boots that cap's tree ([which tree](docs/network/two-phys.md#which-tree-a-card-boots)). The choice of rev D is untested on hardware.
- A card written with 4.1.0 or older keeps its boot script when it is updated.
- For rev D, write such a card anew, or set `pb2_dtb` by hand once both slots hold that tree ([how](docs/network/two-phys.md#name-a-tree-by-hand)).
- A named device tree that does not load, or has a wrong header, no longer stops the boot of a new card: it takes the default tree.
- A device tree for the Ethernet Cap rev C, named by hand. One cap has run: it links at 1000 Mb/s. Audio on it is not tested yet.

### Ethernet link and PHY

- One missed MDIO read as the link changes no longer stops a DP83867 until eth0 is reopened ([how](docs/link-policy.md#a-missed-read-that-looks-like-a-fault)). Shown on a model, not on a board.
- A late word that shows a master/slave fault without the partner's offer of 1000 Mb/s no longer stops it either. Shown on a model.
- Some late words still do ([which](docs/link-policy.md#a-missed-read-that-looks-like-a-fault)).
- At start, a missed read of the DP83867's register 9 is no longer written back. It could select a test mode of the chip ([how](docs/link-policy.md#the-training-at-probe-and-register-9)). Shown on a model.
- An RTL8211F's RGMII delays, and each bit that its set-up may change by a bad read, are read back twice before eth0 opens ([how](docs/integrator/porting-rtl8211f.md#what-the-driver-adds)). Untested on hardware.
- One bad read of a polled RTL8211F no longer drops a steady link or gives it a wrong speed ([how](docs/integrator/porting-rtl8211f.md#a-bad-read-does-not-change-the-link)). Untested on hardware.
- Two ends that want the same role, master or slave, no longer stop an RTL8211F's port: the link comes once one end is set right. Untested on hardware.

### Stopping the audio service

- With diagnostics on, `milan-mediad` took up to 9 s to end: its last thread gave the memory back on CPU 0, which is full at a stop.
- It now does so on the talker's CPU ([a stop](docs/traffic-priority.md#a-stop)).
- On a board, a helper that moved that thread cut five stops from 5.2 to 9.2 s down to 0.6 to 1.3 s.
- This code itself was not run on a board.
- A stop now waits 3 s by the clock before it kills a daemon. On a full CPU it could wait 30 s.
- A daemon that has ended is not waited for or killed, also before `init` has cleared it.

### gPTP

- The kernel waits after each PTP timestamp it takes from the Ethernet chip's queue, as the chip's manual asks. Before, one could be read twice or be lost.
- This is mainline's own patch, merged after kernel 7.4. The fault was read from the code, not seen on our board.
- When our clock steps in the middle of a link delay exchange, that exchange is dropped. Before, its link delay was wrong by half the step, the neighbour's or ours.
- After a step, a neighbour that asks every 100 ms or less often loses at most one answer, and those under way.
- A step of the clock is now a line in `/var/log/flexptpd.log`, also with the diagnostics off: ten at once, then one a minute ([how to read it](docs/developer/tools.md#flexptpds-log-a-step-of-the-clock)).
- Every user can read the gPTP status block, also when flexptpd starts under a narrow umask.

### Telemetry

- New: `milan-dp -t` prints the media threads' timing windows and the kept fault records in a shell on the board ([how to read it](docs/developer/tools.md#milan-dp--t-the-media-threads-timing)).
- Without a reading of now it prints the reason and ends with status 1.
- New: the dashboard "5. Timing" draws a choice of these figures ([dashboards](host/telemetry/dashboards/README.md)).
- New on the page: whether the talker's and the listener's threads still report. The dashboard draws no rate of one that stands still.
- All of it needs the [audio tracing](docs/audio-tracing.md) on. No media thread changed.
- The telemetry page shows an ended media service as down from its next reading on, also while its parent has not cleared it yet.
- With the audio tracing on, the page now has the media counters. In 4.1.0 it showed them as down while the audio ran.
- The timing windows no longer depend on how the tracing was switched on. A one-line `ssh BOARD avb-tracing on` hid them before.
- A block that the page's program may not read counts as down, not as absent.
- With the audio tracing on, late slots are among the timing figures, as `late_send`. `milan_talker_late_total` and the media events need the diagnostics ([figures](milan-linux/telemetry/README.md)).
- The page no longer shows a rate of 0 for a USB path that never started, or for a CRF input without a lock.

### Build

- Two builds of one commit could differ in `bash`, which took over the pipe size of a busy build host. The recipe now gives the number ([what makes the bytes repeat](docs/build/reproducible-build.md#what-makes-the-bytes-repeat)).

### Tests

- The QEMU smoke test boots the published 4.1.0 card, fetched from the release page ([QEMU smoke test](docs/developer/qemu-smoke.md#how-to-modify-it)).
- CI and `make check` run all of milan-linux's tests and the board observer's. Before, more than a hundred of them ran only by hand ([the parts](docs/developer/ci.md#the-parts-of-make-check)).
- A test that CI does not run is named with the reason, or CI fails ([every test runs, or is named](docs/developer/ci.md#every-test-runs-or-is-named)).
- `make check` now needs CPUs that wake up in time for its last part, `make check-timing`. On others that part refuses to run.

## 4.1.0 (2026-12-29)

Hosts see USB device revision 41.00 (`0x4100`).

4.1.0 is an owner decision (2026-12-22): the Ethernet Cap's INT pin is a new function.

What this release cannot do yet stands under [known issues](#known-issues), and what nobody has tried under [not tested](#not-tested).

### Ethernet link and PHY

- With the link up, the kernel reads the Ethernet Cap PHY's INT pin every 250 ms, with autonegotiation on or off ([the INT pin](docs/link-policy.md#the-int-pin)).
- It reads the PHY over MDIO only when the pin asks, or every 10 s.
- A poll that does not confirm the link at the MAC's mode is followed by another.
- With the link down, the PHY is read every second, as before.
- On a board, an hour then took 1757 MDIO reads, not 14065. A lost link was reported after 1.4 s, not 1.8 s, on average of seven ([results](docs/developer/phy-measurements.md#int-pin-results-on-the-board)).
- A PHY that stops answering with the link up is found at the next 10 s poll, not within a second.
- With the pin in use, a link at a mode the MAC was not given goes down, then up at the PHY's, when PHYSTS shows that mode twice.
- This also holds after `ethtool` settings applied with the link up, and with the pin not armed.
- A pin that fails its test at set-up is masked and released, each register read back. A register that does not read back is named in the log.
- The PHY is then polled every second until it is set up again. The same holds after 8 full polls running, until a poll is skipped.
- `dp83867.int_poll=0` at boot leaves the pin unused until the driver's next probe, normally at a reboot ([switching it off](docs/link-policy.md#switching-it-off)).
- With the pin in use, 0 at run time masks and releases it, and 1 tries to arm it again at the next poll, also after a failed arm.
- The driver never makes the pin an input, not even when it is switched off: held low, an input would power the PHY down.
- `int_link_down_flagged`, `int_link_down_unflagged` and `int_link_down_unsampled` count each loss once, by the line read at the poll that found it ([the counters](docs/link-policy.md#reading-the-counters)).
- The cap's PHY refuses Wake-on-LAN: its interrupt register is the pin's.
- `gpioget` can no longer read the cap's INT pin (P1.06) once the PHY driver uses it: the driver keeps the line, switched off at run time too.
- A link that came up in the middle of a poll could give the MAC the wrong mode, such as 10 Mb/s half duplex.
- It now gets the PHY's mode, with autonegotiation on or off ([a link coming up](docs/link-policy.md#a-link-coming-up)).
- One bad PHY read no longer sets a wrong mode, nor brings up a link that is down.
- This holds on the cap and the SK, with the pin or without.
- A PHYSTS whose resolved bit stays clear still gets a link, two seconds late, at the mode two values agree on.
- The Ethernet Cap's PHY delays the receive clock by 2.25 ns, not 1.75 ns ([receive delay](docs/network/pb2-ethcap.md#receive-delay)).
- On two boards 1.50 ns gave CRC errors at once, so 1.75 ns had little margin. The change is not shown to cure a rare single CRC error.
- The DP83867 driver reads the chip's ID before it writes to it ([the PHY ID check](docs/network/phy-id-check.md)).
- A chip that gives the same other ID twice, and never the right one, is left alone: the driver writes nothing to it, and the port stays closed.
- Reads that look like the DP83867's own ID shifted by one bit do not count as another ID.
- One right read is enough, at any time. A DP83867 starts as before.
- The limit: another chip that answers fewer than two of six reads is still set up as a DP83867, and written to.
- At each boot the board names its Ethernet PHY in the log and in `S95avb status` ([the Ethernet PHY at boot](docs/network/phy-at-boot.md)).
- A PHY the image has no settings for, or a device tree for the other PHY, keeps eth0 closed. The boot is not marked good; its verdict names the PHY.
- If no chip answers at the tree's address, the verdict cannot name it. Look for `not read at probe` in `dmesg`, and compare the cap with the setting.
- The image holds a driver for a second PHY, Realtek's RTL8211F, and a device tree for the Ethernet Cap rev D, chosen with `pb2_dtb`. Neither is supported yet ([known issues](#known-issues)).
- That driver writes nothing until it reads the right ID. It turns the chip's own EEE and ALDPS off and reads them back ([port a board](docs/integrator/porting-rtl8211f.md)).
- The build's device tree check has rules for either PHY and refuses an unknown one. The DP83867's rules are unchanged.

### gPTP

- gPTP takes its latency from one file per PHY, `/etc/avb/phy/<PHY ID>.conf`. The DP83867's commands are unchanged. An owner's `AVB_GPTP_CONF` file keeps its own latency, with a warning.
- gPTP sends a Pdelay_Req no sooner than one whole request interval after the last one left (IEEE 802.1AS-2020 11.2.19.2.1) ([#275](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/275)).
- On a board, none of 3595 intervals was under 1 s in an hour, half of it under load. Before, 55 of 107 were short, by up to 67 µs.
- In a model of the old code, a request that left 850 ms late had the next one 150 ms after it.
- A port reset, a link change and a change of the interval keep the spacing too.
- The limit: a request the network stack holds for more than 687.5 ms after its timestamp was reported lost is not seen, and the next can follow it early.
- Nothing on the PocketBeagle 2 holds one that long: gPTP has [a transmit queue of its own](docs/traffic-priority.md#gptps-frames-must-leave-within-6875-ms), and PAUSE is off.
- After a request whose timestamp is lost, the next now comes 0.7 s later than usual, and up to 1.4 s later if its message expired unreported.
- So with every timestamp lost, a neighbour is given up after 8.5 s, not 5 s. With no answers it stays 5 s.
- A Pdelay_Req the network stack does not send goes again with its sequenceId, not too early either. Each whole interval without one counts as one unanswered request.
- flexptpd counts a message it could not send as a transmit drop, no longer as a lost timestamp. Only its log shows them yet ([#281](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/281)).
- The grandmaster change counter that controllers read now also counts a change from a first grandmaster that lasted less than 100 ms ([#97](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/97)).
- Before, it could stay one too low from boot on, when two devices started together.
- flexptpd takes a waiting tick, link change or reset on every pass, so steady traffic no longer holds them up.
- So they can come before a message that arrived at the same time.

### USB

- usb0's bulk requests are queued by a kernel thread on CPU 1, `u_ether/1`, at SCHED_FIFO 1, with NCM and with RNDIS ([#124](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/124)).
- So the audio's refill on CPU 1 is meant to wait for no network work on CPU 0. `TDM8_NCM_SUBMIT_CPU=-1` in `local.env` queues the requests on CPU 0 again, after a reboot.
- Real-time work between priorities 2 and 66 on CPU 1 now holds usb0 back while it runs, ssh and relayed ATDECC included ([traffic priority](docs/traffic-priority.md)).
- Switching a USB network endpoint off no longer holds the USB controller's lock for a fixed 1 ms, for which the audio had to wait ([#273](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/273)).
- This needs a DWC_usb3 controller of revision 3.10a or later. The AM62x has 3.30a or 3.30b by its manual.
- The computer leaving the network interface while sound plays was not tried on a board.
- At a stop of playback or recording, the driver now holds that lock until the controller has ended the transfer, or for 5000 register reads.
- On a board, some 200 such stops in 120 s broke no audio, playback and recording alike, with this change and without it.
- The wait for a network endpoint can still last 1 ms. The driver then takes its buffers back, even if the controller is not done.
- The kernel log can name such an endpoint: `End Transfer still active after 1ms` ([#280](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/280)).
- The USB controller now fetches the data of isochronous and interrupt IN endpoints before bulk and control ones, as TI's manual demands ([#302](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/302)). Its own effect is not measured.
- Control requests in quick succession found the USB controller unprepared, and that could cost the USB audio a packet in either direction ([#301](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/301)).
- It is now ready for the next one as soon as the last one ends, as a rule. Tried with one computer only.
- For this the driver waits up to 50 µs at the end of each control request, with its lock held.
- With a slower computer that wait can cost an audio packet, if the playout is late too: 386 µs at worst by calculation, where 375 µs are allowed ([the limits](validation/usb-ncm/README.md)).
- A board that loses the computer at a reset of the USB port now tries to come back by itself ([known issues](#known-issues)). Before, it stayed away until a restart.

### Audio and streams

- The USB gadget queues 4 IN requests again, down from 8: a sample reaches the PC 1 ms after its presentation time, 500 µs sooner ([latency](docs/medium/latency.md)).
- That is with usb0's submit thread on the USB controller's interrupt CPU (`AVB_USB_IRQ_CPU`, 1).
- Without the thread there, the gadget keeps 8, as in 4.0.4: with `TDM8_NCM_SUBMIT_CPU=-1`, with ECM, or with the thread on another CPU.
- 6 and 8 IN requests stay supported (`TDM8_REQ_NUMBER`), 250 and 500 µs later. A depth set in `local.env` is kept.
- Copying a file with `ssh` or `scp` no longer breaks the USB audio ([#305](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/305)). A fetch by `ssh` lost over 100 audio packets within seconds.
- For this, a TCP connection starts with a send buffer of 4 MB, not 16 KB (`net.ipv4.tcp_wmem`).
- On one board, `ssh` and `scp` from it and `scp` to it ran for 58 s each without a lost packet, some 165 MB each.
- A frame is now played whole or silent. A write held between two samples could leave half a frame in the playout ([#151](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/151)).
- The first write of a frame wins. A PDU's frames already written on the same outputs, by any input, are not written and count as late.
- A PDU partly over frames already written still writes the rest.
- A stream placed back within frames it wrote ahead is silent per output until past the last one written, at most a ring past the playout. It overwrote them before.
- A write a whole ring ahead of what the playout has copied counts as past the ring. It no longer replaces a frame being played.
- A write near the end of the playout's ring no longer clears another frame's samples.
- A write publishes its frames together. Frames the playout reaches while a write is held are silent and count as late; those already stored were played before.
- A USB playout failure 1 s or more after the last placement is now placed again at the next 125 us tick ([#125](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/125)).
- A failure is a presentation error past 1 ms, or an underrun. One sooner than that still waits 100 ms, as before, now on the monotonic clock.
- A stall that has ended when it is detected is now silent for about the stall plus the stream's presentation time offset. It was the stall plus 100 ms.
- A host or controller that stops taking frames gets one immediate retry, then a placement every 100 ms as before. The wait ends when the last input stops listening.
- No write lands half before and half after a placement. A placement waits for a write in progress, and `milan-mediad` logs `placement deferred N ticks`, at most every 10 s.
- A write call that starts while the playout waits to be placed is refused. A PDU received before a failure but written after the next placement lands whole in it.
- A stop and a start of the stream between two playout ticks now places the playout again.
- The live report's underrun count now includes an xrun that the PCM's stop itself finds.
- The jack's playout follows the same rules, on its own.
- The listener converts four samples at a time and publishes each write in one step ([#179](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/179)). What is played changes only when a write is held, as above.
- On a board, writing in one step saves 0.21 µs a pass on average, in six paired trials. Both builds converted four samples at a time.
- For the conversion, an arm64 build of `milan-mediad` needs GCC 12 or later, and stops if the compiler does not convert four samples at a time.
- With `AVB_SRP_DOMAIN=none`, an input follows a talker that restarts on a new stream address ([#269](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/269)). It stayed silent until it was unbound and bound again.
- An input whose address did not change plays on through the talker's restart ([a direct link without SRP](docs/integrator/direct-link.md)). With SRP nothing changes.
- `milan-ctrld` logs the link rate SRP uses when it changes, with the class A idle slope ([#265](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/265)).
- SRP looks at refused outputs again when the reported link rate rises, and admits those that fit ([#272](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/272)). Before, they could stay refused.
- After a quick link loss, `milan-ctrld` reads the link rate and weighs its outputs again. All could stay admitted on a slower link.
- `milan-ctrld` keeps reading a 10 Mb/s link's rate past 49.7 days of uptime. The wrap of its millisecond clock could end that.
- A controller is told of a changed counter however long ago the last such message was ([#282](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/282)).
- After 25 days without one, the next could stay away for up to 25 days more. Counters read by command were right.

### Media services

- `milan-mediad` logs the mode its streams run in once per start, loops or threads, and why, in a `media-mode:` line ([media mode](docs/integrator/media-mode.md)).
- `milan-dp` prints `media_mode`, `media_mode_why` and `media_pto_short`, and `S95avb status` prints the mode in one line.
- A fallback from the loops to the threads is logged at warning level with its reason. A start after an earlier fallback says so too.
- Under a boot loader that does not isolate the loops' CPUs, the loops never start: they could stall the kernel there. The log and `S95avb status` name the [cure](docs/integrator/media-mode.md#what-the-loops-need-from-the-boot-loader).
- With threads, a presentation time offset under 2 ms is warned of, in the log and in `S95avb status`. It is not refused.
- With the loops, the talker's streams are held while class A's fallback NAPI thread is not in its place. The log and `S95avb status` say so ([faults](docs/integrator/media-mode.md#faults)).
- An AF_XDP socket that does not open is an error in the log and in `S95avb status`, for the talker and the listener.
- At a stop, `milan-mediad` gives the interface's interrupts back only once both loops have ended ([#266](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/266)). On one boot loader the stop hung until it was killed.
- `milan-bridge.sh` logs an error when it has to kill a daemon that did not stop in 3 s, and one when the daemon is still there 1 s later.
- Both times are nominal: on a busy board they can last longer.
- The next `milan-mediad` puts back what such a daemon changed once it has ended. While it is still there, the next one runs without the loops.
- A full log queue holds up neither the kill nor what `milan-bridge.sh stop` puts back.
- With diagnostics on, a stop no longer prints the receive trace, which could take longer than the 3 s before a kill ([#283](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/283)).
- `milan-dp` prints a whole page or none ([#288](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/288)). When it cannot copy the media block within 100 ms, it names the block on stderr and exits with status 1.
- The shared media block keeps its size and its version 11.
- When the board runs out of memory, the kernel is asked to spare `milan-mediad`, `milan-ctrld` and `flexptpd` ([#326](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/326)).
- It normally takes the telemetry exporter first, then the process that holds the most memory ([out of memory](docs/integrator/invariants.md#out-of-memory)).

### Telemetry

- New on the PocketBeagle 2: a Prometheus page with the state of the network, gPTP, the streams and the system, on usb0 only, port 9101 ([the exporter](milan-linux/telemetry/README.md)).
- It is off by default. It runs with the diagnostics or with the audio tracing on.
- A kit for the computer at the USB cable finds the boards by itself and shows them in Grafana ([the kit](host/telemetry/README.md)). On Windows and macOS it is [on trial](host/telemetry/TRIAL.md).

### Audio tracing and the USER button

- New: the [audio tracing](docs/audio-tracing.md), off by default. It shows on the telemetry page, in windows of time, how close the media threads came to their deadlines ([timing windows](milan-linux/telemetry/README.md#the-timing-windows)).
- At a fault it saves what the media threads did around it, [a file for a trace viewer](milan-linux/telemetry/README.md#a-file-at-a-fault). The card keeps the last five by default.
- A fault in the first 10 s after the audio service starts is not saved.
- After a saved file, the next one waits a minute, and up to an hour if faults go on.
- On the PocketBeagle 2, holding the USER button for 5 s and letting go switches it on or off ([#314](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/314)). The command `avb-tracing on` or `off` does the same, on every board.
- With the diagnostics on, it is refused: turn them off and reboot first.
- The setting is kept in `/data`, after a restart and an update. The sound stops for about 7 s at each change.
- A line `AVB_MEDIA_TELEMETRY=1` in a board's own `local.env` has no effect. Run `avb-tracing on` once instead.
- LED4 lights while the button is held, blinks from 5 s on, and flashes every 3 s while tracing is on.
- LED4 slowly on and off, 1.5 s each, means that the media service did not come back.
- Identify now starts when the button is let go, and only after a press under 1 s. It started at the press before, however long that was.
- A press of 1 to 5 s does nothing. A button held for 30 s or more counts as stuck and does nothing.
- `S95avb restart-media` starts the media service alone again, and fails when the services do not run. The Ethernet port, time sync and the controllers' view of the board go on.

### The board's date

- The computer at the USB cable can set the board's date, which is 1970 after each start: one `curl` line, no setting ([Linux and macOS](docs/linux-hosts.md#give-the-board-its-date), [Windows](docs/windows-hosts.md#give-the-board-its-date)).
- The telemetry launcher sends it by itself, at the first contact and every ten minutes, also to a board with its telemetry off.
- Only the USB network can, never the audio network. A telemetry token is asked for here too, if one is set. With `NTP_SERVERS` set, NTP has the date ([how it works](milan-linux/board-clock/README.md)).
- On a board, a date set from 1970 while sound ran left the recording whole.
- A step of the date no longer holds up `milan-ctrld` as it stops, and `avb-trace` keeps its newest recordings whatever the date.

### Boot

- With traffic on the USB network, the check of the NAPI threads' places could fail falsely, with `CPU ?`. The start then took eth0 down, and nothing tried again.
- It now reads a working thread's CPU every time. A CPU that cannot be read still fails the check ([#317](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/317)). 4.0.4 has the fault.

### Building and developing

- The update guide's `install_bundle` works on a PocketBeagle 2 ([safe update](docs/build/safe-update.md#4-check-and-install), [#290](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/290)). It stopped there before the install: `rauc info` asks for more memory than the board has.
- The Linux host kit asks for a restart of the board, not a replug: a PocketBeagle 2's USB cable is its power ([restart, do not unplug](docs/linux-hosts.md#restart-do-not-unplug)).
- `make release` needs the loaders of both boards, `LOADERS` and `SK_LOADERS`, and checks them before it builds ([what it guarantees](docs/build/reproducible-build.md#what-make-release-guarantees)).
- The build fails if Grafana, Prometheus or nginx is in an image.
- milan-linux builds with Linux headers from 6.8 on, not only from 6.12.
- `avb-trace.sh` stopped while it wrote its record could lose the lines of up to the last 5 s. It now writes them first ([the persistent record](docs/developer/tools.md#avb-tracesh-the-persistent-record)).
- A stop of `avb-trace.sh` no longer leaves it or its `cyclictest` probes running in rare cases, and a restart copies no log line twice ([#240](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/240)).
- `avb-trace.sh stop` says so and exits 1 when the trace is still there after its wait. A `restart` then starts no second one.
- The audio checkers and the other checks of `validation/pb2-tsn` fail when there is nothing to grade: too little audio, no samples, a missing counter ([#253](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/253), [#255](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/255)).
- The audio checkers need 1 s of audio, unless you ask for less. The `ramp-*.py` checkers also fail on more than 1 s of silence around it; `--max-silence-seconds` allows more.
- A WAV or a capture seen to be cut short fails, and so does a stream you asked for that is not in the capture.
- `usb-ramp.py` fails unless the ramp comes back from its first 10 ms to its last frame.
- `make check` is in three parts of about equal time, each a CI job: `make check-scripts`, `check-kernel` and `check-media` ([the parts](docs/developer/ci.md#the-parts-of-make-check)). It still runs them all.
- It now also runs milan-linux's tests of the input lock, stream isolation, receive trace, journals and Identify button.
- In CI, a check that the board scripts' self-test cannot run is a failure, no longer a skip. Other tests can still skip ([#259](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/259)).
- `make -C milan-linux check` runs the tests that need a quiet host last, and refuses them on one that wakes threads late ([#216](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/216)).
- Its default self-loop test ends after 180 s if it hangs.

### Known issues

- **Slow stop with diagnostics on.** `milan-bridge.sh stop` took 4.5 to 9.7 s in five tries, instead of about 2 ([#349](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/349)).
- The inputs lock again after the next start. Diagnostics are off by default.
- **A short loss after a restart of the audio service.** A few tenths of a millisecond of sound are lost within about half a second of the first sound ([#289](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/289)).
- It was seen in 38 of 40 restarts, and was at most 0.6 ms.
- It is not new in the last changes of 4.1.0. It was not compared with 4.0.4.
- **The live page with the audio tracing on.** It shows the media counters as down although the audio runs ([#348](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/348)). The files saved at a fault are not affected.
- In the four ways tried, the timing windows were missing only after a one-line `ssh BOARD avb-tracing on`. Log in first, or use the button.
- **USB lost at a bus reset.** The USB host can lose the board at such a reset, and the sound is interrupted ([#341](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/341)).
- The board then connects itself again, at most 3 times a minute, with [a line in its kernel log](docs/linux-hosts.md#8-the-board-vanished-from-usb-after-a-reset-of-the-port).
- An earlier test build lost it 4 times in 519 resets, once with sound running. It came back each time, in about 2 s.
- That was one board with one computer. It takes many controller errors in a row, so other USB events can prevent it. Other boards are not tried ([#342](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/342)).
- **Ethernet Cap rev D**, with the RTL8211F, is not supported yet, and untested on hardware. Support comes with 4.1.1 ([two PHYs](docs/network/two-phys.md), [#209](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/209)).
- The latency of that PHY is not measured, and gPTP starts with a warning.
- **A program on the bridge that writes much memory** still breaks the USB audio, for milliseconds at a time ([#305](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/305)). Stop the audio before an update.
- **A late stream packet silences its frames.** Where such a packet is delayed is not known ([#191](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/191)).
- In 37 minutes of tests with load and without, an earlier 4.1.0 build silenced 2 single frames that way, and 4.0.4 one.
- When the load began, runs of up to 55 frames were silent, and of 13 with 4.0.4.
- Before the release build, one board (commit ba3ae66b) lost no frame in 12 hours of sound without other load, its diagnostics off.
- It received 2,073 million frames on each of 4 inputs, and its partner as many.
- Before the release build, 10 minutes of sound beside heavy Ethernet traffic lost nothing either. The load of the 37 minutes was not repeated.
- **Heat in a closed box.** With a build before 4.0.4, a board in a closed plastic box reached 95 °C after 18 minutes of streams and load.
- The kernel then began to slow its CPUs ([#276](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/276)). Without a box it was 75 to 81 °C.
- This was not measured again with 4.1.0. Give the board air.
- **gPTP at 100 Mb/s.** The PHY latency used there may be some 47 ns too high, as the tap that measured it is in doubt ([#277](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/277)).
- 1000 Mb/s has its own value and is not concerned.
- **The timing windows** are on the telemetry page only: `milan-dp` and the dashboards do not show them yet ([#208](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/208)).

### Not tested

- The board's date set within 10 s of plugging in.
- Windows and macOS computers with this release.
- Heat in a closed box with this release ([known issues](#known-issues)).
- An Ethernet switch between the boards. The board runs of this release used a direct link.
- A USB hub, and a second computer: all USB results are from one computer with Linux ([#301](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/301)).
- Sound with the diagnostics on: 30 minutes was the longest run before the release build.
- This release on an SK-AM62B-P1 board: its card is checked on the build host only.

## 4.0.4

Hosts see USB device revision 40.04 (`0x4004`).

Updating to 4.0.4 resets the controller settings (names, bindings, formats, maps) once, because the entity model changes ([updating](docs/avb-loopback.md#updating-to-404)).

A `local.env` that sets the USB controller's interrupt priorities needs one of these: 68 and 67 (the default), 62 and 61, or both at 67 or at 68.

An empty `AVB_USB_IRQ_PRIO_S` is one below `AVB_USB_IRQ_PRIO`, and `AVB_USB_IRQ_PRIO=0` keeps the kernel's priorities.

Another pair, such as an earlier 50, is refused: said on the console and in the system log, the threads left as they are. The AVB stack still runs.

### Kernel

- The kernel is Linux 7.3, up from 7.1: `uname -r` reads `7.3.0-tdm8-pb2-rt`.
- The PocketBeagle 2 and the SK-AM62B-P1 take one kernel configuration of their own, with the boards' drivers built in ([kernel configuration](docs/build/config-map.md#kernel-configuration)). The kernel image is half the size.
- The release kernel has no debugfs, tracers or perf: build with `KL_DEVELOPER=1` for them.
- The Ethernet driver drops a frame whose DMA descriptor names no valid port, counted in `rx_dropped`. Before, such a frame could crash the kernel.
- The kernel scripts refuse a kernel tree of another release before they patch it.
- Both boards run at a fixed 1.25 GHz. The SK-AM62B-P1 ran at up to 1.4 GHz before.
- Binding or unbinding a stream under traffic can no longer crash the Ethernet driver on a frame the DMA had to cut short.
- The kernel can poll on chosen idle CPUs only (`idle_poll_cpus`). A CPU that runs one busy real-time task is no longer interrupted for interrupt randomness, nor kept ticking by the scheduler.
- A missed Ethernet PHY read could take the link down for a second. The kernel now reads that register once more, only while the link is up ([link policy](docs/link-policy.md#bad-reads-on-a-polled-phy)).
- One PHY status read showing the link down no longer drops the link. The kernel reads it again at once; a real loss still goes down then ([link policy](docs/link-policy.md#a-link-down-bmsr-reading-read-again)).
- While the Ethernet port keeps receiving frames, a PHY status read showing the link down is not used ([link policy](docs/link-policy.md#frames-received-the-link-is-up)).
- The software-driven MDIO bus keeps its timing at the pins under load, with no added delay. A known PHY register is checked each second ([link policy](docs/link-policy.md#mdio-timing-at-the-pins)).
- The Ethernet Cap's MDC pin runs at slow drive. On the bench, wrong MDIO reads under load fell from about 900 per million to none ([link policy](docs/link-policy.md#the-mdc-pads-drive-strength)).
- The kernel resets an Ethernet Cap PHY that stops answering, and sets it up again. Expected, not yet shown: that this ends such a wedge ([link policy](docs/link-policy.md#a-phy-that-stops-answering)).

### Audio and streams

- The talker runs in a loop of its own on CPU 3, the listener on CPU 2.
- Both poll their Ethernet queue and never sleep while streaming ([the two loops](docs/traffic-priority.md#the-two-loops)).
- USB audio and its interrupt are on CPU 1, and so is the SK-AM62B-P1's headphone playout. The talker reads its microphone. The rest is on CPU 0.
- CPUs 1 to 3 do not rest while the AVB stack runs, so the board runs warmer.
- If a loop cannot start, the daemon logs why and runs threads instead, with the priorities of 4.0.3.
- `AVB_LOOPS=0` in `etc/avb/local.env` on the persistent partition runs the threads without trying the loops.
- The loopback is between the AVB streams: a controller maps any received stream channel onto "Loopback In", and "Loopback Out" onto any sent one ([guide](docs/avb-loopback.md)).
- USB is 32 × 32 again: input channels 33 and 34, "Loopback 01" and "Loopback 02", are gone ([USB audio names](docs/usb-names.md)).
- One stream port per direction: every cluster of a direction in one dynamic map; the loopback's clusters once ([clusters per board](docs/avb-loopback.md#clusters-per-board)).
- Cluster offset n of either port is USB channel n + 1, for n below 32.
- A map row may name any AAF stream of its direction, 0 to 3; the CRF stream takes none (IEEE 1722.1-2021 7.2.19).
- The default maps route channel j of stream s to USB channel 8s + j + 1 both ways, as before. The loopback starts unmapped.
- The entity models are `0x024B4C4250420205` and `0x024B4C534B000105`. The first 4.0.4 release candidate's four-port models also reset to defaults on update.
- A journal of a 24-channel model is no longer imported. milan-ctrld names it in a warning and leaves it as it is, as other models' journals.
- The SK-AM62B-P1's streams start without waiting for its headset codec, about 4 s sooner. The jack and its microphone join when the codec appears.
- The board queues 8 USB IN requests, up from 4. A late refill then has about 875 us before the host polls an empty interval, up from 375 us.
- So audio is due at the USB host 500 us later: 1.5 ms after its presentation time, up from 1.0 ms (`playout_usb_latency_ns` in `milan-dp`).
- 6 IN requests are supported too, 250 us over four: `TDM8_REQ_NUMBER=6` in `etc/avb/local.env` on the persistent partition, then a reboot.
- These are configured steady-state times at the USB, without the host's own buffering.
- `AVB_USB_IN_FLIGHT_NS` is empty: `milan-bridge.sh` takes the gadget's own IN time. A value that differs is passed on and logged at start.
- The SK-AM62B-P1's jack is about 2.5 ms behind the USB capture, 2.75 ms with 6 IN requests. OUT stays at 16 requests.
- `usb_in_missed` and `usb_out_missed` in `milan-dp` count the USB audio requests that missed their interval, in every image ([media diagnostics](docs/media-diagnostics.md#missed-usb-packets-in-every-image)).
- They are in the gadget card's sysfs directory too, and the kernel logs them at most every 10 s. They do not count empty packets one for one.
- The USB controller's interrupt threads are now at 68 and 67, up from 62 and 61, set by `AVB_USB_IRQ_PRIO` and `AVB_USB_IRQ_PRIO_S` ([traffic priority](docs/traffic-priority.md#queue-layout)).
- They stay below the playout (69) on CPU 1. The USB network's transmit on CPU 0 can now borrow 67 while it holds the controller's lock.
- It then runs ahead of gPTP's NAPI threads (64, 66) for the length of that hold.
- On the board, a real-time task at 65 on CPU 1, in bursts once a second, held the threads at 62 and 61 off.
- From 0.3 ms bursts on, IN packets then went out empty. At 68 and 67 such a task no longer delays the threads.
- With 6 IN requests at 68 and 67, bursts up to 0.6 ms lost nothing.
- At 1 ms bursts, one 250 us hole in 4 minutes fit a stall also seen without the task.
- A refused pair, or one the threads do not take, is said on the console and in the system log. `avb-irq.sh readback` then fails.
- The AVB stack still runs and the slot is still marked good. `/run/avb/usbprio` reads `refused`, or `set` when the threads took the pair.

### Clocks and address allocation

- After a grandmaster change, gPTP steps the clock once when it is more than 100 us off. Below 20 ms it was slewed, for up to a minute ([finding 9](docs/findings/09-servo-windup.md#a-step-onto-a-new-grandmaster)).
- `ptp gmstep NS` in flexptpd's configuration file sets that threshold; 0 turns the step off, and anything but one number is refused.
- Taking over as gPTP grandmaster again, the board announces in scaledLastGmFreqChange how fast its clock ran when it was last grandmaster (IEEE 802.1AS-2020 10.2.2.1.11).
- A returning grandmaster announced its clock's rate after the takeover before, a few ppb off. The clock still keeps its tuning on taking over; flexptpd logs the rate it used.
- gPTP accepts a Pdelay_Resp up to half the Pdelay_Req interval after its request, 15 ms at least. Before, answers later than 15 ms counted as lost.
- gPTP clears asCapable while the filtered link delay, the median of the last 7 Pdelay exchanges, is below -150 ns. Before, a negative delay of any size kept it.
- The 4th exchange below that floor clears asCapable, the 4th back at or above restores it. Down to -80 ns it stays (Milan v1.2 4.2.6.2.7).
- `ptp gptp nbfloor NS` in flexptpd's configuration file sets that floor, -150 in the packaged one. It and `ptp gptp nbthresh` refuse anything but one whole number.
- A link below the floor reads asCapable 0, isMeasuringDelay 1 and a meanLinkDelay below -150 ns in flexptpd's status.
- With `ptp gptp minorversion 0`, the IEEE 802.1AS-2011 edition the packaged configuration selects, Sync, Follow_Up, Pdelay_Req, Pdelay_Resp and Pdelay_Resp_Follow_Up set ptpTimescale (0x0008) in their flags.
- That edition reserves the flag as TRUE (10.5.2.2.6, Table 10-6). Before, only Announce set it. With minorVersionPTP 1 (IEEE 802.1AS-2020) every byte is as before.
- Each step of the gPTP clock restarts the media clock once: every sent stream toggles mr, counts one MEDIA_RESET and carries tu for 2 s, without a sequence gap.
- A toggled mr stays for at least eight PDUs (IEEE 1722-2016 4.4.4.3). milan-mediad logs each step to syslog.
- MAAP takes PDUs from the all-zero source address as a peer's (IEEE 1722-2016 Annex B). They were dropped, so a range such a peer held could be claimed over it.
- After a MAAP conflict, a Talker waits 29.7 s, not 29.5 s. Still wanted at its new address, its wire gap exceeds 29.39 s, to 30 s.

### Boot

- The SK-AM62B-P1 boots with no U-Boot countdown, 2 s sooner. A card that still has the old 2 s changes over once a slot is marked good.

### USB network

- A Windows 10 or 11 host without a working NCM adapter can use RNDIS: `TDM8_NET_FUNCTION=rndis` in `/data/etc/avb/usb-net.env` ([RNDIS](docs/integrator/usb-rndis.md)). NCM stays the default.
- An empty `TDM8_NET_FUNCTION` stops the gadget, as an unknown value does. It no longer builds an ECM network without the rate cap.
- A Linux host kit gives the board a stable interface name and a ping that keeps working ([Linux hosts](docs/linux-hosts.md)).
- On a USB replug the control relay attaches only its USB side again when its Ethernet side is intact ([control relay](docs/control-relay.md)).
- The relay's six devices have descriptions and a link group of their own, so `ip link show group default` lists only the board's interfaces.

### Building and developing

- The root file system builds its packages in parallel, each seeing only the packages it declares ([parallel build](docs/build/buildroot.md#per-package-directories-and-parallel-build)).
- `make release` builds only from clean checkouts at their pins, in a new output folder, with its documented inputs ([what it guarantees](docs/build/reproducible-build.md#what-make-release-guarantees)).
- Every download of the release image's root file system is checked against its hash.
- `make dev-*` builds one piece and `deploy-*` tries it on a board ([one piece](docs/developer/build-one-piece.md)).
- `KL_DEVELOPER=1` also builds the kernel's tracers, perf and crash log, and the tools to read them ([developer kernel](docs/developer/trace-kernel.md)). `make release` refuses it.
- A reboot drops a file or module on trial. `rollback-slot` takes back a kernel or device tree, on the PocketBeagle 2 and the SK-AM62B-P1.
- `make sim` runs the 32 × 32 bridge on a PC, without a board.
- The classic BPF filters the board attaches with `tc` have readable source: `prio_bpf.py` prints and names each one ([reading the filters](docs/traffic-priority.md#reading-and-debugging-the-filters)).
- The guides are shorter and checked against the code, with a new [audio debugging guide](docs/developer/audio-debug.md).
- Each pull request needs a signed local CI run at its head ([continuous integration](docs/developer/ci.md#local-ci-mandatory)).
- The CI checks also run under `act` on a host without the AppArmor setting, or with a read-only folder around the checkout.

### Known issues

- Before 4.0.4, on a loaded board, the USB capture lost 12 to 36 frames at a time: the host polled, and no IN request was queued in time.
- The rarer stalls of the USB controller's threads that no load on CPU 1 explains have no known cause. 8 IN requests cover 875 us of one.
- Once, in an interrupted loaded run of 23 minutes, a received stream skipped a sequence number and 6 frames played silent.
- `listener1_seq_mismatch` in `milan-dp` counted it. Where that PDU was lost is open.

## 4.0.3

The first release since 4.0.1. 4.0.2 was not released: its release candidates, 4.0.2-rc0 to rc20, were for testing.

Hosts see USB device revision 40.03 (`0x4003`).

The main changes, each detailed in the list below:

- After a 1 s Ethernet link loss, Talker streams return in about 11 to 12 s instead of about 30 s: MAAP probes its held range again.
- The Ethernet driver drops what the talker queued while the port was down; after a clean grandmaster handover, PDUs carry tu for 0.25 s.
- flexptpd stays locked through a CPU load step: its servo follows the clock's frequency as board power moves it.
- A new grandmaster a few ms off is followed at the clock's full rate: flexptpd's servo no longer winds up. Some grandmaster-change orderings still overshoot ([#83](https://github.com/kebag-logic/ti-sitara-am65x-bsp/issues/83)).
- The USB loopback is a Talker source a controller can map. Updating to 4.0.3 resets the controller settings once: the entity model changes.
- A talker catching up after a late wake no longer holds back its PDUs: its pace waits sleep, and class A's TX NAPI thread runs above it.
- ADP announces once after a link-up draw, not 13 times. LATE_TIMESTAMP again counts a single PDU stamped in the past.
- GPTP_GM_CHANGED counts a grandmaster lost and back. A late talker no longer moves the SK-AM62B-P1 microphone's pitch or drops its frames.
- The SK-AM62B-P1 runs the same image; its 3.5 mm jack plays at 0 dB, and its AVB stack starts when its PHY attaches late.
- The SK-AM62B-P1 starts AVB after a power-on that held the PMIC's interrupt line. It has no identify key: IDENTIFY blinks LD11, and SW5 is the power button only.
- Maintainability, no change to what the boards run: one make target per build step, each board's facts in one file, the documentation in one place.
- A release build in a pinned container with a build receipt, and continuous integration on every pull request.

In detail:

- After a late wake, the talker sleeps out its pace waits and spins only their last 20 us.

  It spun them whole. During a catch-up, the Ethernet driver's TX NAPI thread, on the talker's CPU below its priority, then got no CPU.

  The PDUs posted meanwhile were held for up to about 1 ms, then sent at once.

  The class A shaper then delivered the PDUs after them late, outside a 125 us presentation time offset's window.

  A catch-up whose slots leave the talker no time to sleep no longer holds them either: the next item puts the NAPI thread above the talker.

  At the pacing check, before the kernel's path, each gap is at least the spacing less 20 us. Ten slots span at least nine spacings less 1 us.

  The schedule forgives a wait up to 20 us late. The window can delay later slots and slow recovery.

  A skip keeps the schedule too: the first slot after the slots a late wake skips still leaves the pace after the PDUs before it.

  The SK-AM62B-P1's microphone (Jack In) took the frames its codec captured while the talker was late for an excess.

  Its rate servo then moved the pitch by up to 1000 ppm, and past twice its queue it dropped frames.

  Jack In now judges its queue at the level its slot was due to see, as the talker does for the USB channels.

  After skipped slots, their frames go at once. A talker later than Jack In's queue leaves the level unjudged.
- Class A's TX NAPI thread runs at SCHED_FIFO 71, above the talker's 70 on the talker's CPU (`AVB_NAPI_A_TX_PRIO` in `avb.env`).

  A talker catching up after a late wake can no longer hold off the thread that hands its PDUs to the Ethernet controller.

  The class A shaper still decides when each PDU goes on the wire.

  The talker gives up about 9 us of each 125 us slot to it. Class A's RX NAPI thread stays at 68, below the listener.

  The boot reads the priority back and starts no AVB stack when it is wrong. 70, the talker's own, is refused.

  The talker's own priority (`AVB_MEDIAD_PRIO`) must be 0 to 99 in plain digits: the boot and `milan-mediad` refuse `+70` or `070`.

  `avb-irq.sh check` fails when the running talker is on the other side of the thread than the settings put it.

  An empty `AVB_NAPI_A_TX_PRIO` puts the thread back at `AVB_NAPI_PRIO`, 68, as before.
- GPTP_GM_CHANGED counts a grandmaster lost and back (+2), as GET_AVB_INFO shows it.

  Boot beside a grandmaster that already announces counts 0, and so does a link flap while the board is grandmaster.

  The first grandmaster after boot can be the board itself: another one taking over then counts 1.

  Changes that come and go between two 100 ms polls are counted too, from flexptpd's own count.

  An ordinary restart of milan-ctrld counts nothing. A restart of flexptpd under another grandmaster counts 2: it names the board's own clock first, then that grandmaster again.

  Rare cases around a restart or a first read can still count wrong, until milan-ctrld restarts or the board reboots. `softfab.c` lists them.
- LATE_TIMESTAMP again counts a single PDU stamped in the past on a locked input, once per PDU.

  Since 4.0.2-rc3 such a PDU was played where the stream left off, and not counted.

  A stamp a few frames off the stream but not yet past is not counted, also just after a step of gPTP time back.

  While the USB host takes no audio, a PDU stamped more than 250 us in the past is counted too.
- After a link-up the entity announces itself after a random 0 to 4 s delay, then every 5 to 9 s (Milan v1.2 5.6.3.5.3).

  It no longer repeats that 13 times, 500 ms apart.

  One ENTITY_DISCOVER soon after a link-up got 11 to 13 ENTITY_AVAILABLEs in 6 s; now it gets 1 or 2.

  At a start with the link already up, a service restart too, the delay is 0 to 2 s (5.6.3.5.2).
- `milan-linux/tools/fetch-milan-fpga.sh` fetches its tree again when a patch was added, edited or dropped, and `make` rebuilds from it.

  A reused tree kept a dropped patch, so a host build could still hold the repeats.
- A PHY not attached at boot no longer stops the AVB stack: the boot gate no longer reboots the board for it.

  The SK-AM62B-P1 booted without its stack, then rebooted in a loop: its boot link check could not read the PHY.

  A PHY not attached to eth0 yet (`SIOCGMIIPHY`: `EINVAL`, `EOPNOTSUPP`, `ENODEV`) is read again for up to 3 s, once per boot, then reported `PENDING` (exit 3).

  Any other read error is still a failure, so the PocketBeagle 2 fails closed as before. `PENDING` goes to syslog, not the kernel log.

  PAUSE and EEE are still set off before the check. A PHY that reads and shows either on still takes eth0 down.

  After each admission with a `PENDING` check, one verifier checks that open again every second, up to 300 s ([link policy](docs/link-policy.md)).

  It runs outside the admission lock, ends with a stop, a close or a new open, and refuses only the open it checked.

  A port closed between preparation and admission is opened again before admission. The PocketBeagle 2's boot is unchanged when its PHY reads.
- The USB control relay attaches to usb0 again by itself when usb0 comes back, so the entity stays visible to the USB host's controller.

  After the host's USB network dropped and returned, the relay's copies kept failing (`tc mirred to Houston: device usb0 is down`) until a relay restart.

  A watcher on CPU 0 reads usb0 every second. When usb0 is back after a drop, or as a new device, it stops and starts the relay ([USB control bridge](docs/control-relay.md)).

  It never changes the gadget or usb0's link. Both boards run the same relay.
- The SK-AM62B-P1's jack plays at 0 dB from every boot, not at the codec driver's -23.5 dB.

  The sound modules load after the AVB stack starts, so the mixer script found no card, waited 10 s in the boot and gave up unseen.

  A udev rule now sets the mixer when the codec's card registers, after the driver's defaults ([SK bring-up](docs/integrator/bring-up-sk-am62b.md)).

  The stack's start no longer waits for the card. The script logs to syslog. The headset microphone (Jack In) is set as before.
- The USB loopback is a Talker source: a controller can map "Loopback 01" and "Loopback 02" onto any Talker stream's channels (4.0.4 replaces it: [the AVB stream-port loopback](docs/avb-loopback.md)).

  They are mono AUDIO_CLUSTERs of STREAM_PORT_OUTPUT 3. The PocketBeagle 2 has them at offsets 8 and 9 (64, 65), the SK-AM62B-P1 at 9 and 10 (67, 68).

  A mapped channel carries what USB input channels 33 and 34 return: output channels 1 and 2, delayed by the loopback latency, bit for bit.

  It is silent when the computer plays nothing.

  `SET_NAME` renames them; input channels 33 and 34 take the name at the next boot.

  The model IDs change to `0x024B4C4250420203` and `0x024B4C534B000103`.

  Updating to 4.0.3 resets the controller settings (names, bindings, formats, maps) once because the entity model changes; the previous settings stay on the other slot for a rollback.

  milan-ctrld logs one warning naming the previous model's journal and never changes, renames or deletes it. A provisioned bridge's fixed `journal-soc-<id>.bin` stays too: the new model saves beside it, to `journal-soc-<id>-<model>.bin`.

  On a board first started on the new model, milan-ctrld creates a blank journal for the previous model.

  A rollback to the other slot then starts there on its defaults.

  milan-ctrld starts whatever saved state it finds: when it cannot read or import it, it logs why and starts on the model's defaults.

  A PocketBeagle 2 microphone tap never takes the loopback's offsets, with or without the loopback running. A frame the USB return never plays is silent on the mapped channel.

- The SK-AM62B-P1's 3.5 mm jack plays: its playout no longer jumps forever on the codec's 1.1 ms fixed latency.

  The codec's path holds frames past its PCM buffer, so the first presentation error after a placement was 1.1 ms.

  That is over the 1 ms that places a playout again: the jack's playout was placed again every 100 ms, and the jack stayed silent.

  The jack's playout now measures that latency after each placement and skips as many frames. Any later error past 1 ms still places it again.

  milan-mediad logs the latency it measured, once per placement, at most once every 10 s. The USB gadget's playout does not measure and is unchanged.
- The SK-AM62B-P1 starts its AVB stack after a power-on that left the PMIC's interrupt line held low.

  The board's supply was removed while its USB cable stayed connected. Every later boot, on either slot, stalled 28.7 s (`irq 25: nobody cared`).

  The AVB PHY then read as powered down (BMCR `0x1940`), so `avb-link` refused it and the stack never started. Only removing the supply and the USB cable cleared it.

  On the SK the PMIC's nINT, the SoC's EXTINTn and both DP83867 INT/PWDN_N pins are one net. After a reset that pin is the PHY's power-down input.

  The PMIC driver now clears, once at probe, the interrupt flags already pending (kernel patch `0040`). It masks them in software only, so a pending flag held the line.

  It logs what it found, once: `pending at probe: INT_SOURCE ...` with the raw flags, `MASK_CONFIG` and `POWER_UP_STATUS`. A boot with nothing latched prints nothing.

  `POWER_UP_STATUS` is cumulative: nothing clears it, so it does not show how this power-up happened.

  Failed I2C transfers are retried. If the line is not read back released, the PMIC's interrupt stays disabled until the next boot, and the line says so.

  Which flag held the line on the board is still open. That log line names it on the next such power-on.

  The driver does not use regmap's `init_ack_masked`. That acks every masked flag at each interrupt request, and could lose a power-button release.

  The PocketBeagle 2 runs the same kernel and PMIC, so it gains the clear and the log line too.

  The SK's AVB PHY makes INT/PWDN_N an interrupt output at every reset, `ti,int-pwdn-output` (kernel patches `0041`, `0042`). A held line can no longer power it down.

  The driver writes that setting from known bits and reads it back. A missed MDIO read can no longer make the PHY drive the line.

  If that setting fails at probe, the driver stays bound and the port's open retries it. A second failure refuses the open, never the generic PHY driver.

  Every PHY interrupt source stays masked, so the PHY never drives the line. Wake-on-LAN is neither offered nor accepted for that PHY.

  The PocketBeagle 2 Ethernet Cap wires the pin to a GPIO of its own and is unchanged. Its build fails if its tree sets `ti,int-pwdn-output`.

  The `avb-link` check that refuses a powered-down PHY is unchanged.

- The SK-AM62B-P1 has no identify key. A controller's IDENTIFY blinks LD11; SW5 is the power button only.

  `milan-bridge.sh` starts `milan-ctrld -B none` on the SK's device tree, whatever `avb.env` or `/data`'s `local.env` set. The SK's `avb.env` no longer sets `AVB_IDENTIFY_BUTTON`.

  A short SW5 press while running does nothing. Holding SW5 for 7.2 to 8.8 s is an unclean hard power-off, as before.

  The PocketBeagle 2's USER button still toggles Identify, unchanged.

  The SK card build checks `-B none` in the image's `milan-bridge.sh`, and now extracts that file first. A local CI test checks that the card checks read only extracted files.
- Continuous integration, no change to what the boards run. Each pull request runs `make check` and a privacy scan on GitHub Actions, with no secret and no board ([continuous integration](docs/developer/ci.md)).
- flexptpd stays locked through a load step on all four cores: its servo follows the PHC's frequency as board power moves it (flexPTP patch `0033`).

  Four loaded cores move that frequency 135 to 195 ppb within 10 s.

  With 4.0.2-rc10 the time error then peaked at 94 to 119 ns, past the 100 ns lock limit, and lock was lost once.

  On the board, five load onsets now peak at 48 to 73 ns, and flexptpd stays locked through them and through a 1 h soak under load.

  Between load steps the time error falls from 17.5 to 10.6 ns rms. The cost: the tuning's Sync-to-Sync steps grow from 0.88 to 1.56 ppb rms.

  The media clock does not show that cost: audio stayed bit-exact through the onsets and the soak, and no stream counter moved.

  `ptp servo st`, `sg` or `stm` in flexptpd's configuration file no longer aborts flexptpd, and `stm default` restores the start value (flexPTP patch `0034`).

  Local CI applies the flexPTP patches to the pinned fork, runs the fork's unit tests, and replays the servo through recorded load onsets. It needs a fork clone: `FLEXPTP_TREE`.
- flexptpd's servo no longer winds up past the clock's frequency limit (flexPTP patch `0035`, [finding 9](docs/findings/09-servo-windup.md)).

  A new grandmaster a few ms off, under the 20 ms step threshold, is slewed.

  On the SK-AM62B-P1 the commanded tuning reached 15.9 M ppb at 5 ms and 59 M ppb at 8.8 ms, against the clock's limit of 488281 ppb.

  The clock stayed at its limit past zero: the time overshot by 3.7 ms, and the lock came after 57.5 s (8.8 ms: none in 60 s).

  The tuning now stays within the limit the PHC reports, and the servo predicts with the tuning the clock took. Within the limit nothing changes.

  On the host, 1, 5 and 8.8 ms lock in 16, 26 and 34 s, with an overshoot of 4 ns at most; 50 ms is stepped as before.

  The step threshold stays at 20 ms: no new steps.

  A grandmaster change while tracking carried the servo's state over: a step of 0.5 to 2.5 ms overshot by up to 174 us on the host.

  The servo now starts afresh from the clock's frequency on the first Sync after the grandmaster change, if that Sync's time error moved more than 1 us.

  Host cases, 8 Sync/s, new time with that Sync: +-2, 5 and 10 us, and +-0.5, 1, 2.5, 5, 8.8 and 19.9 ms.

  Each overshoots 4 ns at most.

  At the 1 us threshold, -1 us is carried over (324 ns overshoot) and +1 us restarts (4 ns). Both are within the 1 us bound the test holds.

  If the new time arrives a Sync later, the same grandmaster steps, or a short gap rejects that Sync, 0.5 to 2.5 ms still overshoot as before ([#83](https://github.com/kebag-logic/ti-sitara-am65x-bsp/issues/83)).

  That is up to 174 us, with 2 zero crossings. Lock times after a change are informational.

  flexptpd's binary changes.
- The release build in a pinned container, no change to what the boards run. A container build and a host build of one commit give the same images.

  `make release` runs the whole recipe and writes `images/receipt-VERSION.json`: the build's inputs, tools and image hashes ([building in a container](docs/build/container.md)).
- After a 1 s Ethernet link loss, the bridge's Talker streams return about 11 to 12 s after the loss instead of about 30 s.

  On the board, its peer saw no late PDU and no sequence error across the bridge's own link losses.

  Streams from a peer that draws a new address range at the link's return still take about 30 s.

  MAAP probes the address range it held again (IEEE 1722-2016 Table B.7 note a), so every Talker keeps its destination and is declared again at once.

  If another device took the range meanwhile, MAAP takes a new one, and those streams wait out the 29.5 s hold-off as before.

  After `ip link set down` and up, the PocketBeagle 2's Ethernet driver drops what the talker queued while the port was down, instead of sending it seconds late.

  It drops on each port as that port opens, and counts the frames in the port's TX dropped counter (`ip -s link`): 512 per link loss on the board.

  After a clean handover from one grandmaster to another, Talker PDUs carry tu for 0.25 s (Milan v1.2 Annex B.1.1), not 2 s.

  Any other grandmaster change keeps 2 s: one lost, one found from none, or any while flexptpd's block cannot be read.

  Without a grandmaster, tu clears after those 2 s, as before. Outputs first started under a steady grandmaster carry no tu.

  The talker holds tu for each change it reads, also with no output streaming while the USB loopback keeps it running, as on the board.

  So a link loss that makes the bridge its own grandmaster, then finds the other again, holds tu 2 s from the return.

  Without the loopback, outputs restarted under the same grandmaster carry no tu.

  A talker that cannot open AF_XDP logs why before it sends on a packet socket.
- Documentation in one place, no change to what the boards run. Every guide lives under `docs/`; [docs/README.md](docs/README.md) sends integrators, managers and developers each to one entry page.

  The top-level `README.*` copies are gone. Comments in scripts, device trees and root file system files name the `docs/` page instead.

  Local CI checks those names, and checks the uppercase words in shell examples against the placeholder table.
- One entry point per build step, no change to what the boards run. The top-level `Makefile` names them (`make help`): loaders, kernel, root file system, bundle, cards.

  It is the one copy of the release recipe; `tools/test_makefile.py` holds it to its command lines. The three `build-tdm8-uac2*.sh` scripts take their shared kernel and boot menu steps from `scripts/lib/board-build.sh`.
- Configuration in one place, no change to what the boards run. Each board's facts live in `boards/<board>.conf`: U-Boot tree, defconfigs, output folder, staged modules and device trees.

  The build scripts read them there. `tools/check_board_confs.py` and `tools/check-tdm8-env.sh` run in local CI. The [configuration map](docs/build/config-map.md) lists the build knobs and the copies that stay.
- Build reproducibility. The PocketBeagle 2 and SK loaders that `build.sh` makes are the same bytes for one commit, from fresh source trees; the card loaders stay the pinned ones.

  A rerun of the root file system build on the same tree changes nothing; it removes only the kernel modules it installed.

  The MYIR kernel's version string carries the commit date and a fixed build user and host.

  Every build takes the commit date from `tools/version.py epoch`; the kernels' version strings give it in UTC. Without git metadata a build carries the build time instead of failing.
- Build safety, no change to what the boards run. `build.sh` stops at the first failing command.

  The root file system build stops on missing or stale staged kernel modules; `KL_MODDIR_OPTIONAL=1` turns that into a warning.
- The SK-AM62B-P1 runs the PocketBeagle 2's kernel, image and RAUC bundle on an A/B card. Its own files are picked at boot from the device tree.
- USB loopback on every board: the computer's input has 34 channels.

  Channels 33 and 34, "Loopback 01" and "Loopback 02", carry back what the computer plays on output channels 1 and 2, bit for bit.

  The latency is constant (about 6 ms by design), with or without Milan streams ([docs/usb-names.md](docs/usb-names.md#the-loopback)).
- The USB descriptors change only by that: 34 input channels and their 2 names. The output side, the AVDECC model, the streams and the `ios` profile (still 32 × 32) are unchanged.

  `TDM8_LOOPBACK_CHANNELS=0` in `/data/etc/avb/local.env` turns the loopback off.
- On the SK-AM62B-P1, the 3.5 mm jack's microphone is an AVDECC audio cluster, "Jack In", after the 32 outputs.

  A controller maps it into any channel of the last stream output with ADD_AUDIO_MAPPINGS. Unmapped, it carries nothing.

  It is rate-adapted to the media clock, so it is not bit-exact. The SK model ID changes to `0x024B4C534B000102`: an SK keeps no saved settings of the previous model.
- milan-mediad reaches ALSA through one module (`alsa_port.c`), with one policy for every PCM: open, buffer sizes, start and stop, xrun and suspend recovery.

## 4.0.2-rc3

Release candidate for testing, not qualified. It includes the 4.0.2-rc2 changes, which were not published on their own (the first three lines).

- A boot that the deadline reboots first saves its evidence to `/data/log/failed-boot`: the failed health criterion, `dmesg`, syslog and the failed init steps. The newest three are kept.
- The kernel has no GPU or display drivers. The board no longer loads the PowerVR driver and its display helpers (about 1.2 MB), whose probe failed at every boot.
- The M4F's remoteproc driver loads only with diagnostics on, for the observer. A release boot no longer logs a failed firmware load for `am62-mcu-m4f0_0-fw`.
- CLOCK_DOMAIN 0 stays LOCKED while the media clock holds over for a disconnected AAF clock-source stream (5 s).
- SET_CLOCK_SOURCE to a locked source no longer counts an UNLOCKED/LOCKED pair.
- LATE_TIMESTAMP counts only packets that arrived too late to be played.
- Re-patching an input to another talker resets its counters (MEDIA_LOCKED 1, MEDIA_UNLOCKED 0).
- milan-mediad no longer loses on-time PDUs at PTO 0.125 ms. They were lost in bursts about every 195 s, rc1 included.
- The listener's drain and the playout's take, which were free-running, now share one 125 us grid at a fixed half-tick offset.
- The playout never takes a frame whose drain is still in progress.
- GPTP_GM_CHANGED no longer counts this clock standing as grandmaster before any Announce since link-up. It reads 0 after boot, link flaps and flexptpd restarts on an unchanged grandmaster.
- The USB-to-Milan bridge is ported to the TI SK-AM62B-P1 starter kit, Ethernet on RGMII2, built by `build-tdm8-uac2-sk.sh card`. It has not run on an SK board yet.
- On the SK-AM62B-P1, the 3.5 mm headphone jack is an output: clusters "Jack Out L" and "Jack Out R", which a controller maps from a stream input.
- Hosts see USB device revision 40.02 (`0x4002`), as for 4.0.2-rc0 and rc1.

## 4.0.2-rc1

Release candidate for testing, not qualified.

- Fixes 4.0.2-rc0, which never appeared on USB and went back to the previous slot after three boots.
- The cause: the board's shell wrote the USB channel names one line at a time, the kernel kept only the last one, and the USB gadget was not built.
- The talker again sends a slot that woke late while it can still be presented (125 us before its presentation time).
- 4.0.2-rc0 dropped such late slots below half the PTO.
- A forward gPTP step counts as one only past 50 ms, as in 4.0.1; a smaller apparent jump is a late wake.

## 4.0.2-rc0

Release candidate for testing, not qualified.

- Listeners play each sample at its AVTP presentation time; the USB leg follows at a constant 1 ms, the same across starts and relocks.
- Listeners accept AAF frames up to 2.126 ms early (Milan 4.4.2.1); a frame that arrives after the playout lead counts as LATE_TIMESTAMP.
- An AAF media clock source that pauses for up to 5 s is held; its return continues on the held timeline without a restart.
- The talker skips the slots it can no longer deliver in time after a late wake, instead of falling behind; a forward gPTP step is told apart from a stall.
- CLOCK_DOMAIN 0 stays LOCKED on its INTERNAL source; it no longer flaps between LOCKED and UNLOCKED (Milan v1.2 5.3.11.2).
- USB audio names follow the AVDECC names: the streams are "AVB In" and "AVB Out", the channels "AVB In 01".."AVB In 32" and "AVB Out 01".."AVB Out 32".
- Hosts no longer show "Playback Inactive" / "Capture Inactive". A controller's rename of a channel reaches USB at the next boot ([docs/usb-names.md](docs/usb-names.md)).
- New optional USB profile for iPhone and iPad hosts: `TDM8_USB_PROFILE=ios` in `/data/etc/avb/local.env`.
- The iOS profile gives the first two computer-to-network channels front left/right. Apart from that and the names above, the default USB descriptors are those of 4.0.1.
- VERSION accepts a release-candidate suffix `-rcN`. Hosts see USB device revision 40.02 (`0x4002`).

## 4.0.1

- Boot falls back to slot A only after one retry of the environment read; a pending update into B is kept.
- Before, a failed first card access in U-Boot made the first reboot after an update into B come up on A.
- The factory card's `boot.scr` is now built from the tree, with Buildroot's `mkimage`, so the tag rebuilds the whole card.
- The three loaders come from outside the tree and are pinned by sha256. They are byte for byte those of 4.0.0.
- Hosts see USB device revision 40.01 (`0x4001`).

## 4.0.0

Release name "4.00.00". VERSION, tags and file names say `4.0.0`.

- 4.0.0 is the validated 3.96.42 software under a new major version, by owner decision. It rebuilds byte for byte from its tag, like 3.96.42.
- Only the version, the build date and the USB device revision differ from 3.96.42 in the image.
- Since 3.96.40: a grandmaster's frequency change after a takeover is measured over the last 6 s of Sync messages.
- Since 3.96.40: the gPTP daemon builds from its pinned fork revision with this tree's recipe.
- Since 3.96.40: Buildroot is pinned, and the image, the bundle and the SD card rebuild byte for byte from the tag.
- Hosts see USB device revision 40.00 (`0x4000`). From 4.0.0 it packs MAJOR, one-digit MINOR and two-digit PATCH; the build refuses versions it cannot pack.
- New: how to rebuild a release from its tag, the factory card layout and root login are documented.

## 3.96.42

- Rebuild every file of the image, the bundle and the SD card byte for byte from the release tag, in any directory.
- Pin Buildroot (`buildroot.pin`), and take every build date from the BSP commit.
- No functional change from 3.96.41. Hosts see USB device revision 96.42.

## 3.96.41

- Report the grandmaster's frequency change after a takeover from the last 6 s of Sync messages, closer to the rate on the wire.
- The clock's own rate and time at the takeover are unchanged.
- Build the gPTP daemon from the pinned fork revision with this tree's Buildroot recipe, so the release rebuilds bit for bit from its tag.
- Hosts see USB device revision 96.41.

## 3.96.40

- Bring the Ethernet link back sooner after an AVB service restart: the PHY trains while the traffic filters are installed, as at boot.
- Derive the USB device revision from the image version. Hosts see revision 96.40.

## 3.96.39

- Re-admit the Ethernet port after an administrative restart, so it recovers without a reboot.
- Announce the entity as soon as the link returns, then repeat the announcement so a late far side still sees it.
- Never relay USB management traffic addressed to the board itself onto the Ethernet port.
- Keep the AVB services running when the link is toggled rapidly.
- Reset the gPTP lock status on every grandmaster change, so it is reported only after the clock has settled on the new grandmaster.
- Derive the USB device revision from the image version. Hosts see revision 96.39.
- Kernel version string carries the neutral build identity.

## 3.96.34

- Report gPTP lock only after the phase error magnitude settles, so a settling clock is no longer reported as locked.
- Apply the initial gPTP phase at Sync ingress and correct the startup clock prediction.
- Start the admitted AVB stack and copper link training earlier in boot, and keep discovery and clock readiness through startup.
- Decouple control discovery from MAAP, and improve discovery recovery and saved model migration.
- Shorten full-width sample copies in the media path.
- Derive the USB device revision from the image version. Hosts see revision 96.34.

## 3.96.29

- Ship the 32-channel USB bridge with diagnostics off by default.
- Derive the USB device revision from the image version. Hosts see revision 96.29.

## 3.96.21

- Bound milan-ctrld's exit after SIGTERM to its deadline and keep the journal writer's failures visible.
- Give the AEM entity the release as firmware_version, apply the owner's hostname before syslogd, and run milan-rx-filter best effort.
- Keep each CPSW receive steering rule matching while the rx-mode update rewrites it (ethcap 0022).
- Keep CPU 0 responsive under flood: TX NAPI threads by queue, best-effort NAPI time-shared, layout checked before any write (ethcap 0023).
- Strict priority at every DMA and bus arbitration point, one traffic shaper, no round robin (ethcap 0024-0036).
- Start milan-mediad once milan-ctrld's datapath is ready, and bring the AVB USB gadget up before udev's coldplug.
- iproute2 is built from source with libmnl and adds devlink, rdma, vdpa, netshaper, tipc, dcb and dpll.

Known issues:

- The 3.96.11 talker ships; it fails 26 of 38 pacing scenarios. The fix moves to a later build.
- USB audio is not bit-exact under stress. Deferred to a later build.
- Deferred: the grandmaster-rate estimator, AECP p99 latency under stress, three further open issues, and the boot-time target under 15 s.
- Board test harness: the USB entity link-flap test can fail on the host's 0.25 s USB probe under load; 3.96.11 fails it the same way.

## 3.96.11

- Write saved-state journal operations behind from RAM, retrying failed writes, and bound the exit's drain. Install the PRU/M4F observer, off by default.

## 3.96.10

- Keep one USB link netlink socket for the worker's life; split saved-state writes from their sync so slow media meet the program timeout. Preserve assertions.

## 3.96.9

- Respin built-but-not-shipped 3.96.8 with asynchronous USB discovery and repaired SRP/format-change and carrier-origin ADP harness checks. Include the opt-in management CPU policy, disabled by default; preserve priority assertions.

## 3.96.8

- Merge the load-test isolation, evidence and harness fixes with the board fixes for NTP, MAAP persistence and board checks.
- Demote FIFO helpers to checked SCHED_OTHER/nice10; test production entries; preserve assertions.

## 3.96.7

- Stop playout during backoff so intentional queue refill does not count as USB underruns; preserve genuine underrun accounting. Measure loop pitch over its complete observation interval.
- Account for servo tuning application time when estimating the previous grandmaster rate, reset unusable Sync history, and floor the signed frequency-change encoding.
- 3.96.6 was skipped and never shipped; this release combines the intermittent-failure fixes and the grandmaster-change fixes.

## 3.96.5

- Derive the Kebag-Logic prototype model identity and USB serial prefix from entity.conf; retain certification_version 0.0.0.0.

- Preserve live media fixture mappings when replacing NVM test publishers.
- Read control-plane media snapshots without truncatable mappings, retaining the last complete sample and following replacement publishers safely.

## 3.96.4

- Complete CRF multicast setup before accepting packets for a new binding, preventing setup delay from creating late timestamps.

## 3.96.3

- Preserve the selected media clock during datapath snapshot contention, preventing false AAF lock transitions.

- Retain the last complete AECP counter snapshot while its publisher is busy.
- Revalidate the live CRF binding before counting a receive timeout after unbind.

## 3.96.2

- Add monotonic media-path and USB completion diagnostics without changing sample or routing decisions.
- Bound observed kernel waits during host-test teardown and exclude intentional idle silence from transmit diagnostics.
- Preserve unchanged USB audio inputs during binding changes and move receive socket configuration off the audio thread.
- Leave queued control packets in the kernel until the firmware mailbox has room.
- Bracket playout clock and queue-depth sampling to reject preemption-induced timing errors.
- Retain protocol assertions while separating host cleanup and per-input observation windows.
- Dump the queried CPSW port and check port 2 on PB2, avoiding inactive port 1 defaults.
- Restore the Q8 port TX priority map after port open, carrier return and mqprio teardown.
- Check the register lifecycle on the host and after each board qualification event.

## 3.96.1

Fixed local USB entity visibility without an Ethernet link and suppressed duplicate relay copies.

Retains the build-time compiled-device-tree EEE policy check and corrected first-boot checker introduced in 3.96.0.

Adds relay duplicate coverage and board tests for no-link USB discovery, link flaps, reconnects under load, rapid toggles and concurrent streams.

The board test harness also grades registration timing from captured wire events.

Public payloads retain generic first-boot identity and persistent SSH provisioning.

## 3.96.0

Initial versioned Bosphorus bridge release for PocketBeagle 2 with Ethernet Cap, combining USB audio and AVDECC control with Milan Ethernet.

Includes eight traffic queues, ordered control traffic, disabled PAUSE and EEE, talker recovery, asynchronous saved-state updates, and compiled device-tree policy checks.

Board identity and SSH host keys are created at first boot and retained on the persistent partition. Public images contain no provisioned keys.

USB host discovery requires an active Ethernet link. A fix is pending.

The maintainers selected MAJOR 3 and MINOR 96 for this release. Subsequent build changes increment PATCH.
