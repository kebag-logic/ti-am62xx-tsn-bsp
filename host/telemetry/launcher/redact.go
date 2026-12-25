// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// redactor takes out of a text what tells one user, computer or board from
// another: MACs, addresses, the user's and the computer's names, and the
// folders, which often hold the user's name.
type redactor struct {
	words []redaction
}

type redaction struct {
	text   *regexp.Regexp
	with   string
	length int
}

var (
	// a MAC with colons, an IPv6 address with its zone, and a time of day
	colonText = regexp.MustCompile(`[0-9A-Fa-f]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*(%[0-9A-Za-z]+)?`)
	// any user's folder, also under Windows's short name for it (ALEXAN~1)
	userFolder = regexp.MustCompile(`(?i)([\\/](users|home)[\\/]+)[^\\/:"\s]+`)
	// a MAC written with dashes, or bare as Linux names an adapter after it
	otherMAC = regexp.MustCompile(`\b(enx)?[0-9A-Fa-f]{2}(-?[0-9A-Fa-f]{2}){5}\b`)
	ipv4Text = regexp.MustCompile(`\b[0-9]{1,3}(\.[0-9]{1,3}){3}\b`)
)

func newRedactor(kit, data string) *redactor {
	r := &redactor{}
	r.add(data, "<data>")
	r.add(kit, "<kit>")
	if home, err := os.UserHomeDir(); err == nil {
		r.add(home, "<home>")
	}
	if host, err := os.Hostname(); err == nil {
		r.add(host, "<computer>")
	}
	for _, name := range []string{"USER", "USERNAME"} {
		r.add(os.Getenv(name), "<user>")
	}
	// a name inside a longer one, taken first, would leave the rest to be read
	sort.SliceStable(r.words, func(i, j int) bool { return r.words[i].length > r.words[j].length })
	return r
}

// add hides one word, whatever its case, also as a quoted string holds it: a
// Windows folder's backslashes are doubled there.
func (r *redactor) add(word, with string) {
	word = strings.TrimRight(word, `/\`)
	if word == "" || word == "." || word == filepath.VolumeName(word) {
		return
	}
	for _, form := range []string{word, strings.ReplaceAll(word, `\`, `\\`), strings.ReplaceAll(word, `\`, "/")} {
		// at a word's edges only: a user named "al" is not in "alias"
		edged := regexp.MustCompile(`(?i)(^|[^0-9A-Za-z])` + regexp.QuoteMeta(form) + `($|[^0-9A-Za-z])`)
		r.words = append(r.words, redaction{edged, "${1}" + with + "${2}", len(form)})
	}
}

func (r *redactor) clean(text string) string {
	for _, w := range r.words {
		// twice: a match takes the character that the next one starts with
		text = w.text.ReplaceAllString(w.text.ReplaceAllString(text, w.with), w.with)
	}
	text = userFolder.ReplaceAllString(text, "${1}<user>")
	text = colonText.ReplaceAllStringFunc(text, hideColonText)
	text = otherMAC.ReplaceAllString(text, "<MAC>")
	return ipv4Text.ReplaceAllStringFunc(text, hideAddress)
}

// hideColonText hides a MAC or an address, and leaves a time of day.
func hideColonText(text string) string {
	if strings.Count(text, ":") < 5 && !strings.Contains(text, "::") {
		return text
	}
	return hideAddress(text)
}

// hideAddress leaves loopback and "every address", which name nobody and tell
// where a program listens. Text that is no address after all is hidden too.
func hideAddress(text string) string {
	addr, err := netip.ParseAddr(text)
	if err == nil && (addr.IsLoopback() || addr.IsUnspecified()) {
		return text
	}
	return "<address>"
}
