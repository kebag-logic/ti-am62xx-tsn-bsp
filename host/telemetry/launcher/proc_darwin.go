// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import "os/exec"

// tieToParent has no kernel help on macOS: the launcher stops its children on
// every way out it can see (a signal, an error, the window closed). One killed
// by kill -9 leaves them running.
func tieToParent(*exec.Cmd) error { return nil }
