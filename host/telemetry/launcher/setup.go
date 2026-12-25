// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// setup downloads Prometheus and Grafana from their projects, checks each
// archive against versions.txt's hash and unpacks it into the data folder.
// We never redistribute either: Grafana is AGPL-3.0, and the user's own
// download keeps it out of everything we publish.

import (
	"archive/tar"
	"archive/zip"
	"bufio"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"time"
)

// pin is one line of versions.txt: what to download for one OS and CPU.
type pin struct {
	Name, Version, OS, Arch, URL, SHA256 string
}

// readPins parses versions.txt: "name version os arch url sha256" a line,
// "#" comments and blank lines skipped.
func readPins(path string) ([]pin, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var pins []pin
	lines := bufio.NewScanner(f)
	for n := 1; lines.Scan(); n++ {
		line := strings.TrimSpace(lines.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Fields(line)
		if len(f) != 6 || len(f[5]) != 64 || !strings.HasPrefix(f[4], "https://") {
			return nil, fmt.Errorf("%s:%d: want name, version, os, arch, an https URL and a sha256", path, n)
		}
		pins = append(pins, pin{f[0], f[1], f[2], f[3], f[4], f[5]})
	}
	return pins, lines.Err()
}

// pinsFor keeps the pins of this OS and CPU; each name must be there once.
func pinsFor(pins []pin, goos, goarch string, names ...string) ([]pin, error) {
	var mine []pin
	for _, name := range names {
		var found []pin
		for _, p := range pins {
			if p.Name == name && p.OS == goos && p.Arch == goarch {
				found = append(found, p)
			}
		}
		if len(found) != 1 {
			return nil, fmt.Errorf("versions.txt has %d %s pins for %s/%s, want 1", len(found), name, goos, goarch)
		}
		mine = append(mine, found[0])
	}
	return mine, nil
}

// installDir is where a pin is unpacked, under the data folder.
func installDir(data string, p pin) string {
	return filepath.Join(data, "opt", p.Name+"-"+p.Version)
}

// installedIs says whether p is installed as versions.txt pins it: its
// marker holds the pin's sha256, so a pin corrected at the same version
// counts as not installed.
func installedIs(data string, p pin) bool {
	got, err := os.ReadFile(filepath.Join(installDir(data, p), ".installed"))
	return err == nil && strings.TrimSpace(string(got)) == p.SHA256
}

// setup installs every pin this computer needs that is not installed as
// pinned. Each archive comes from from, when given, else from its project.
// Every one is fetched, checked and unpacked before any is put in place, so
// a failure leaves the installation as it was.
func setup(ctx context.Context, kit, data, from string) error {
	all, err := readPins(filepath.Join(kit, "versions.txt"))
	if err != nil {
		return coded(kitBroken, err)
	}
	pins, err := pinsFor(all, runtime.GOOS, runtime.GOARCH, "prometheus", "grafana")
	if err != nil {
		return coded(kitBroken, err)
	}
	var todo []pin
	for _, p := range pins {
		if installedIs(data, p) {
			fmt.Printf("%s %s: installed already\n", p.Name, p.Version)
			continue
		}
		todo = append(todo, p)
	}
	staged := map[string]string{}
	defer func() {
		for _, dir := range staged {
			os.RemoveAll(dir)
		}
	}()
	for _, p := range todo {
		dir, err := stage(ctx, p, data, from)
		if err != nil {
			return fmt.Errorf("%s %s: %w", p.Name, p.Version, err)
		}
		staged[p.Name] = dir
	}
	for _, p := range todo {
		if err := replace(staged[p.Name], installDir(data, p)); err != nil {
			return coded(installFailed, fmt.Errorf("%s %s: %w", p.Name, p.Version, err))
		}
		delete(staged, p.Name)
		fmt.Printf("%s %s: installed in %s\n", p.Name, p.Version, installDir(data, p))
	}
	return nil
}

// stage fetches p's archive, checks its hash and unpacks it into a new
// folder beside its final place, marked with the hash.
func stage(ctx context.Context, p pin, data, from string) (string, error) {
	archive, done, err := obtain(ctx, p, data, from)
	if err != nil {
		return "", coded(downloadFailed, err)
	}
	defer done()
	if err := checkHash(archive, p.SHA256); err != nil {
		return "", coded(archiveWrong, err)
	}
	opt := filepath.Join(data, "opt")
	if err := os.MkdirAll(opt, 0o700); err != nil {
		return "", coded(dataFolderFailed, err)
	}
	dir, err := os.MkdirTemp(opt, ".staging-"+p.Name+"-")
	if err != nil {
		return "", coded(dataFolderFailed, err)
	}
	if err := unpack(ctx, archive, dir); err != nil {
		os.RemoveAll(dir)
		return "", coded(unpackFailed, err)
	}
	if err := os.WriteFile(filepath.Join(dir, ".installed"), []byte(p.SHA256+"\n"), 0o644); err != nil {
		os.RemoveAll(dir)
		return "", coded(dataFolderFailed, err)
	}
	return dir, nil
}

// replace puts the staged folder at dst, the old one moved aside first. It
// removes only folders that setup made, which hold its marker.
func replace(staged, dst string) error {
	old := dst + ".old"
	for _, dir := range []string{dst, old} {
		if _, err := os.Lstat(dir); errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if _, err := os.Stat(filepath.Join(dir, ".installed")); err != nil {
			return fmt.Errorf("%s is there already, and setup did not make it: move it away first", dir)
		}
	}
	if err := os.RemoveAll(old); err != nil {
		return err
	}
	if err := os.Rename(dst, old); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := os.Rename(staged, dst); err != nil {
		os.Rename(old, dst)
		return err
	}
	return os.RemoveAll(old)
}

// obtain gives the path of p's archive: in from, under the name its URL
// ends with, or downloaded into the data folder. done removes a download.
func obtain(ctx context.Context, p pin, data, from string) (path string, done func(), err error) {
	name := filepath.Base(p.URL)
	if from != "" {
		path = filepath.Join(from, name)
		if _, err := os.Stat(path); err != nil {
			return "", nil, fmt.Errorf("no %s in %s: download it from %s", name, from, p.URL)
		}
		return path, func() {}, nil
	}
	path = filepath.Join(data, "downloads", name)
	if err := fetch(ctx, p.URL, path); err != nil {
		return "", nil, err
	}
	return path, func() { os.Remove(path) }, nil
}

// fetch is download; tests replace it.
var fetch = download

// downloadIdle ends a download that receives nothing for this long; tests
// shorten it.
var downloadIdle = 60 * time.Second

// download saves url at path; a failed or stalled one leaves no file.
func download(ctx context.Context, url, path string) (err error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var stalled atomic.Bool
	idle := time.AfterFunc(downloadIdle, func() { stalled.Store(true); cancel() })
	defer idle.Stop()
	defer func() {
		if err != nil && stalled.Load() {
			err = fmt.Errorf("%s: nothing received for %s: %w", url, downloadIdle, err)
		}
	}()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("%s: %s", url, resp.Status)
	}
	out, err := os.Create(path)
	if err != nil {
		return err
	}
	defer func() {
		if err != nil {
			os.Remove(path)
		}
	}()
	_, err = io.Copy(out, readFunc(func(b []byte) (int, error) {
		n, err := resp.Body.Read(b)
		idle.Reset(downloadIdle)
		return n, err
	}))
	if cerr := out.Close(); err == nil {
		err = cerr
	}
	return err
}

