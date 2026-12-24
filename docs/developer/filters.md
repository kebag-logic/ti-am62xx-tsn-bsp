# Packet filters

**Level: Developer**

The board sorts and copies traffic with small classic BPF programs, attached with `tc`. This page says where each one comes from, how to read it and how to change it.

The order they enforce is in [Traffic priority](../traffic-priority.md); the USB relay that uses several of them is in [USB control bridge](../control-relay.md).

## Where they come from

Every classic BPF program the board attaches with `tc` comes from `validation/pb2-tsn/prio_bpf.py`. Each is labelled assembly there, in `SOURCES`, with a comment saying what it matches.

The socket filters `milan-linux` attaches in C, such as `usb_control.c`'s, are not `tc` programs and are not in `prio_bpf.py`.

`avb-prio.sh`, `control-relay.sh` and `usb-net-priority.sh` carry bytecode strings. The four `/etc/avb/*.bpf` files hold the others. A `# prio_bpf.py [--list] NAME` comment names each one's program.

`validation/pb2-tsn/test-prio-bpf.py`, run by `tools/local-ci.sh`, fails when a string or file differs from its program. It prints the program's name and a diff of the two listings.

Print a program's bytecode, or regenerate a file:

```sh
python3 validation/pb2-tsn/prio_bpf.py NAME
python3 validation/pb2-tsn/prio_bpf.py 'MIRROR_SHARED' \
    > br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/control-relay.bpf
```

A script's string is replaced by the printed line.

Read a program: one line per instruction, `L<n>`, with the source's labels, and EtherType, AVTP subtype and PCP names. `-> T / F` are the targets when the test is true and false:

```sh
python3 validation/pb2-tsn/prio_bpf.py --list 'MIRROR_AVDECC'
```

See what the board runs, on the board, one hook per command. Each `bpf` filter shows its `pref` and its `bytecode '...'` string. With `-s`, a filter with actions shows their counters:

```sh
tc -s filter show dev eth0 ingress
tc -s filter show dev eth0 egress
tc -s filter show dev usb0 ingress
tc -s filter show dev usb0 egress
tc -s filter show dev usb0 parent 51:
tc -s filter show dev cr-u ingress
tc -s filter show dev cr-u.0 ingress
```

`dev usb0 parent 51:` is the USB root `prio` qdisc: `USB_CONTROL`, `USB_DATA` and the drop. Its two band filters only pick a `flowid`, so they show no action counters.

The mark `0x40000000` means "do not mirror again". The relay's copies carry it, and so does the board's own ATDECC while `milan-ctrld`'s USB transport is up. A `MARKED_AVDECC` hit is either.

Match a string to the source: give `--list` the `bytecode` field as printed. It names the program when the string equals one; otherwise it prints `no program of prio_bpf.py` and still lists the instructions.

```sh
python3 validation/pb2-tsn/prio_bpf.py --list '4,32 0 0 4294963220,69 1 0 1073741824,6 0 0 1,6 0 0 0'
```

| Program | Device and hook | pref | Carried in |
|---|---|---|---|
| `UNTAGGED`, `TAGGED_NOT_SR`, `NETCTL`, `AVDECC`, `MRP` | `eth0` egress | 48001 to 48005 | `avb-prio.sh` |
| `MARKED_AVDECC` | `eth0` egress | 49150 | `control-relay.sh` |
| `UNMARKED` | `usb0` egress | 49151 | `control-relay.sh` |
| `MIRROR_AVDECC` | `eth0` ingress and egress, `usb0` ingress | 49152 | `control-relay-avdecc.bpf` |
| `MIRROR_SHARED` | `eth0` ingress and egress, `usb0` ingress | 49153 | `control-relay.bpf` |
| `USB_AVDECC`, then `NOT_PRIORITY_TAGGED` | `cr-u` ingress | 49151, 49152 | `control-relay.sh` |
| `RELAY_CONTROL` | `cr-u.0` ingress | 49151 | `control-relay.sh` |
| `USB_CONTROL`, `USB_DATA` | `usb0` root `prio` qdisc | 1, 2 | `usb-net-control.bpf`, `usb-net-data.bpf` |
| `MATCH_ALL` | `usb0` egress; root `prio` qdisc | 10; 3 | `usb-net-priority.sh` |

## Impact of a change

**What can break.** A filter that matches too much or too little puts traffic in the wrong queue, or lets the relay copy what it should not.

**What to retest.** `python3 validation/pb2-tsn/test-prio-bpf.py` on the build host: it fails when a shipped string or file differs from its program.

Then the relay test of [USB control bridge](../control-relay.md#impact-of-a-change), and `check-prio.sh` on a board.

**How to undo.** Revert the program in `prio_bpf.py`, regenerate the string or file, and rebuild.
