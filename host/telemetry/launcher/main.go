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
	"syscall"
)

// version is set at build time: -ldflags "-X main.version=..."
var version = "dev"

const usage = `usage: milan-telemetry [-kit DIR] [-data DIR] [setup | run | version]
  setup    download Prometheus and Grafana, check them against versions.txt
  run      find the boards and start the dashboards (the default)
  version  print the launcher's version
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
	if err := flags.Parse(args); err != nil {
		return err
	}
	dirs, err := folders(*kit, *data)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	switch cmd := flags.Arg(0); cmd {
	case "setup":
		return setup(ctx, dirs.kit, dirs.data)
	case "", "run":
		return run(ctx, dirs.kit, dirs.data)
	case "version":
		fmt.Println("milan-telemetry", version)
		return nil
	default:
		flags.Usage()
		return fmt.Errorf("unknown command %q", cmd)
	}
}

// folders resolves the kit and data folders. The kit is where versions.txt,
// the configurations and the dashboards are: by default, beside the
// launcher's program file.
func folders(kit, data string) (paths, error) {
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
		if data, err = dataFolder(); err != nil {
			return paths{}, err
		}
	}
	return paths{kit: kit, data: data}, nil
}
