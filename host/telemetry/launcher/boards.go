// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The boards the launcher serves to Prometheus. Every 5 s it lists the
// adapters with the board's USB IDs, probes each new one, gives a board an
// alias and a relay, replaces the relay of an adapter that came back under
// another name, and drops the boards whose adapter has gone. Why a place
// holds no board is told once, and again only when the reason changes. A
// board back after a replug gets one scan before the diagnostics hint, each
// time its adapter appears.

import (
	"context"
	"errors"
	"fmt"
	"log"
	"net/netip"
)

// The loopback ports the boards' relays take, the first one free.
const (
	firstRelayPort = 19101
	lastRelayPort  = 19164
)

// candidate is the one place a board may answer behind an adapter: the
// address computed from its MAC, or the address settings.json gives it.
type candidate struct {
	key   string // the adapter's MAC: the alias table's key, and the tokens'
	where string // for the log
	ident string // the adapter's name and index, and the address: a change is a replug
	board boardAt
}

// tracked is a board that answered, with its relay.
type tracked struct {
	alias string
	ident string
	relay *relay
}

// tracker holds the boards and the files that describe them.
type tracker struct {
	settings    settings
	aliases     aliases
	aliasPath   string
	targetsPath string
	boards      map[string]*tracked
	told        map[string]failure // the last reason told for each candidate
	toldNone    bool               // "no adapter" was told, and none came since
	// boards dropped, their adapter gone or renamed, until found again or
	// told the diagnostics hint: on its return, the exporter binds to the new
	// adapter a few seconds after the host sees it
	returning map[string]bool
	// the returning boards probed since their adapter appeared, and on which
	// adapter (its ident): the first probe on each adapter spends its grace,
	// whatever it gets. An adapter remade by the next scan is another one.
	probedBack map[string]string
	// the targets file failed to be written: the next scan tries again
	targetsStale bool
	searchError  string       // the last search's error: told once, not at every scan
	report       *trialReport // a trial's; else nil
	dates        *dates       // this computer's date for each board (clock.go)
	// usbAdapters, probe, startRelay and log.Printf; tests replace them
	list  func(context.Context) ([]adapter, error)
	probe func(context.Context, boardAt) (probeResult, error)
	relay func(int, boardAt) (*relay, error)
	logf  func(string, ...any)
}

func newTracker(s settings, a aliases, aliasPath, targetsPath string) *tracker {
	return &tracker{settings: s, aliases: a, aliasPath: aliasPath, targetsPath: targetsPath,
		boards: map[string]*tracked{}, told: map[string]failure{}, returning: map[string]bool{}, probedBack: map[string]string{},
		dates: newDates(), list: usbAdapters, probe: probe, relay: startRelay, logf: log.Printf}
}

// boardAdapters returns every network adapter whose USB device has the
// board's IDs. The IDs are a generic gadget's: the probe of /metrics, not
// this list, says whether a board answers there. ok is false for a search that
// failed with nothing to show, or that a stop cut short: it says nothing about
// the adapters, so no board is dropped for it.
func (t *tracker) boardAdapters(ctx context.Context) (found []adapter, ok bool) {
	all, err := t.list(ctx)
	if ctx.Err() != nil {
		return nil, false
	}
	t.report.searched(all, err)
	text := ""
	if err != nil {
		text = err.Error()
	}
	if text != "" && text != t.searchError {
		t.logf("adapter search: %v", err)
	}
	t.searchError = text
	return boardsOf(all), err == nil || len(all) > 0
}

// candidates gives each adapter its one candidate. A settings.json address
// replaces the computed one: a board answering at both is still one board,
// with one alias and one target.
func (t *tracker) candidates(ctx context.Context) (found []candidate, ok bool) {
	adapters, ok := t.boardAdapters(ctx)
	given := map[string]netip.Addr{}
	for _, b := range t.settings.Boards {
		given[b.Adapter] = netip.MustParseAddr(b.Address)
	}
	for _, a := range adapters {
		addr, ok := given[a.MAC.String()]
		switch {
		case ok && addr.Is6():
			addr = addr.WithZone(a.Zone)
		case !ok:
			mac, err := boardMAC(a.MAC)
			if err != nil {
				continue // an owner's own pair: only settings.json can name its address
			}
			addr = linkLocal(mac, a.Zone)
		}
		found = append(found, t.candidate(a, netip.AddrPortFrom(addr, exporterPort)))
	}
	return found, ok
}

func (t *tracker) candidate(a adapter, addr netip.AddrPort) candidate {
	mac := a.MAC.String()
	return candidate{key: mac, where: "adapter " + a.Name,
		ident: fmt.Sprintf("%s#%d %s", a.Name, a.Index, addr),
		board: boardAt{Adapter: a.Name, Addr: addr, Token: t.settings.Tokens[mac]}}
}

