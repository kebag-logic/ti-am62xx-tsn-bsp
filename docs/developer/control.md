# Control path

**Level: Developer**

The control path is how a controller finds the bridge, reads it and connects its streams. On the board it is one program, `milan-ctrld`.

The full design is in the [milan-linux README](../../milan-linux/README.md#how-the-risc-v-firmware-runs-on-linux).

## How it works

`milan-ctrld` runs the control firmware of the RISC-V Milan end station, unchanged.

On that end station the firmware talks to an FPGA; here a small layer, the *soft fabric*, stands in for it on Linux.

```mermaid
flowchart LR
    Eth[eth0 control frames] <--> Soft[Soft fabric]
    Clock[flexptpd status block] --> Soft
    Soft <--> Ctrl[milan-ctrld: ADP, ACMP, MAAP, AECP, SRP]
    Ctrl --> DP[Datapath block in /dev/shm]
    DP --> Media[milan-mediad]
    Ctrl --> Journal[Journal on /data]
```

*Control in, settings out. The media program reads what control decided from the datapath block.*

The soft fabric reads control frames from `eth0` through a packet socket, keeps the firmware's timers on the monotonic clock, and takes the link state from the kernel.

It reads the clock's state from `flexptpd`'s status block.

The firmware speaks the four discovery and control protocols: ADP announces the entity, AECP serves its descriptors and settings, ACMP connects streams, MAAP claims stream addresses.

SRP reserves bandwidth on the network.

What control decides goes into the *datapath block*, `/dev/shm/milan-datapath`. `milan-mediad` reads it: which streams run, their addresses, the maps and the clock source. `milan-dp` prints it.

At boot the saved state is applied before the entity is announced ([Saved state](state.md)).

## The entity model

The entity's descriptors come from one YAML profile per board: [PB2](../../milan-linux/config/endstation_pb2_bridge.yaml) and [SK](../../milan-linux/config/sk-am62b/endstation_sk_am62b_bridge.yaml).

[`tools/gen-config.sh`](../../milan-linux/tools/gen-config.sh) generates from it every file `milan-ctrld` reads about the entity, through milan-fpga's own generators. The model ID is the one in `entity.conf`, beside the profile.

The entity ID is made from `eth0`'s MAC address at start.

## How to change it

Edit the profile, then regenerate for that board from `milan-linux`.

A change to the descriptors also needs a new model ID, as controllers cache a model by its ID. Set `entity_model_id` in that board's `entity.conf` first: the generator reads it there.

```sh
(cd milan-linux && tools/gen-config.sh)
(cd milan-linux && tools/gen-config.sh "$PWD/.milan-fpga" config/sk-am62b/endstation_sk_am62b_bridge.yaml)
```

The first line is the PB2's, the second the SK's. The generator needs the milan-fpga tree with its submodules and PyYAML ([Prepare once](offline-tests.md#prepare-once)).

Logic changes belong in milan-fpga's firmware, upstream, or in the board's patches under `milan-linux/patches/milan-fpga/`. The soft fabric is `milan-linux/src/softfab.c`.

## Impact

**What can break.** A controller that shows old descriptors, from a changed model kept under the old ID.

Lost maps and bindings, from a new model ID: the new model starts on its defaults.

A generated file that does not match its profile is a build of another entity: `make check` refuses it.

**What to retest.** On the host:

```sh
make -C milan-linux check-config
make -C milan-linux check
```

`check-config` refuses a generated file that does not match its profile, for both boards. `check-compat` runs a la_avdecc controller against the entity ([controller tests](../../milan-linux/tests/milan-compat/README.md)).

On a board: enumerate the entity in a controller, connect a stream, reboot, and check that the binding comes back.

**How to undo.** Revert the profile and `entity.conf`, regenerate, rebuild. The old model's journal is still on `/data`, so its state returns.
