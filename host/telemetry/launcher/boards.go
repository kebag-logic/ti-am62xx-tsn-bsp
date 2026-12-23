// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The boards the launcher serves to Prometheus. Every 5 s it lists the
// adapters with the board's USB IDs, probes each new one, gives a board an
// alias and a relay, and drops the boards whose adapter has gone.

import (
	"context"
	"log"
	"net/netip"
)

// firstRelayPort is the first loopback port a board's relay takes.
const firstRelayPort = 19101

// candidate is a place a board may answer: an adapter's computed address,
// or an address from settings.json. key names it in the alias table.
type candidate struct {
	key, where string
	addr       netip.AddrPort
}

// tracked is a board that answered, with its relay.
type tracked struct {
	alias string
	relay *relay
}

// tracker holds the boards and the files that describe them.
type tracker struct {
	settings    settings
	aliases     aliases
	aliasPath   string
	targetsPath string
	boards      map[string]*tracked
	// listAdapters, probe and startRelay; tests replace them
	list  func() ([]adapter, error)
	probe func(context.Context, netip.AddrPort, string) (probeResult, error)
	relay func(int, netip.AddrPort) (*relay, error)
}

func newTracker(s settings, a aliases, aliasPath, targetsPath string) *tracker {
	return &tracker{settings: s, aliases: a, aliasPath: aliasPath, targetsPath: targetsPath,
		boards: map[string]*tracked{}, list: listAdapters, probe: probe, relay: startRelay}
}

// candidates lists every adapter's board address and the settings' boards.
func (t *tracker) candidates() []candidate {
	var found []candidate
	adapters, err := t.list()
	if err != nil && len(t.settings.Boards) == 0 {
		log.Printf("adapter search: %v", err)
	}
	for _, a := range adapters {
		mac, err := boardMAC(a.MAC)
		if err != nil {
			continue
		}
		addr := netip.AddrPortFrom(linkLocal(mac, a.Zone), exporterPort)
		found = append(found, candidate{key: a.MAC.String(), where: "adapter " + a.Name, addr: addr})
	}
	for _, b := range t.settings.Boards {
		addr := netip.AddrPortFrom(netip.MustParseAddr(b), exporterPort)
		found = append(found, candidate{key: "settings " + b, where: "settings.json", addr: addr})
	}
	return found
}

// scan brings the boards up to date; it reports whether the set changed.
func (t *tracker) scan(ctx context.Context) bool {
	changed := false
	seen := map[string]bool{}
	for _, c := range t.candidates() {
		seen[c.key] = true
		if _, ok := t.boards[c.key]; ok {
			continue
		}
		if t.add(ctx, c) {
			changed = true
		}
	}
	for key, b := range t.boards {
		if !seen[key] {
			b.relay.Close()
			delete(t.boards, key)
			log.Printf("board %s: gone", b.alias)
			changed = true
		}
	}
	if changed {
		if err := writeTargets(t.targetsPath, t.ports()); err != nil {
			log.Printf("targets file: %v", err)
		}
	}
	return changed
}

// add probes c; a board there gets its alias and a relay.
func (t *tracker) add(ctx context.Context, c candidate) bool {
	found, err := t.probe(ctx, c.addr, t.settings.Token)
	if err != nil || !found.Exporter {
		// not a board, or one that has not booted: the next scan tries again
		return false
	}
	alias, isNew := t.aliases.aliasFor(c.key, found.Model)
	if isNew {
		if err := t.aliases.save(t.aliasPath); err != nil {
			log.Printf("alias table: %v", err)
		}
	}
	r, err := t.relay(t.freePort(), c.addr)
	if err != nil {
		log.Printf("board %s: no relay: %v", alias, err)
		return false
	}
	t.boards[c.key] = &tracked{alias: alias, relay: r}
	log.Printf("board %s: found on %s, served on 127.0.0.1:%d", alias, c.where, r.Port())
	return true
}

// freePort is the lowest relay port no board holds.
func (t *tracker) freePort() int {
	held := map[int]bool{}
	for _, b := range t.boards {
		held[b.relay.Port()] = true
	}
	port := firstRelayPort
	for held[port] {
		port++
	}
	return port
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
	for _, b := range t.boards {
		b.relay.Close()
	}
}
