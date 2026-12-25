// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

// milan-telemetry starts the board telemetry's dashboards on the USB host:
// it finds each board on its USB adapter, relays its exporter to a loopback
// port, and runs Prometheus and Grafana for it, all on 127.0.0.1 (README.md).
package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
)

// version is set at build time: -ldflags "-X main.version=..."
var version = "dev"

const usage = `usage: milan-telemetry [-kit DIR] [-data DIR] [-trial] [setup [-from DIR] | run | version]
  setup    download Prometheus and Grafana, check them against versions.txt;
           -from DIR takes the archives from DIR instead, with no internet
  run      find the boards and start the dashboards (the default)
  version  print the launcher's version
  -trial   run on a system the kit has not been proven on, and write a report
           to send back (TRIAL.md)
`

func main() {
	// Linux stops a child when the thread that started it ends
	// (Pdeathsig). The main goroutine keeps its thread, which ends with the
	// process, and starts every child.
	runtime.LockOSThread()
	log.SetFlags(log.Ltime)
	if err := launch(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "milan-telemetry:", err)
		os.Exit(1)
	}
}

func launch(args []string) error {
	flags := flag.NewFlagSet("milan-telemetry", flag.ContinueOnError)
	flags.Usage = func() { fmt.Fprint(os.Stderr, usage) }
	kit := flags.String("kit", "", "the kit's folder (default: the launcher's own)")
	data := flags.String("data", "", "the data folder (default: the user's, per OS)")
	trial := flags.Bool("trial", false, "run on a system the kit has not been proven on")
	if err := flags.Parse(args); err != nil {
		return err
	}
	dirs, err := folders(*kit, *data, *trial)
	if err != nil {
		return lastWord(*trial, err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), stopSignals()...)
	defer stop()
	cmd, rest := "run", flags.Args()
	if len(rest) > 0 {
		cmd, rest = rest[0], rest[1:]
	}
	if *trial && cmd != "run" {
		return fmt.Errorf("-trial goes with run, not with %s: a trial installs the programs itself", cmd)
	}
	switch cmd {
	case "setup":
		return setupCommand(ctx, dirs, rest)
	case "run":
		if len(rest) > 0 {
			return fmt.Errorf("run takes no arguments, not %q", rest)
		}
		return lastWord(*trial, run(ctx, dirs.kit, dirs.data, *trial))
	case "version":
		if len(rest) > 0 {
			return fmt.Errorf("version takes no arguments, not %q", rest)
		}
		fmt.Println("milan-telemetry", version)
		return nil
	default:
		flags.Usage()
		return fmt.Errorf("unknown command %q", cmd)
	}
}

// setupCommand parses setup's own option, then installs with the data
// folder locked: never under a running launcher.
func setupCommand(ctx context.Context, dirs paths, args []string) error {
	flags := flag.NewFlagSet("setup", flag.ContinueOnError)
	from := flags.String("from", "", "a folder holding the archives versions.txt names")
	if err := flags.Parse(args); err != nil {
		return err
	}
	if flags.NArg() > 0 {
		return fmt.Errorf("setup takes only -from DIR, not %q", flags.Args())
	}
	if err := makeDataFolder(dirs.data); err != nil {
		return err
	}
	release, err := lockData(dirs.data)
	if err != nil {
		return err
	}
	defer release()
	return setup(ctx, dirs.kit, dirs.data, *from)
}

// folders resolves the kit and data folders. The kit is where versions.txt,
// the configurations and the dashboards are: by default, beside the
// launcher's program file.
func folders(kit, data string, trial bool) (paths, error) {
	var err error
	if kit == "" {
		var self string
		if self, err = os.Executable(); err != nil {
			return paths{}, err
		}
		kit = filepath.Dir(self)
	}
	if _, err := os.Stat(filepath.Join(kit, "versions.txt")); err != nil {
		return paths{}, fmt.Errorf("no versions.txt in %s: give the kit's folder with -kit", kit)
	}
	if data == "" {
		if data, err = dataFolder(trial); err != nil {
			return paths{}, err
		}
	}
	return paths{kit: kit, data: data}, nil
}
