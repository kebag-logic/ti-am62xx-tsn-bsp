# Trial sheet: board telemetry on Windows and macOS

**Level: Entry**

Nobody has run this kit on a Windows or macOS computer with a board yet. You can be the first, in about 10 minutes.

You start one program twice, look at three things and send back two files. Nothing is installed: you delete two folders at the end.

## What you need

| Item | Detail |
|---|---|
| Computer | Windows 11, Windows 10, or macOS 13 or newer |
| Disk | free space of 13 % of your profile's disk plus 3 GB |
| Internet | the first start downloads 600 MB, on top of the 10 minutes |
| Board | one that we sent you, or set up with you before: you never log in to it |
| Archive | we send you a link and a sha256, a line of 64 characters |

The free space in whole numbers:

| Disk | Free before the start |
|---|---|
| 256 GB | 37 GB |
| 500 GB | 68 GB |
| 1000 GB | 133 GB |

The program looks at this itself, and does not start with less. You need no administrator rights.

## 1. Download

Our link is for your kind of computer. The archive's name ends with it:

| Computer | Archive ends with |
|---|---|
| Windows PC | `windows-amd64.zip` |
| Windows on ARM | `windows-arm64.zip` |
| Mac with an M chip | `darwin-arm64.zip` |
| Mac with an Intel chip | `darwin-amd64.zip` |

**Windows:** download the archive with your browser. Open its folder, click the address bar, type `cmd` and press Enter.

In the window that opens, type this line with your archive's name in it:

```bat
certutil -hashfile milan-telemetry-4.1.0-windows-amd64.zip SHA256
```

**macOS:** do not use a browser: Safari unpacks an archive at once, and nothing is left to compare.

Open Terminal and type these three lines, with our link in the second one and your archive's name in the third:

```sh
cd ~/Downloads
curl -fLO https://example.com/milan-telemetry-4.1.0-darwin-arm64.zip
shasum -a 256 milan-telemetry-4.1.0-darwin-arm64.zip
```

Compare the 64 characters with ours. If they differ, stop here and tell us. If they are the same, unpack the archive with a double click.

## 2. Start

Plug the board into the computer's USB and wait two minutes.

Open a window in the unpacked folder, the one that holds `versions.txt`:

- **Windows:** open the folder, click its address bar, type `cmd` and press Enter.
- **macOS:** in Terminal, type `cd` and a space, drag the folder onto the window, and press Enter.

**Windows:** type this line.

```bat
milan-telemetry.exe -trial
```

If Windows says it protected your PC, choose **More info**, then **Run anyway**. The program is not signed yet.

**macOS:** type this line.

```sh
./milan-telemetry -trial
```

If macOS refuses to open it, type `xattr -d com.apple.quarantine milan-telemetry`, then the line again. The program is not signed yet.

If macOS asks whether Terminal may find devices on your local network, choose **Allow**: the board is one.

Wait for the line `Grafana: http://127.0.0.1:3000/`. After the download, the first start takes up to 3 minutes.

If the program ends before that line, go on with step 4. That result helps us too.

## 3. Look at three things

Write down yes or no for each.

1. **The board is found.** Within a minute the window says `board ...: found on adapter ...`. Open `http://127.0.0.1:3000/`, then **Dashboards**, **Milan board**, **1. Overview**. The board is listed, and its readings change.
2. **Closing the window stops everything.** Close the program's window. On macOS, choose **Terminate**. A minute later the browser's page no longer loads.

   Task Manager or Activity Monitor shows no `prometheus` and no `grafana`.
3. **It starts again.** Open a window and type the start line again, as in step 2. Within 3 minutes the readings change again.

   Then press Ctrl-C in the window, and leave the window open.

If the board is not found after 3 minutes, press Ctrl-C and go on with step 4.

Do not pull the board's cable while it runs: it also powers some boards.

## 4. Send two files

Each start wrote one report, `trial-report-DATE-TIME.txt`. Send both reports of today and no other file, with your three answers.

The first one holds the download, the first start and the closed window. The second one is named in the program's last line: `The trial's report, the one file to send: ...`.

If you started the program only once, there is one report: send that.

**If the last line says that there is no report,** send us the text in the window too, or a photo of it.

The reports are in this folder:

| System | How to open it |
|---|---|
| Windows | type `%LOCALAPPDATA%\MilanTelemetryTrial` in a folder's address bar |
| macOS | in Finder, **Go**, **Go to Folder**, `~/Library/Application Support/MilanTelemetryTrial` |

They are plain text: read them first. They hold these things and nothing else:

- the date, the program's version, the system and its version, the kind of processor and how many;
- the USB vendor and product number of each USB network adapter, as adapter 1, 2, 3;
- each board, as board 1, 2, 3, when it came and went, and how many readings worked;
- how each step ended, in a word from our own list, with the system's error number.

Everything else in that folder stays on your computer: the logs do hold addresses and folder names. If a step failed, keep the folder until we have answered.

## 5. Clean up

Delete the archive, the unpacked folder and the `MilanTelemetryTrial` folder. Nothing else was changed.

If the program said that it had not made the `MilanTelemetryTrial` folder, leave that folder as it is: it is not ours.

## For the developer

**Level: Developer**

```text
 -trial --> own folder? --> setup --> programs --> boards --> end
                 |            |          |           |         |
                 no           +----------+-----+-----+---------+
                 |                             |
              refused          numbers and outcomes only --> trial-report-DATE-TIME.txt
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
