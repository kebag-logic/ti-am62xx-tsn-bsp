// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"fmt"
	"os"
	"os/exec"
	"sync"
	"syscall"
	"unsafe"
)

const (
	jobExtendedLimits     = 9      // JobObjectExtendedLimitInformation
	jobKillWhenItIsClosed = 0x2000 // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
)

// jobLimits is JOBOBJECT_EXTENDED_LIMIT_INFORMATION.
type jobLimits struct {
	perProcessTime, perJobTime    int64
	flags                         uint32
	minWorkingSet, maxWorkingSet  uintptr
	activeProcesses               uint32
	affinity                      uintptr
	priorityClass, schedulingRate uint32
	io                            [6]uint64
	processMemory, jobMemory      uintptr
	peakProcess, peakJob          uintptr
}

var (
	kernel32     = syscall.NewLazyDLL("kernel32.dll")
	createJob    = kernel32.NewProc("CreateJobObjectW")
	setJob       = kernel32.NewProc("SetInformationJobObject")
	assignJob    = kernel32.NewProc("AssignProcessToJobObject")
	enterJobOnce = sync.OnceValue(enterJob)
)

// tieToParent makes Windows end the child when the launcher ends, however it
// ends: nothing stays running after the launcher is gone. A child is born in
// its parent's job, so the launcher enters one before it starts the first.
func tieToParent(*exec.Cmd) error { return enterJobOnce() }

// enterJob puts this process in a job that ends with its last handle. The
// handle stays open on purpose: Windows closes it with the process.
func enterJob() (err error) {
	job, _, err := createJob.Call(0, 0)
	if job == 0 {
		return fmt.Errorf("CreateJobObject: %w", err)
	}
	defer func() {
		if err != nil {
			syscall.CloseHandle(syscall.Handle(job))
		}
	}()
	limits := jobLimits{flags: jobKillWhenItIsClosed}
	if ok, _, err := setJob.Call(job, jobExtendedLimits, uintptr(unsafe.Pointer(&limits)), unsafe.Sizeof(limits)); ok == 0 {
		return fmt.Errorf("SetInformationJobObject: %w", err)
	}
	self, err := syscall.GetCurrentProcess()
	if err != nil {
		return err
	}
	if ok, _, err := assignJob.Call(job, uintptr(self)); ok == 0 {
		return fmt.Errorf("AssignProcessToJobObject: %w", err)
	}
	return nil
}

// stopSignals end the launcher cleanly. Go brings the console's window closed
// as SIGTERM.
func stopSignals() []os.Signal { return []os.Signal{os.Interrupt, syscall.SIGTERM} }

// askToStop kills the process: Windows has no SIGTERM to send to another
// console program.
func askToStop(p *os.Process) {
	p.Kill()
}
