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
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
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

// setup installs every pin this computer needs that is not installed yet.
func setup(ctx context.Context, kit, data string) error {
	all, err := readPins(filepath.Join(kit, "versions.txt"))
	if err != nil {
		return err
	}
	pins, err := pinsFor(all, runtime.GOOS, runtime.GOARCH, "prometheus", "grafana")
	if err != nil {
		return err
	}
	for _, p := range pins {
		dir := installDir(data, p)
		if _, err := os.Stat(filepath.Join(dir, ".installed")); err == nil {
			fmt.Printf("%s %s: installed already\n", p.Name, p.Version)
			continue
		}
		if err := install(ctx, p, data); err != nil {
			return fmt.Errorf("%s %s: %w", p.Name, p.Version, err)
		}
		fmt.Printf("%s %s: installed in %s\n", p.Name, p.Version, dir)
	}
	return nil
}

// install downloads one pin, checks its hash, then unpacks it. A failed
// step leaves no folder behind that could pass for an installed one.
func install(ctx context.Context, p pin, data string) error {
	archive := filepath.Join(data, "downloads", filepath.Base(p.URL))
	if err := download(ctx, p.URL, archive); err != nil {
		return err
	}
	defer os.Remove(archive)
	if err := checkHash(archive, p.SHA256); err != nil {
		return err
	}
	dir := installDir(data, p)
	if err := os.RemoveAll(dir); err != nil {
		return err
	}
	if err := unpack(archive, dir); err != nil {
		os.RemoveAll(dir)
		return err
	}
	return os.WriteFile(filepath.Join(dir, ".installed"), []byte(p.SHA256+"\n"), 0o644)
}

func download(ctx context.Context, url, path string) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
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
	if _, err := io.Copy(out, resp.Body); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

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
// folder. It refuses an entry that would land outside dir, and links.
func unpack(archive, dir string) error {
	if strings.HasSuffix(archive, ".zip") {
		return unzip(archive, dir)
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

func unzip(archive, dir string) error {
	z, err := zip.OpenReader(archive)
	if err != nil {
		return err
	}
	defer z.Close()
	for _, e := range z.File {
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
