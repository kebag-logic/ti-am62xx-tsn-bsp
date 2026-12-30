# Continuous integration

**Level: Developer**

This page says which checks a change must pass, who runs each, and what they cannot catch.

```mermaid
flowchart LR
    Change --> Local[Your checks: make check, privacy scan]
    Local --> PR[Pull request]
    PR --> Signed[Signed local CI at the head]
    Signed --> Review[Review of that head]
    Review --> Merge
```

*From a change to a merge. A new push starts again at the signed run.*

## Before you push

Run these on your [build host](host.md), from the repository root:

```sh
PATCHED_KERNEL=KERNEL_DIR FLEXPTP_TREE=FLEXPTP_DIR make check
python3 tools/check_privacy.py --commits origin/main..HEAD
```

`make check` runs `tools/local-ci.sh`: the version gate, the documentation checks and the suites that [Offline tests](offline-tests.md#the-suites) marks as in `make check`. Run the others by hand when your change touches them.

It is made of parts, and CI runs each as a job of its own: [the parts of `make check`](#the-parts-of-make-check).

The second line is [the privacy scan](#the-privacy-scan), a CI job of its own. Put the branch your pull request targets in place of `main`.

For a change to the documentation only, the [quick checks](offline-tests.md#quick-checks) cover most of it. Run `make check` before the pull request anyway: it is what the signed run runs.

An outside contributor posts the result of both on the pull request. A maintainer then makes the signed run.

## Local CI (mandatory)

No pull request is reviewed or merged without a signed local CI run at its current head.

The maintainers' runner executes every step of every job of the four workflows, for `push` and `pull_request`. It runs on their own host, without a container or act.

It is started with `--env ACT=true`, which the [QEMU smoke test](qemu-smoke.md) needs, and its manifest records that value.

Steps that only prepare a hosted runner, such as installing packages, are skipped and named in the log. The signing tool then writes a manifest and signs it.

So a package added to `checks.yml` must be put on the maintainers' host too. Until it is there, [a check that needs it](#a-skipped-check-fails) fails in the signed run.

The manifest holds the head, the base, each workflow file's sha256 and each job's result. The pull request records the head, the manifest's sha256 and the result.

A new push needs a new signed run: a run of an earlier head is not evidence for the current one. GitHub Actions runs are informational and never replace it.

Reviewers with the maintainers' public key check the signature, and that the manifest names the current head. The key is not in this repository.

### The runner's tool cache

`make check` needs the pinned Go of [`go.pin`](../../host/telemetry/go.pin). [`tools/go-toolchain.sh`](../../tools/go-toolchain.sh) takes it from a tool cache, else fetches it there from go.dev. It never takes a Go from `PATH`.

```mermaid
flowchart LR
    Runner[Runner exports RUNNER_TOOL_CACHE=DIR] --> Job[Each job]
    Job --> Tool[tools/go-toolchain.sh]
    Tool --> Cached[DIR/kl-bsp-go/go1.22.12.linux-ARCH]
    Tool -->|missing| Fetch[Fetched once, sha256 checked] --> Cached
    Job --> Schema[tools/dt-schema.sh]
    Schema --> Kept[DIR/kl-bsp-dtschema/dtschema-VERSION-KEY]
    Schema -->|missing| Pypi[Fetched once, each sha256 checked] --> Kept
    Job --> Smoke[tools/qemu-smoke/smoke.py]
    Smoke --> Card[DIR/kl-bsp-card/SHA256.img.xz]
```

*Where a job finds Go, the device tree schema checker and the QEMU smoke test's card.*

The runner gives each job a fresh `HOME`. It should export a persistent `RUNNER_TOOL_CACHE`, a folder that outlives its jobs, to each job.

Then Go is fetched once per runner. Without it, each job fetches it into its own `HOME`, about 2 s and 70 MB.

[`tools/dt-schema.sh`](../../tools/dt-schema.sh) keeps the kernel's schema checker the same way, about 7 MB from PyPI in 12 s.

It needs Python 3.12 or later with pip and its C headers, and a C compiler.

For a machine without internet, copy the cache entry from one with the same Python version and processor.

Hosted runners set `RUNNER_TOOL_CACHE` themselves. A runner without Go or the checker and without internet fails `make check`, saying why.

`qemu-smoke` takes its pinned card from the same cache, as `kl-bsp-card/SHA256.img.xz`. A published card is fetched there once, from the URL in `card.pin`.

A release candidate's card has no URL. It is placed in the cache by hand, once per candidate. Without it the job fails.

The workflow installs nothing for `qemu-smoke`. The runner's host provides QEMU at its pin and the other tools the [QEMU smoke test](qemu-smoke.md#impact) lists.

To move to another folder, change the exported value. Impact: the next job fetches Go again, and the card is placed again; the old folder can be removed.

### Replay a job with act

Anyone can replay the jobs with [act](https://github.com/nektos/act). You need act 0.2.89, Docker, `gh` and `jq`.

Check out the pull request's head and fetch the branch it targets. From the repository root, write the event, with the pull request's own base:

```sh
pr=PR_NUMBER
event=$(mktemp)
gh pr view "$pr" --json number,title,body,headRefName,headRefOid,baseRefName,baseRefOid |
  jq '{pull_request: {number, title, body, head: {ref: .headRefName, sha: .headRefOid},
    base: {ref: .baseRefName, sha: .baseRefOid}}}' >"$event"
git cat-file -e "$(jq -r .pull_request.base.sha "$event")" &&
  [ "$(jq -r .pull_request.head.sha "$event")" = "$(git rev-parse HEAD)" ] && echo ready
```

After `ready`, replay the privacy scan:

```sh
act pull_request -j privacy -e "$event" -P ubuntu-24.04=catthehacker/ubuntu:full-latest
```

The event carries the title, body and branch, so `privacy` scans them as GitHub would.

`make-check` needs more than Docker's default permissions, on any host: [its options](#replaying-make-check-with-act) give the job the host's devices and processes. Replay only code you have read that way.

## The workflows

GitHub Actions runs two workflows: [`checks.yml`](../../.github/workflows/checks.yml) on every pull request and every push to `main`, [`privacy.yml`](../../.github/workflows/privacy.yml) on every pull request.

Two more run on every pull request in the signed local CI only: [`timing.yml`](../../.github/workflows/timing.yml) and [`qemu-smoke.yml`](../../.github/workflows/qemu-smoke.yml).

They ask for a runner label no GitHub-hosted runner has, so GitHub never runs them.

| Job | When | What |
|---|---|---|
| `make-check`, a job for each part but `timing` | each pull request and each push to `main` | each patches a kernel tree (`./build-tdm8-uac2-pb2.sh shim`), clones the flexPTP fork at its pin, then runs its part of `make check`. The last three also fetch the milan-fpga tree at its pin. Together: the version gate, the documentation checks and the suites [marked as in it](offline-tests.md#the-suites) |
| `privacy` | each pull request | [the privacy scan](#the-privacy-scan) of every commit of the pull request, and of its title and body |
| `timing` | each pull request, local CI only | [the part `timing`](#the-checks-that-measure-time) of `make check` |
| `qemu-smoke` | each pull request, local CI only | boots the pinned release card under QEMU with DIAG off and on: [QEMU smoke test](qemu-smoke.md) |

An edit of a pull request's title or body runs the privacy scan again. It has a workflow of its own, so the edit leaves the `make-check` result in place.

No job uses a secret, reaches a board or publishes anything. The workflow's token can only read the repository; the checkout does not keep it.

No image is built: a release build takes Buildroot an hour, and [the container](../build/container.md) and its receipt cover it. `qemu-smoke` boots a pinned card instead.

### The parts of `make check`

**Level: developer.** In one job, `make check` had come to more than its 30 minutes on a busy host. So it is cut in parts.

A job of `make-check` has 45 minutes now, as slow package servers alone have once taken 17. The jobs `timing` and `qemu-smoke` keep their 30.

```mermaid
flowchart LR
    Check[make check] --> Scripts[scripts: version gate, build and documentation tools]
    Check --> Board[board: the board scripts' self-test]
    Check --> Kernel[kernel: kernel patches, PHY, packet filters]
    Check --> Media[media: flexPTP, USB, telemetry, control relay]
    Check --> Programs[programs: milan-linux's test programs]
    Check --> Control[control: its daemons, as a controller and the bridges see them]
    Check --> Streams[streams: its daemons' streams, the board observer]
    Check --> Timing[timing: the audio path, against the clock]
```

*`make check` runs the parts one after the other. CI runs them side by side, each in a fresh clone.*

| Part | Time seen, on GitHub and on our own processors | On GitHub too |
|---|---|---|
| `make check-scripts` | 2 to 3 min | yes |
| `make check-board` | 7 to 12 min | yes |
| `make check-kernel` | 10 to 12 min | yes |
| `make check-media` | 12 to 19 min | yes |
| `make check-programs` | 6 to 12 min | yes |
| `make check-control` | 15 to 17 min | yes |
| `make check-streams` | 5 to 6 min | yes |
| `make check-timing` | about 18 min | no |

The parts are the functions `part_scripts`, `part_board` and so on of [`tools/local-ci.sh`](../../tools/local-ci.sh). Each asks only for the variables of `make check` that it reads.

The last four are also targets of milan-linux: `make -C milan-linux check` runs them all. In CI, `streams` adds the board observer's tests and the one AF_XDP check that needs root.

**How to modify.** Put a new check in the function it belongs to, one command a line. Start it with its program, such as `sh` or `python3`, not by its path.

A test of milan-linux goes into its Makefile instead: `check-programs: check-NAME` beside its rule, or a line in the recipe of `check-control` or `check-streams`.

For a new part, add a function and list its name in three places: `PARTS`, the `Makefile`'s `CHECK_PARTS`, and `part:` in `checks.yml`.

**What guards it.** [`tools/test_local_ci_parts.py`](../../tools/test_local_ci_parts.py) runs the script with stand-ins that only note each command.

It fails if a check is in no part or in two, or is not started by one of those programs. It also fails if the three lists differ.

Each job runs it before its part, so a part missing from `checks.yml` is reported by the parts left.

**Impact.** A check moved between parts still runs once in every signed run. A part that nears 25 minutes needs a check moved out of it, not a longer limit.

### Every test runs, or is named

**Level: developer.** A test that nobody adds to the list never runs in CI. It can stop building, or guard nothing, for months. Three had stopped building.

[`tools/test_every_check_runs.py`](../../tools/test_every_check_runs.py) looks for such tests. It starts from `tools/local-ci.sh` and the workflows, and follows the make targets and scripts they name.

It fails on a check or test target, or on a file with a test's name, that it does not reach. It takes 10 s.

A C test counts as run where a recipe or a script starts its program. To build it is not enough, and a name in a comment does not count.

It does not look for tests in Go or C++, nor for a test whose name does not say so.

**How to modify.** Add your test to a part. If CI cannot run it, name it in `LEFT_OUT` with the reason: a board, a tool that CI does not have.

**Impact.** An entry that CI does run, or that is gone, fails too. So the list says what "CI is green" does not cover.

### The checks that measure time

**Level: developer.** Some checks play audio through the daemons and count each frame. Others look for an event within milliseconds.

They need CPUs that wake up within a fraction of a millisecond.

They measure that first, and refuse a host that is too slow (exit 3). The last line then says REFUSED, with the measurement.

The part also refuses fewer than 8 CPUs, as each test is a dozen threads and programs. On three CPUs they waited for each other, up to 2.8 ms.

The talker sends a packet every 0.125 ms. A few such waits in a row can cost packets, with no fault in the code.

A refused check has not run. It says nothing about the code, and the job is not green.

All these checks are in the part `timing`. A hosted runner is too slow for them, so the part runs in the signed local CI only.

The runner keeps CPUs for it, where nothing else runs. It names them in `TIMING_CPUS`, a list of 8 or more such as `0-7`. Without it, the part runs on any CPU.

**Try it.** `TIMING_CPUS=0-7 make check-timing`.

**How to modify.** Does your check of a daemon fail on a busy host only? Let it ask the host first, and put it into `check-timing`: see [`run-netns-tu.sh`](../../milan-linux/tests/run-netns-tu.sh).

A program with a short limit has a second way: it takes off the time the kernel kept it from a CPU. [`kept_waiting.h`](../../milan-linux/tests/kept_waiting.h) counts it. Such a test runs anywhere.

A check that must act at an exact moment has a third way: it repeats until enough of its tries were on time. See [`acmp-bind-probe.py`](../../milan-linux/tests/acmp-bind-probe.py).

If too few were on time, it says REFUSED and ends with 3. It blames the daemon only for what the daemon did.

Take the time of a frame from the kernel, not from your program: `receive()` in [`peer.py`](../../milan-linux/tests/peer.py) does it.

**What can break.** A host that is on time at first and late afterwards. The check then fails, and prints how late the host was during the run.

Run it again on CPUs of its own, and report both results.

### Checks with AF_XDP sockets

**Level: developer.** An AF_XDP socket locks memory, and Linux counts that for all processes of a user together.

Two such checks at a time can pass the limit, and one fails.

So each starts through [`in-turn.sh`](../../milan-linux/tests/in-turn.sh). It holds one lock for each user of the machine, across jobs and work trees.

**How to modify.** Start a new check of that kind the same way: see [`run-netns-counters.sh`](../../milan-linux/tests/run-netns-counters.sh).

**Impact.** Two jobs wait for each other here, for less than a minute each time. After 15 minutes without a turn the check fails and says so.

### A skipped check fails

**Level: developer.** Some checks need a tool that your machine may not have. The board scripts' self-test and the image check's tests then name it, and go on.

In CI (`CI=true`) that is a FAIL: a skip looks like a pass.

**How to modify.** In [`selftest.sh`](../../validation/pb2-tsn/selftest.sh), report a check that this machine cannot run with `skip`. Say what is missing.

In [`test_check_image_files.py`](../../tools/test_check_image_files.py), name the tools a test needs with `@needs`.

A tool that a new check needs goes into the "Host packages" step of `checks.yml`.

**Impact.** The other tests do not have this rule yet ([#259](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/issues/259)).

### Change a workflow

Each workflow file's sha256 is in the manifest, so an edit of `checks.yml` or `privacy.yml` changes what the signed run executes.

Such a pull request needs a new signed run at its head, like any other.

**What can break.** A job that no longer runs a check, or fails on every host.

**What to retest.** `make check` locally, then the signed run. **How to undo.** Revert the workflow commit.

## Replaying `make-check` with act

A hosted runner is a whole VM. Under [act](https://github.com/nektos/act), its jobs need three container options to see the same machine:

```sh
act pull_request -j make-check -P ubuntu-24.04=catthehacker/ubuntu:full-latest \
  --privileged --container-options "--pid=host -v /dev:/dev"
```

| Option | What needs it |
|---|---|
| `--privileged` | the loop devices of `tools/test_growrootfs.py`, and `unshare` for the namespace tests |
| `-v /dev:/dev` | the partition nodes, such as `/dev/loop0p2`, that the host's udev makes after the container starts |
| `--pid=host` | a PID 1 that reaps exited processes, which the start-up tests wait for, and the NAPI kernel threads the veth test reads |

Without them, the job's setup steps pass and `make check` fails. With them, the job gets the host's devices and processes, so run it on a host that may run root tests.

`--matrix part:kernel` replays one part only.

## The privacy scan

[`tools/check_privacy.py`](../../tools/check_privacy.py) refuses a pull request that would publish a private identifier.

It reads every added line, message, author and committer of every commit: a public branch shows each commit, not only the sum.

Of a merge, it reads what the merge adds to git's own merge of its parents. Of a pull request, it also reads the title, body and branch name.

It knows two kinds of rule.

Shapes: home and scratch paths, private IPv4 addresses, unicast MAC addresses and the clock identities and IPv6 addresses made from them, USB serial paths, e-mail addresses outside the project's domains.

So a commit's author and committer need an address of those domains or GitHub's noreply one.

The script lists the exceptions, each with its reason.

Words: [`tools/privacy-words.sha256`](../../tools/privacy-words.sha256) holds the sha256 of each word kept out of the tree, such as the names of hosts and labs. It never holds the word.

A token matches when its hash is listed: a word in any case or exactly as written, the start of a word, or two or three words in a row.

So does each part of a token split at `.`, `-`, `_` or a camelCase join.

A finding names the commit, the file and line, and the rule, never the text, so the job's public log does not publish what it found.

To add a word, run `python3 tools/check_privacy.py --hash WORD`, with `--kind prefix`, `exact` or `phrase` if needed. Add the line it prints to the list, and nothing else. It refuses a word that no line could match.

The workflow runs the scanner and the list of the pull request's base, so a pull request cannot weaken them.

Run the scan before you push: `python3 tools/check_privacy.py --commits origin/main..HEAD`, with the branch your pull request targets in place of `main`.

What it cannot do:

- A hash hides a word from a reader, not from a guess: anyone can hash a candidate and look for it in the list.
- It does not read binary files; their bytes match shapes by chance.
- It does not judge what is already on `main`.
- A pull request can change `privacy.yml` itself; review must catch that.
- It knows the words in its list and the shapes above. Reading the change in review stays the real check.
