# Trial sheet: board telemetry on Windows and macOS

**Level: Entry**

Nobody has run this kit on a Windows or macOS computer with a board yet. You can be the first, in about 10 minutes.

You start one program, look at three things and send back one file. Nothing is installed: you delete two folders at the end.

## What you need

| Item | Detail |
|---|---|
| Computer | Windows 11, Windows 10, or macOS 13 or newer |
| Disk | at least 3 GB free, and at least 13 % of the whole disk: 33 GB of 256 GB, 65 GB of 500 GB |
| Internet | the first start downloads 600 MB, on top of the 10 minutes |
| Board | one that we sent you, or set up with you before: you never log in to it |
| Archive | one `.zip` file: we send you its link and its sha256, a line of 64 characters |

The program refuses to start on a fuller disk. You need no administrator rights.

## 1. Download

Get the archive from our link. Its name ends with your kind of computer:

| Computer | Archive ends with |
|---|---|
| Windows PC | `windows-amd64.zip` |
| Windows on ARM | `windows-arm64.zip` |
| Mac with an M chip | `darwin-arm64.zip` |
| Mac with an Intel chip | `darwin-amd64.zip` |

Open a window to type in, in the folder that holds the archive:

- **Windows:** open the folder, click its address bar, type `cmd` and press Enter.
- **macOS:** open Terminal. Type `cd` and a space, drag the folder onto the window, and press Enter.

Type one line, with your archive's name in it:

| System | Line |
|---|---|
| Windows | `certutil -hashfile NAME.zip SHA256` |
| macOS | `shasum -a 256 NAME.zip` |

Compare the 64 characters with ours. If they differ, stop here and tell us. If they are the same, unpack the archive.

## 2. Start

Plug the board into the computer's USB and wait two minutes.

Open a window as before, now in the unpacked folder: the one that holds `versions.txt`.

**Windows:** type this line.

```bat
milan-telemetry.exe -trial
```

If Windows says it protected your PC, choose **More info**, then **Run anyway**. The program is not signed yet.

**macOS:** type these two lines. The first one is needed because the program is not signed yet.

```sh
xattr -d com.apple.quarantine milan-telemetry
./milan-telemetry -trial
```

If macOS asks whether Terminal may find devices on your local network, choose **Allow**: the board is one.

Wait for the line `Grafana: http://127.0.0.1:3000/`. After the download, the first start takes up to 3 minutes.

If the program ends before that line, go on with step 4. That result helps us too.

## 3. Look at three things

Write down yes or no for each.

1. **The board is found.** Within a minute the window says `board ...: found on adapter ...`. Open `http://127.0.0.1:3000/`, then **Dashboards**, **Milan board**, **1. Overview**. The board is listed, and its readings change.
2. **It starts again.** Press Ctrl-C in the window. The browser's page no longer loads. Start the program again with the same line: within 3 minutes the readings change again.
3. **Closing the window stops everything.** Close the window the program runs in. On macOS, choose **Terminate**. A minute later Task Manager or Activity Monitor shows no `prometheus` and no `grafana`.

If the board is not found after 3 minutes, go on with the third one. Do not pull the board's cable while it runs: it also powers some boards.

## 4. Send one file

Send `trial-report.txt` with your three answers.

| System | How to open its folder |
|---|---|
| Windows | type `%LOCALAPPDATA%\MilanTelemetryTrial` in a folder's address bar |
| macOS | in Finder, **Go**, **Go to Folder**, `~/Library/Application Support/MilanTelemetryTrial` |

It is plain text: read it first. It holds these things and nothing else:

- the system and its version, the kind of processor and how many;
- the USB vendor and product number of each USB network adapter, as adapter 1, 2, 3;
- each board, as board 1, 2, 3, when it came and went, and how many readings worked;
- how each step ended, in a word from our own list, with the system's error number.

Everything else in that folder stays on your computer: the logs do hold addresses and folder names. If a step failed, keep the folder until we have answered.

## 5. Clean up

Delete the archive, the unpacked folder and the `MilanTelemetryTrial` folder. The program made that last one itself. Nothing else was changed.

## For the developer

**Level: Developer**

```text
 -trial --> own folder? --> setup --> programs --> boards --> end
                 |            |          |           |         |
                 no           +----------+-----+-----+---------+
                 |                             |
              refused          numbers and outcomes only --> trial-report.txt
 log lines, names, error texts --> the window and logs/, on that computer only
```

`launcher/trial.go` holds the list of supported systems, the trial's folder and the report.

**Prepare the board first**, so that its user needs no login:

| Step | Where |
|---|---|
| release 4.1.0 or later | [install](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/main/docs/entry/first-boot.md) |
| diagnostics on: `avb-diag on && reboot` | [commands](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/main/docs/runtime-diagnostics.md#commands) |
| USB network left at NCM, the default, on every system | [USB network](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/main/docs/integrator/usb-rndis.md) |

RNDIS is our step too, and a second one: only after a Windows trial whose report shows no adapter `1d6b:0104`.

Make the archives, and send each link with the sha256 that `pack.sh` prints:

```sh
host/telemetry/pack.sh 4.1.0 /tmp/kits windows/amd64 windows/arm64 darwin/amd64 darwin/arm64
```

They hold neither Prometheus nor Grafana.

After a good run on a real computer, add the system to `supported` in `trial.go`, and to the README's table of systems.

Impact: it then starts there without `-trial`. A run counts for its own version and processor only: Windows 11 says nothing about Windows 10.

To report something new, add a method to `trialReport` that takes numbers or an `outcome`, and its form to `reportLine` in `trial_test.go`. Never pass it a text from outside.
