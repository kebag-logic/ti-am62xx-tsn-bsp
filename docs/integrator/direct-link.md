# A direct link without SRP

**Level: Medium**

`AVB_SRP_DOMAIN=none` is for one cable to a peer without SRP. An AVB switch needs the default, `msrp`.

Put the setting in `/data/etc/avb/local.env`. It starts `milan-ctrld` with `-n`: an input that has its talker's answer counts the talker as registered, and every output with an address sends.

## A talker that comes back

With SRP, a talker's lost reservation tells the listener to ask again. Without SRP, the talker's ADP does.

```mermaid
sequenceDiagram
    participant T as Talker
    participant C as milan-ctrld -n
    participant M as milan-mediad
    T->>C: ENTITY_DEPARTING, or an available_index that did not go up
    Note over M: still receives the old address
    C->>T: PROBE_TX_COMMAND, 0 to 1 s after the talker is there
    T->>C: PROBE_TX_RESPONSE with its address
    C->>M: the address, a change only if it moved
```

| What ADP shows | What each input bound to the talker does |
|---|---|
| ENTITY_DEPARTING, or nothing for the talker's `valid_time` | keeps its stream; probes when the talker is back |
| ENTITY_AVAILABLE with an `available_index` that did not go up | probes within about 1 s |
| one ENTITY_AVAILABLE missed | nothing |

An input whose address did not change plays on. The only silence is the talker's own.

A talker that has no address yet answers so. The input asks again after 4 to 5 s.

## When to bind again

**A BIND_RX to the talker output an input already has changes nothing** (Milan v1.2 5.5.3.5.43).

To have the input ask for the address again, send UNBIND_RX, then BIND_RX.

Two cases need that:

- The talker takes another address without a restart. ADP does not show it.
- The talker restarts before the input has heard its first ENTITY_AVAILABLE.

ADP counts only while both ends name the same gPTP grandmaster (Milan v1.2 5.6.4.5.1). After a restart the probe waits for that.

## Where to read it

`milan-ctrld` logs both steps to the system log:

```text
sink 0: its talker departed or started again, to be probed again
sink 0: listening to stream 0200000000020000 at 91e0f000ab10, VLAN 2
```

While the talker is away, `milan-dp` still prints `listening:1` for the input. The controller sees it probing.

## How to change it

| To change | Edit |
|---|---|
| what counts as a restart | `talker_left()` in [milan_ctrld.c](../../milan-linux/src/milan_ctrld.c) |
| what the media plane receives meanwhile | `env_srp()` and `watch_talkers()` there |

Then run `milan-linux/tests/run-netns-talker-return.sh build`. It restarts a talker with four outputs, without SRP and with it.

## Impact

- With SRP nothing of this runs.
- An input of a talker that never comes back keeps receiving its old address, as before. UNBIND_RX or another BIND_RX ends that at once.
- A talker that never raises its `available_index` is probed at each of its ENTITY_AVAILABLEs. The audio plays on.

## References

| Source |
|---|
| Milan v1.2 5.5.3 (listener state machine), 5.6.4 (discovery of the bound talker) |
| [milan-linux: SRP](../../milan-linux/README.md) |
| [Issue #269](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/269) |
