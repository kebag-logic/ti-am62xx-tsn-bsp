# Trial sheet: board telemetry on Windows and macOS

**Level: Entry**

Nobody has run this kit on a Windows or macOS computer with a board yet. You can be the first, in about 10 minutes.

You start one program, look at three things and send back one file. Nothing is installed: you delete two folders at the end.

## What you need

| Item | Detail |
|---|---|
| Computer | Windows 11, Windows 10 or macOS |
| Disk | 2 GB free |
| Internet | the first start downloads 600 MB, on top of the 10 minutes |
| Board | release 4.1.0 or later, on the computer's USB, booted |
| Board's diagnostics | on: `avb-diag on && reboot`, [on the board](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/main/docs/runtime-diagnostics.md#commands) |
| Windows 10 only | the board switched to [RNDIS](https://github.com/kebag-logic/ti-am62xx-tsn-bsp/blob/main/docs/integrator/usb-rndis.md#select-rndis) |

You need no administrator rights.

## 1. Download

Take the archive for your computer, and unpack it.

| Computer | Archive ends with |
|---|---|
| Windows PC | `windows-amd64.zip` |
| Windows on ARM | `windows-arm64.zip` |
| Mac with an M chip | `darwin-arm64.zip` |
| Mac with an Intel chip | `darwin-amd64.zip` |

## 2. Start

**Windows:** open the unpacked folder until you see `milan-telemetry.exe`. Click the address bar, type `cmd` and press Enter. In the window that opens, type:

```bat
milan-telemetry.exe -trial
```

If Windows says it protected your PC, choose **More info**, then **Run anyway**. The program is not signed yet.

**macOS:** open Terminal. Type `cd` and a space, drag the unpacked folder onto the window, and press Enter. Then type:

```sh
xattr -dr com.apple.quarantine .
./milan-telemetry -trial
```

The first of the two lines is needed because the program is not signed yet.

Wait for the line `Grafana: http://127.0.0.1:3000/`. After the download, the first start takes up to 3 minutes.

## 3. Look at three things

Write down yes or no for each.

1. **The board is found.** Within a minute the window says `board ...: found on adapter ...`. Open `http://127.0.0.1:3000/`, then **Dashboards**, **Milan board**, **1. Overview**. The board is listed, and its readings change.
2. **The board comes back.** Restart the board with `reboot`. Within 3 minutes the readings change again, without your help.
3. **Everything stops.** Press Ctrl-C in the window. The page in the browser no longer loads. Task Manager or Activity Monitor shows no `prometheus` and no `grafana`.

Do not pull the board's cable for the second one: it also powers a PocketBeagle 2.

If the board is not found after 3 minutes, press Ctrl-C and go on with step 4. That result helps us too.

## 4. Send one file

The program's last line names the file: `trial-report.txt`. Send it with your three answers.

| System | Where it is |
|---|---|
| Windows | `%LOCALAPPDATA%\MilanTelemetry\trial-report.txt` |
| macOS | `~/Library/Application Support/MilanTelemetry/trial-report.txt` |

It is plain text: read it first. It holds the system's version, the USB IDs of the network adapters, what the program said and how many readings worked.

The program leaves out MAC and network addresses, your name, the computer's name and your folders. Send no other file from there: the others do hold them.

## 5. Clean up

Delete the unpacked folder and the `MilanTelemetry` folder named above. Nothing else was changed.

On the board, `avb-diag off && reboot` turns the diagnostics off again.

## For the developer

**Level: Developer**

```text
 -trial --> allowed? --> setup --> run --> log --+--> window
                                                 +--> redactor --> trial-report.txt
```

`launcher/trial.go` holds the list of supported systems and the report. `launcher/redact.go` holds what the report leaves out.

To make the archives, run `host/telemetry/pack.sh VERSION OUTDIR windows/amd64 darwin/arm64`. They hold neither Prometheus nor Grafana.

After a good run on a real computer, add the system to `supported` in `trial.go`, and to the README's table of systems. Impact: it then starts there without `-trial`.

A new line in the log reaches the report. If it holds a new kind of private text, add that to `redact.go` and its test first.