// readFunc is an io.Reader made of a function.
type readFunc func([]byte) (int, error)

func (f readFunc) Read(b []byte) (int, error) { return f(b) }

func checkHash(path, want string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return err
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != want {
		return fmt.Errorf("%s: sha256 %s, versions.txt says %s", filepath.Base(path), got, want)
	}
	return nil
}

// unpack extracts a .tar.gz or .zip into dir, without the archive's top
// folder, until ctx ends. It refuses an entry that would land outside dir, and
// links.
func unpack(ctx context.Context, archive, dir string) error {
	if strings.HasSuffix(archive, ".zip") {
		return unzip(ctx, archive, dir)
	}
	f, err := os.Open(archive)
	if err != nil {
		return err
	}
	defer f.Close()
	gz, err := gzip.NewReader(f)
	if err != nil {
		return err
	}
	entries := tar.NewReader(gz)
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		h, err := entries.Next()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		path, skip, err := entryPath(dir, h.Name)
		if err != nil {
			return err
		}
		if skip {
			continue
		}
		switch h.Typeflag {
		case tar.TypeDir:
			err = os.MkdirAll(path, 0o755)
		case tar.TypeReg:
			err = writeFile(path, entries, h.FileInfo().Mode().Perm())
		default:
			err = fmt.Errorf("%s: %s is not a file or a folder", filepath.Base(archive), h.Name)
		}
		if err != nil {
			return err
		}
	}
}

func unzip(ctx context.Context, archive, dir string) error {
	z, err := zip.OpenReader(archive)
	if err != nil {
		return err
	}
	defer z.Close()
	for _, e := range z.File {
		if err := ctx.Err(); err != nil {
			return err
		}
		path, skip, err := entryPath(dir, e.Name)
		if err != nil {
			return err
		}
		if skip {
			continue
		}
		if e.FileInfo().IsDir() {
			if err := os.MkdirAll(path, 0o755); err != nil {
				return err
			}
			continue
		}
		if !e.Mode().IsRegular() {
			return fmt.Errorf("%s: %s is not a file or a folder", filepath.Base(archive), e.Name)
		}
		r, err := e.Open()
		if err != nil {
			return err
		}
		err = writeFile(path, r, e.Mode().Perm())
		r.Close()
		if err != nil {
			return err
		}
	}
	return nil
}

// entryPath maps an archive entry to its place under dir, the archive's top
// folder dropped. skip is true for that top folder itself; an entry that
// would land outside dir is an error.
func entryPath(dir, name string) (path string, skip bool, err error) {
	_, rest, found := strings.Cut(strings.TrimPrefix(filepath.ToSlash(name), "./"), "/")
	if !found || rest == "" {
		return "", true, nil
	}
	clean := filepath.Clean(filepath.FromSlash(rest))
	if filepath.IsAbs(clean) || clean == ".." || strings.HasPrefix(clean, ".."+string(filepath.Separator)) {
		return "", false, fmt.Errorf("archive entry %s leaves its folder", name)
	}
	return filepath.Join(dir, clean), false, nil
}

func writeFile(path string, r io.Reader, mode os.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	out, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, mode|0o200)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, r); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}
