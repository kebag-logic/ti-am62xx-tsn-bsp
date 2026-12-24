# Continuous integration

## Local CI (mandatory)

No pull request is reviewed or merged without a signed local CI run at its current head.

- The maintainers' runner executes every step of every job of both workflows on one of their own hosts, for the `push` and the `pull_request` event. It uses no container and no act.
- Steps that only prepare a hosted runner, such as installing packages, are skipped; the run's log names each one.
- The maintainers' signing tool writes a manifest of the head, the base, each workflow file's sha256 and each job's result, then signs it.
- The pull request records the head, the manifest's sha256 and the result: every job `success`, or the jobs that failed.
- A new push needs a new signed run. A run of an earlier head is not evidence for the current one.
- Reviewers who hold the maintainers' public key check the signature, and that the manifest names the current head. The key is not in this repository.
- GitHub Actions may still run the same workflows. Those runs are informational: nobody waits for them, and they never replace the signed local run.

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

An outside contributor can post the result of `privacy` and of `make check` run on their host. A maintainer then makes the signed run.

## The workflows

GitHub Actions runs two workflows: [`checks.yml`](../../.github/workflows/checks.yml) on every pull request and every push to `main`, [`privacy.yml`](../../.github/workflows/privacy.yml) on every pull request.

| Job | When | What |
|---|---|---|
| `make-check` | each pull request and each push to `main` | patches a kernel tree (`./build-tdm8-uac2-pb2.sh shim`), clones the flexPTP fork at its pin, then runs `make check`: every [offline test](offline-tests.md), the version gate and the documentation checks |
| `privacy` | each pull request | [the privacy scan](#the-privacy-scan) of every commit of the pull request, and of its title and body |

An edit of a pull request's title or body runs the privacy scan again. It has a workflow of its own, so the edit leaves the `make-check` result in place.

Neither job uses a secret, reaches a board or publishes anything. The workflow's token can only read the repository; the checkout does not keep it.

No image is built: a release build takes Buildroot an hour, and [the container](../build/container.md) and its receipt cover it.

## Replaying `make-check` with act

A hosted runner is a whole VM. Under [act](https://github.com/nektos/act), `make check` needs three container options to see the same machine:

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

## The privacy scan

[`tools/check_privacy.py`](../../tools/check_privacy.py) refuses a pull request that would publish a private identifier.

It reads every added line, message, author and committer of every commit: a public branch shows each commit, not only the sum.

Of a merge, it reads what the merge adds to git's own merge of its parents. Of a pull request, it also reads the title, body and branch name.

It knows two kinds of rule.

Shapes: home and scratch paths, private IPv4 addresses, unicast MAC addresses and the clock identities and IPv6 addresses made from them, e-mail addresses outside the project's domains.

Also USB serial paths, and a serial number after the label lsusb, udev, sysfs or configfs writes, such as `iSerial` or `ID_SERIAL`.

IEEE section numbers can have a `10.x` address's shape. One is excused only after its standard's name, as in `802.1AS-2020 10.3.9.23`: cite a section that way.

A label before a shape hides nothing: `mac:` and `ip:` are read through. Only root's own home folder is excused, not one whose name starts with root.

So a commit's author and committer need an address of those domains or GitHub's noreply one.

The script lists the exceptions, each with its reason.

Upstream's addresses are kept where upstream puts them: a copyright line, and in a patch the mail header, the trailers and the lines the patch keeps or removes.

A link's target is never a patch's text, whatever the link's name.

Product paths: the board's own folders, such as `/data/etc/`, have a scratch path's shape. [`tools/privacy-product-paths`](../../tools/privacy-product-paths) declares them, one per line.

A path under a declared folder is no finding, when it stays there.

A near one still is: a folder whose name only starts like a declared one, or the same folder on another disk.

So is a path with a `.` or `..` part, which can lead out of the folder.

Each declared folder is under `/data/`, the board's data partition, and ends in `/`. It has no `.` or `..` part and no other private shape.

So no line can excuse all of `/data` or another disk. The list sits beside the scanner, which fails without it.

A test holds the BSP's list to its three folders: a new folder takes a reviewed change to the test too.

Words: [`tools/privacy-words.sha256`](../../tools/privacy-words.sha256) holds the sha256 of each word kept out of the tree, such as the names of hosts and labs. It never holds the word.

A token matches when its hash is listed: a word in any case or exactly as written, the start of a word, or two or three words in a row.

So does each run of a token's parts, split at `.`, `-`, `_` or a camelCase join. A listed `lab-box` matches `lab-box.local`.

A finding names the place and the rule, never the text, so the job's public log does not publish what it found.

It names a file by its number, never its path, which can be the private part.

In `path 3:12`, 3 is the file and 12 its line; `path 3` is the file's name. The commit scan puts the commit first.

To see the file on your own machine:

```sh
git log -1 --no-renames --diff-merges=remerge --format= --name-only COMMIT | sed -n 3p  # path 3 of a commit
git ls-tree -r --full-tree --name-only COMMIT | sed -n 3p                              # path 3 of the tree
```

To add a word, run `python3 tools/check_privacy.py --hash WORD`, with `--kind prefix`, `exact` or `phrase` if needed. Add the line it prints to the list, and nothing else. It refuses a word that no line could match.

The workflow runs the scanner and the lists of the pull request's base, so a pull request cannot weaken them.

Nothing comes from the pull request. A base without the scanner or its word list fails the job.

A list the base lacks is left out: that base's scanner predates it. A scanner that reads a list beside itself fails without it.

Run the scan before you push: `python3 tools/check_privacy.py --commits origin/main..HEAD`.

The tracked-text scan, `python3 tools/check_privacy.py --tree HEAD`, reads every path at a commit: files, links and submodules.

It reads every line of every file, each link's target and the readable text of each binary file. It judges a tree as a clone shows it, whatever its history.

A binary file's readable text is its printable runs of six characters or more, in ASCII and UTF-16. A gzip file's are read once it is inflated.

E-mail addresses are not looked for there: compiled upstream code carries its authors'. The commit scan reads the binary files a commit changes the same way.

No rule reads all of a binary file or a submodule, so a person reviews each.

[`tools/privacy-assets`](../../tools/privacy-assets) lists them: a binary file by its sha256, a submodule by its commit, each with its path.

The tree scan finds an unlisted one, or one whose content or commit changed. CI will take the list from the base, so a change cannot approve its own asset.

Another BSP gives its own folders with `--product-paths FILE`, and its own assets with `--assets FILE`.

What it cannot do:

- A hash hides a word from a reader, not from a guess: anyone can hash a candidate and look for it in the list.
- In a binary file it reads text, not values: a MAC address stored as six bytes is the asset review's to find.
- The asset list records a review; it does not prove one.
- The commit scan does not judge what is already on `main`; the tracked-text scan does, when it is run.
- CI does not run the tracked-text scan yet. A follow-up change rewrites the lines it finds today, then turns it on at 0 findings.
- A pull request can change `privacy.yml` itself; review must catch that.
- It knows the words in its list and the shapes above. Reading the change in review stays the real check.
- A serial number without its label is found only as a listed word.
- An address on a copyright line, or in a patch's header or trailers, is taken as upstream's, even a private one.
- A `10.x` address written right after a standard's name, like a section number, is excused.
