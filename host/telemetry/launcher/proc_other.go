// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !linux

package main

import "os/exec"

// tieToParent has no kernel help outside Linux: the launcher stops its
// children on every way out it can see (a signal, an error, the window
// closed). Windows and macOS get their own with the adapter search.
func tieToParent(cmd *exec.Cmd) {}
