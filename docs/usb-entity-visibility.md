# Local entity visibility on USB

**Level: Developer**

The USB network is a controller transport. Removing the Ethernet cable must not remove the Bosphorus Bridge entity from that controller.

`milan-linux/src/usb_control.c` gives the existing entity a bounded ADP/AECP/ACMP socket on usb0, using the same entity ID, source MAC, model, configuration and interface index.

This does not create another media interface or change Ethernet SRP, gPTP, MAAP, stream bindings or queues.

The socket appears automatically when usb0 appears, including after daemon startup. Carrier and device replacement are checked every 250 milliseconds of service.

The existing ADP state machine supplies USB advertisement timing and discovery handling. Its carrier is USB carrier.

Ethernet advertisements still follow Ethernet carrier. Link restoration requests advertising within the existing zero-to-four-second Milan delay.

The available index survives carrier loss and increments after each successful advertisement. Shutdown sends a departure on each transport. Restart resets the index.

Local AECP/ACMP transmissions go directly to USB. The Ethernet copy carries reserved mark 0x40000000, preventing a second copy from the relay.

The relay no longer injects duplicate USB requests into the local Ethernet packet socket. It still forwards permitted traffic to remote Ethernet entities.

The USB socket admits only subtypes FA, FB and FC. No gPTP, MRP/SRP, AVTP stream data or MAAP uses it.

USB control uses priority 6 and the reserved mark, avoiding best-effort demotion. MRP is serviced first; each USB service pass drains at most 64 frames.

Existing mailbox rate limits and the [traffic priority order](traffic-priority.md) remain unchanged.

Previously, `softfab.c:tx_flush` sent every entity frame through Ethernet. Ethernet carrier also governed local ADP advertisements. Relay mirroring could not provide an independent USB advertisement lifetime.

```mermaid
flowchart LR
    Ctrl[milan-ctrld: one entity] --> EthSock[eth0 socket]
    Ctrl --> UsbSock[usb0 socket: ADP, AECP, ACMP only]
    EthSock --> EthAdv[Advertised while eth0 has carrier]
    UsbSock --> UsbAdv[Advertised while usb0 has carrier]
```

*One entity, two carriers. Pulling the Ethernet cable leaves the USB advertisement running.*

## How to change it

The USB control socket takes only AVTP frames, EtherType `0x22f0`, of three subtypes: ADP `0xfa`, AECP `0xfb` and ACMP `0xfc`. A classic BPF program, the [receive filter in `usb_control.c`](../milan-linux/src/usb_control.c#L189), holds that list.

| # | Instruction | If true | If false |
|---|---|---|---|
| 0 | load the EtherType | | |
| 1 | is it `0x22f0`? | 2 | skip 5: to 7, reject |
| 2 | load the subtype | | |
| 3 | is it `0xfa`? | skip 2: to 6, accept | 4 |
| 4 | is it `0xfb`? | skip 1: to 6, accept | 5 |
| 5 | is it `0xfc`? | 6, accept | skip 1: to 7, reject |
| 6 | accept, up to 2048 bytes | | |
| 7 | reject | | |

Each jump counts the instructions it skips, so an added compare moves every target after it.

For a fourth subtype, insert its compare between 4 and 5, with a true jump of 1.

Then raise by one each jump that crosses the new line: the EtherType test's false jump to 6, and the `0xfa` and `0xfb` true jumps to 3 and 2.

A jump left unchanged lands on the wrong return, accepting what it should reject.

On the host, `make -C milan-linux check-backpressure` sends 100 AECP frames through this socket, on a veth pair named `usb0`.

It checks that AECP still passes, not that other frames are refused. `make sim` and the relay test do not open this socket.

So also check on a board. Rebuild and deploy the three programs as in [Example 2](developer/build-one-piece.md#example-2-daemon-code), then check that a controller over USB still discovers and controls the entity.

## Impact of a change

**What can break.** The entity can vanish from a USB controller when the Ethernet cable is out, or appear twice when the relay's duplicate suppression fails.

**What to retest.** `sudo unshare -nm python3 validation/control-relay/test_netns.py --output NEWDIR` for duplicate suppression, and `make -C milan-linux check` for the daemon.

On a board: discover the entity over USB with the Ethernet cable out, plug it in, and check that the entity appears once.

**How to undo.** Revert the change to `milan-linux/src/usb_control.c` and redeploy the [three programs](developer/build-one-piece.md#example-2-daemon-code), or reboot after a temporary deploy.

## Protocol references

IEEE 1722.1-2021 sections 6.2.2.5 and 6.2.2.15 define advertisement lifetime and available index. Section 6.2.4 and Figure 6-2 define entity advertisement.

IEEE 1722.1-2021 sections 6.2.5.2.1–2 cover interface transmission.

Sections 6.2.7.1.5–6 and 6.2.7.2, with Figure 6-5, cover carrier changes.

Milan v1.2 sections 5.6.1 and 5.6.3.5.3 cover readiness and link restoration.

Sections 5.6.3.5.6/10 and Table 5.50 cover link loss and timers.

Milan v1.2 section 5.3.8.10 and Table 5.4 distinguish input counter reset on binding from persistent output start/stop counters.

IEEE 802.1Q-2018 section 10.7.6.3 defines Applicant transmission actions. With Milan Table 4.3's five-second LeaveTime, LeaveAll alone does not establish withdrawal when declarations resume.

## Validation

Host tests cover no-link discovery, 20 link cycles, loaded reconnects, rapid toggles, concurrent streams and daemon resource growth. Relay namespace tests cover duplicate suppression.

Physical audio, pacing and hardware priority require separate board qualification. Native host results do not establish those properties.
