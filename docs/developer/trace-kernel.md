# Developer kernel

**Level: Developer**

A developer build of the kernel with tracers, perf, debugfs and a panic log, for finding what holds a CPU of the media plane.

It is never a release: the release kernel has none of them, and `make release` refuses `KL_DEVELOPER=1` on its command line and drops an exported one.

```mermaid
flowchart LR
    Events[Kernel events] --> Trace[Trace buffer] --> Read[Read in /sys/kernel/tracing]
    Panic[Panic or oops] --> RAM[Reserved RAM] --> Reset[Warm reset] --> Pstore[Read in /sys/fs/pstore]
```

*Two ways to see what the kernel did: a live trace, and the panic log kept over a warm reset.*

## Build it

The developer kernel goes on a [bench card](build-image.md) of its own, never on the card of a working board.

Build the kernel and the root file system with `KL_DEVELOPER=1`, in a fresh output folder:

```sh
export KL_DEVELOPER=1 BR_OUT="$PWD/../buildroot-trace"
make kernel
make rootfs
```

Then make the bundle and the card in the same shell, as in [Build your own card, step 4](build-image.md#4-build), signed with your bench pair on the host.

Both slots of that card hold the developer build.

`tools/in-container.sh` passes `KL_DEVELOPER` on, so `make kernel` and `make rootfs` can run in the container too.

The two exports stay in that shell. Before an ordinary build, run `unset KL_DEVELOPER BR_OUT` or open a new shell.

### A later kernel on that card

Its spare slot already has the `-dev` modules, so the module check of [Try a kernel](deploy-kernel.md) passes there.

Selecting that slot is still to be verified on hardware, as that page notes.

Build with the same flag: `KL_DEVELOPER=1 make dev-config BOARD=pb2`, then `KL_DEVELOPER=1 make dev-kernel BOARD=pb2`.

`KL_DEVELOPER=1` merges [`developer.config`](../../res/kernel/developer.config) over the boards' configuration.

It also adds the panic log's RAM to the PocketBeagle 2 device trees ([`apply-panic-log.sh`](../../res/tdm8-pb2/apply-panic-log.sh)). The SK-AM62B-P1's device tree has its own.

`make rootfs` then also builds rtla and perf from the same kernel tree ([`pb2-kernel-tools`](../../br2-external/package/pb2-kernel-tools/Config.in)).

## Tell it from a release

| Where | Developer kernel | Release |
|---|---|---|
| `uname -r` | `7.3.0-tdm8-pb2-rt-dev` | `7.3.0-tdm8-pb2-rt` |
| `/sys/kernel/tracing/available_tracers` | present | absent |

The bundle carries the same `VERSION` and USB `bcdDevice` as its base ([Versioning](../versioning.md)).

## What it has

| Item | Use |
|---|---|
| Event tracing | `sched`, `irq` (with `softirq_raise`, `softirq_entry`, `softirq_exit`), `timer`, `napi`, `net`, `rcu`, `workqueue`, `xdp` |
| Function and function graph tracers | patched in only while selected (`DYNAMIC_FTRACE`) |
| Snapshot buffer | a frozen copy of the ring buffer |
| Histogram triggers, synthetic events | latency histograms and triggers on them |
| `osnoise`, `timerlat` | what else a CPU runs, and a timer thread's wakeup latency per CPU |
| Stack traces | an event's kernel stack (`stacktrace` trigger) |
| Uprobes, BPF on events | on by the kernel's defaults once tracing is; nothing here uses them |

## What it leaves out, and why

| Item | Why |
|---|---|
| `irqsoff`, `preemptoff` tracers | they hook every interrupt and preemption toggle, a cost on `PREEMPT_RT` even with no tracer running |
| Wakeup, hardware-latency and stack tracers, syscall events | not needed for the hold search |

## Cost with no tracer running

| Item | Cost |
|---|---|
| Each kernel function | four NOP instructions, two before its entry and two at it; functions aligned to 8 bytes instead of 4 |
| Each tracepoint | a patched-out branch |
| Ring buffers | one page per CPU at boot; grown when tracing is first used or `buffer_size_kb` is written |

Measure it before reading a trace: a run with tracing off must give the release's skip and gap rates within run-to-run spread.

## Use it

[Tracing a talker skip](../../validation/pb2-tsn/trace-skip.md) freezes the trace when a talker skips a slot and names the work that held its CPU.

## Read a panic after the reset

The kernel keeps its last text in 1 MiB of DDR (ramoops), which a warm reset does not clear. A power cut loses it.

| Board | Address | Panic records | Console | User notes | Function trace |
|---|---|---|---|---|---|
| PocketBeagle 2 | `0x8e100000` | 8 of 64 KiB | 256 KiB | 128 KiB | 128 KiB |
| SK-AM62B-P1 | `0x9ca00000` (its own device tree's) | 30 of 32 KiB | 32 KiB | 32 KiB | none |

```sh
mountpoint -q /sys/fs/pstore || mount -t pstore pstore /sys/fs/pstore
ls -l /sys/fs/pstore
cp /sys/fs/pstore/* /data/
```

| File | Content |
|---|---|
| `dmesg-ramoops-N` | the kernel log up to a panic or oops, the newest record's worth |
| `console-ramoops-0` | the console of the boot before, also after a watchdog reset |
| `pmsg-ramoops-0` | what user space wrote to `/dev/pmsg0` |
| `ftrace-ramoops-0` | PocketBeagle 2 only: the last functions, if `/sys/kernel/debug/pstore/record_ftrace` was `1` |

- Read it in the first boot after the reset, in a slot that has this kernel: another image uses that RAM as ordinary memory.
- Copy the files first. Deleting a `dmesg` file frees its record; with all records in use, the next panic overwrites one.

## Back to a release kernel

A release card's spare slot refuses a developer kernel: its module release ends in `-dev`, and [Try a kernel](deploy-kernel.md) needs a matching module folder on the spare.

To return from a bench card, flash a release card ([Flash the card](../FLASH.md)). Remove `../buildroot-trace` when you no longer need it.

**Impact.** The tracers cost little while off, as above, but a running trace adds load to the CPU it watches. Compare skip and gap rates with tracing off first.

**Retest after the return.** `uname -r` names the release kernel again, without `-dev`, and `/sys/kernel/tracing/available_tracers` is absent.

## References

| Source |
|---|
| [`developer.config`](../../res/kernel/developer.config) |
| [`k3-am62-pocketbeagle2-panic-log.dtso`](../../res/tdm8-pb2/k3-am62-pocketbeagle2-panic-log.dtso) |
| [`build-tdm8-uac2-pb2.sh`](../../build-tdm8-uac2-pb2.sh) |
| [Kernel configuration](../build/config-map.md#kernel-configuration) |
| [Tracing a talker skip](../../validation/pb2-tsn/trace-skip.md) |
