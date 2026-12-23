// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Two files in the user's data folder, never in the repository, since they
// hold MACs: the alias table, and the targets file Prometheus reads.

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
)

// aliases maps an adapter's MAC to the board's generic alias, its model and
// a number: "pocketbeagle2-1". The board never names itself, and the user
// may edit the file to rename one.
type aliases map[string]string

func loadAliases(path string) (aliases, error) {
	a := aliases{}
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return a, nil
	}
	if err != nil {
		return nil, err
	}
	if err := json.Unmarshal(data, &a); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return a, nil
}

// aliasFor returns the alias of mac, giving it the next free number of its
// model when it has none yet. It reports whether the table changed.
func (a aliases) aliasFor(mac, model string) (string, bool) {
	if alias, ok := a[mac]; ok {
		return alias, false
	}
	if model == "" {
		model = "board"
	}
	taken := map[string]bool{}
	for _, alias := range a {
		taken[alias] = true
	}
	for n := 1; ; n++ {
		alias := fmt.Sprintf("%s-%d", model, n)
		if !taken[alias] {
			a[mac] = alias
			return alias, true
		}
	}
}

func (a aliases) save(path string) error {
	data, err := json.MarshalIndent(a, "", "  ")
	if err != nil {
		return err
	}
	return writeAtomic(path, append(data, '\n'))
}

// target is one entry of Prometheus's file_sd format. The instance label is
// the alias too, so a board keeps its series when its relay port changes.
type target struct {
	Targets []string          `json:"targets"`
	Labels  map[string]string `json:"labels"`
}

// writeTargets writes the targets file: one loopback port per board alias.
func writeTargets(path string, ports map[string]int) error {
	names := make([]string, 0, len(ports))
	for alias := range ports {
		names = append(names, alias)
	}
	sort.Strings(names)
	list := []target{}
	for _, alias := range names {
		list = append(list, target{
			Targets: []string{fmt.Sprintf("127.0.0.1:%d", ports[alias])},
			Labels:  map[string]string{"board": alias, "instance": alias},
		})
	}
	data, err := json.MarshalIndent(list, "", "  ")
	if err != nil {
		return err
	}
	return writeAtomic(path, append(data, '\n'))
}

// writeAtomic replaces path by data at once: Prometheus never reads half a file.
func writeAtomic(path string, data []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-"+filepath.Base(path))
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}
