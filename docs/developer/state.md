# Saved state

**Level: Developer**

What a controller sets, the board keeps: bindings, names, formats and maps.

This page says where that state lives, how it is written, and what a change to it can break.

The full design is in the [milan-linux README: saved state](../../milan-linux/README.md#saved-state-13).

## How it works

`milan-ctrld` keeps the controller state in a *journal*: a file on `/data` that copies the layout of the RISC-V end station's flash. The store code is that firmware's own, unchanged.

```mermaid
flowchart LR
    Edit[Controller edit] --> RAM[RAM image of the journal]
    RAM --> Ack[Response to the controller]
    RAM --> Writer[Writer thread] --> File[pwrite to the file]
    File --> Sync[fdatasync]
    Writer -->|failure| Retry[Retry, 10 ms to 1 s] --> Writer
    Bind[Binding change] --> Log[Binding log, its own writer]
```

*An edit is answered from RAM. The card is written behind it, in order.*

Each operation ends in the RAM image, so the control loop never waits on the card. A writer thread puts the operations in the file in issue order, then syncs.

So an answer to the controller does not mean the edit is on the card yet. A power cut keeps an edit only after its sync.

A failed write or sync is done again, backing off from 10 ms to 1 s.

Nothing after it is written meanwhile, and an erase runs only after a good sync.

The queue holds about seventeen saves. A card that writes nothing for that long makes the next save fail, as a flash fault would.

A binding also goes to a separate binding log. It is handed to the log before the ACMP response, and written with one sync per burst just behind it.

At boot the state is restored before any channel opens. So the listener reconnects without a controller.

## One journal per model

Each entity model keeps its own journal, named after the model ID. A new model starts on its defaults; another model's journal is named in one warning and never changed.

That is what lets an A/B fallback find its own state ([Go back by choice](../entry/recover.md#go-back-by-choice)).

At boot, and on `SIGUSR1`, `milan-ctrld` logs the store verdict: the slot and sequence it took, restored or blank bindings, and any read faults.

It does so only with [runtime diagnostics](../runtime-diagnostics.md) on: a stock image logs nothing. Turn them on and reboot before you collect it, then restore the original setting.

## How to change it

The store's shape comes from the entity profile, through milan-fpga's generators: `tools/gen-config.sh` writes `config/nvm_shape_gen.h`. `milan-ctrld` refuses a shape derived for another model ID.

So a change to the entity profile can change the model ID, and with it the journal file.

Follow [A new model ID](control.md#a-new-model-id) for such a change. `make -C milan-linux check-config` refuses a stale generated file.

The writer is [`src/nvm_file.c`](../../milan-linux/src/nvm_file.c), the binding log [`src/binding_log.h`](../../milan-linux/src/binding_log.h).

## Impact

**What can break.** A changed model ID starts every board on its defaults: maps, names and bindings are gone from the controller's view, though the old journal stays on `/data`.

A writer change can lose saves on a slow card, or block the control loop.

**What to retest.** On the host:

```sh
make -C milan-linux check-journal check-nvm-file check-binding-burst
```

`check-journal` covers the model warnings, the erased journals and the file names. `milan-linux/tests/run-netns-model-change.sh` runs old and new daemons against one journal.

On a board: set a map and a name, reboot, and check that both come back.

Then boot the other slot, if it runs another model, and check its own state.

**How to undo.** Revert the change and rebuild. The other models' journals were never changed, so the old image finds its state again.

Keep the AVB service stopped while you recover a journal offline.
