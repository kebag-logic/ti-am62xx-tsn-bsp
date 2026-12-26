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
| ENTITY_AVAILABLE missed, the next one heard before `valid_time` ends | nothing |

While it probes, an input keeps receiving its old stream ID and address. If the answer names the same, nothing changes for it.

The talker's own silence stays. If it is long, or the talker's clock starts anew, the input can lose lock and lock again.

A talker that has no address yet answers so. The input asks again after 4 to 5 s.

## When to bind again

**Binding the same output again does not refresh its address** (Milan v1.2 5.5.3.5.43). Send UNBIND_RX, then BIND_RX.

Two cases need that:

- The talker takes another address without a restart. ADP does not show it.
- The talker restarts before the input has heard its first ENTITY_AVAILABLE.

A talker counts as there only once both ends name the same gPTP grandmaster and domain (Milan v1.2 5.6.4.5.1). Until then the probe waits.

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
| what counts as a departure or restart | `shows_talker_left()` in [milan_ctrld.c](../../milan-linux/src/milan_ctrld.c), asked by `on_adp()` for each ADP frame |
| when the input probes | `watch_talkers()` there |
| how long the old stream stays | `env_srp()` and `end_kept_stream()` there |

Then run `milan-linux/tests/run-netns-talker-return.sh build`. It restarts a talker with five outputs, without SRP and with it.

## Impact

- With SRP nothing of this runs.
- An input of a talker that never comes back keeps receiving its old address, as before. UNBIND_RX, or BIND_RX to a different output, ends that at once.
- A talker that never raises its `available_index` is probed at each of its ENTITY_AVAILABLEs, and a controller sees the inputs go to probing each time. The audio plays on.

## References

| Source |
|---|
| Milan v1.2 5.5.3 (listener state machine), 5.6.4 (discovery of the bound talker) |
| [milan-linux: SRP](../../milan-linux/README.md) |
| [Issue #269](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/269) |