// scan brings the boards up to date; it reports whether the set changed.
func (t *tracker) scan(ctx context.Context) bool {
	found, ok := t.candidates(ctx)
	if !ok {
		return false
	}
	changed := false
	seen := map[string]bool{}
	t.tellNone(len(found) == 0)
	for _, c := range found {
		seen[c.key] = true
		t.dates.give(ctx, c, t.logf)
		if b, ok := t.boards[c.key]; ok {
			if b.ident == c.ident {
				continue
			}
			// the same adapter back under another name or index: its relay leads nowhere
			t.drop(c.key, "its adapter came back as "+c.where)
			changed = true
		}
		if t.add(ctx, c) {
			changed = true
		}
	}
	for key := range t.boards {
		if !seen[key] {
			t.drop(key, "gone")
			changed = true
		}
	}
	// an adapter gone: its date, what was told of it, and its grace, start again
	t.dates.forget(seen)
	for key := range t.told {
		if !seen[key] {
			delete(t.told, key)
		}
	}
	for key := range t.probedBack {
		if !seen[key] {
			delete(t.probedBack, key)
		}
	}
	if changed || t.targetsStale {
		t.targetsStale = false
		if err := writeTargets(t.targetsPath, t.ports()); err != nil {
			t.logf("targets file: %v", err)
			t.targetsStale = true
		}
	}
	return changed
}

// add probes c; a board there gets its alias and a relay.
func (t *tracker) add(ctx context.Context, c candidate) bool {
	found, err := t.probe(ctx, c.board)
	if ctx.Err() != nil {
		return false // a probe that a stop cut short says nothing about the board
	}
	if err != nil {
		t.tell(c, err)
		return false
	}
	delete(t.told, c.key)
	delete(t.returning, c.key)
	delete(t.probedBack, c.key)
	alias, isNew := t.aliases.aliasFor(c.key, found.Model)
	if isNew {
		if err := t.aliases.save(t.aliasPath); err != nil {
			t.logf("alias table: %v", err)
		}
	}
	r, err := t.startRelay(c.board)
	if err != nil {
		t.logf("board %s: no relay: %v", alias, err)
		t.report.refused(c.key, noRelayPort)
		return false
	}
	t.boards[c.key] = &tracked{alias: alias, ident: c.ident, relay: r}
	t.report.found(c.key)
	t.logf("board %s: found on %s, served on 127.0.0.1:%d", alias, c.where, r.Port())
	return true
}

// tell says why c holds no board, unless that was the last thing said of it.
func (t *tracker) tell(c candidate, err error) {
	var p *probeError
	kind := failure(0)
	if errors.As(err, &p) {
		kind = p.kind
	}
	if t.graced(c, kind) {
		t.logf("%s: the board is back, its exporter not listening yet; trying again at the next scan", c.where)
		return
	}
	if last, ok := t.told[c.key]; ok && last == kind {
		return
	}
	t.told[c.key] = kind
	code, ok := probeOutcome[kind]
	if !ok {
		code = otherOutcome
	}
	t.report.refused(c.key, code)
	switch kind {
	case noAnswer:
		delete(t.returning, c.key) // the hint is given: no more grace
		t.logf("%s: nothing answers on port %d; is the board's diagnostics switch on? (%v)", c.where, exporterPort, err)
	case tokenRefused:
		t.logf("%s: the board wants a token, or another one: in settings.json, \"tokens\": {%q: \"...\"}",
			c.where, c.key)
	case adapterChanged:
		t.logf("%s: the adapter changed during the probe; trying again at the next scan (%v)", c.where, err)
	case notABoard:
		t.logf("%s: something answers on port %d, but not a board's exporter", c.where, exporterPort)
	default:
		t.logf("%s: %v", c.where, err)
	}
}

// graced reports whether a refusal at c is its grace: the first probe of a
// returning board on this adapter, refused. The grace is not told, so a
// refusal at the next scan on the same adapter names the diagnostics switch.
// An answer of any kind spends it too: the exporter was listening.
func (t *tracker) graced(c candidate, kind failure) bool {
	if !t.returning[c.key] || t.probedBack[c.key] == c.ident {
		return false
	}
	t.probedBack[c.key] = c.ident
	return kind == noAnswer
}

// tellNone says once that no adapter has the board's USB IDs: a board
// unplugged, still booting, or with its USB gadget off.
func (t *tracker) tellNone(none bool) {
	if none && !t.toldNone {
		t.logf("no adapter with the board's USB IDs %s yet: is the board plugged in and booted?", boardUSB)
	}
	t.toldNone = none
}

func (t *tracker) drop(key, why string) {
	b := t.boards[key]
	t.closeRelay(key, b)
	delete(t.boards, key)
	t.returning[key] = true
	t.logf("board %s: %s", b.alias, why)
}

// startRelay starts b's relay on the first relay port that is free: one of
// ours, or another program's.
func (t *tracker) startRelay(b boardAt) (*relay, error) {
	held := map[int]bool{}
	for _, tb := range t.boards {
		held[tb.relay.Port()] = true
	}
	var last error
	for port := firstRelayPort; port <= lastRelayPort; port++ {
		if held[port] {
			continue
		}
		r, err := t.relay(port, b)
		if err == nil {
			return r, nil
		}
		last = err
	}
	return nil, fmt.Errorf("no free port from %d to %d: %w", firstRelayPort, lastRelayPort, last)
}

// ports maps each board's alias to its relay port.
func (t *tracker) ports() map[string]int {
	m := map[string]int{}
	for _, b := range t.boards {
		m[b.alias] = b.relay.Port()
	}
	return m
}

// closeAll stops every relay.
func (t *tracker) closeAll() {
	for key, b := range t.boards {
		t.closeRelay(key, b)
	}
}

// closeRelay stops b's relay and tells how its scrapes went.
func (t *tracker) closeRelay(key string, b *tracked) {
	b.relay.Close()
	pages, failures := b.relay.pages.Load(), b.relay.failures.Load()
	t.logf("board %s: %d pages served, %d scrapes failed", b.alias, pages, failures)
	t.report.left(key, pages, failures)
}
