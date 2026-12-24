#!/usr/bin/env python3
"""Every archive the release image downloads is hash-checked (tools/check_package_hashes.py), with this BSP's
release defconfig and its one package outside the release."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'common' / 'tools'))
from check_package_hashes import downloads, findings, hashed  # noqa: E402

PACKAGES = ROOT / 'br2-external/package'
DEFCONFIG = 'br2-external/configs/bb_pocketbeagle2_avb_defconfig'

# selectable instead of pipewire-upstream, not in the release image: no .hash yet (a follow-up)
NOT_IN_RELEASE = {'pipewire-milan'}


class PackageHashTests(unittest.TestCase):

    def test_the_release_is_hash_checked(self):
        self.assertEqual(findings(ROOT, DEFCONFIG, NOT_IN_RELEASE), [])

    def test_the_downloading_packages_include_the_two_forks(self):
        checked = [mk.parent.name for mk in sorted(PACKAGES.glob('*/*.mk')) if downloads(mk)]
        self.assertIn('pipewire-upstream', checked)
        self.assertIn('flexptp-gptp', checked)

    def test_local_packages_do_not_download(self):
        self.assertFalse(downloads(PACKAGES / 'milan-obs/milan-obs.mk'))
        self.assertFalse(downloads(PACKAGES / 'milan-bridge/milan-bridge.mk'))

    def test_the_pipewire_upstream_hash_names_its_version(self):
        mk = (PACKAGES / 'pipewire-upstream/pipewire-upstream.mk').read_text()
        version = re.search(r'^PIPEWIRE_UPSTREAM_VERSION\s*=\s*(\S+)', mk, re.M).group(1)
        # git4 is the archive format suffix of the pinned Buildroot's git downloads
        self.assertTrue(any(line.endswith(f'  pipewire-upstream-{version}-git4.tar.gz')
                            for line in hashed(PACKAGES / 'pipewire-upstream')))


if __name__ == '__main__':
    unittest.main()