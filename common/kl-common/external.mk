# KL_COMMON: the Buildroot logic both BSPs share (common/README.md).
#
# This tree loads first and applies nothing. It checks the loading order and
# the BSP root, and defines the logic. The closing tree KL_COMMON_END loads
# last and applies it once: a loop over every package sees only the packages
# of the trees loaded before it, and the SoC tree's recipes come after this one.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# ---------------------------------------------------------------------------
# The order: KL_COMMON, KL_MILAN when the image has the daemon, one SoC tree,
# KL_COMMON_END. Buildroot includes the trees' external.mk in this order.
KL_COMMON_MIDDLE := $(filter-out KL_COMMON KL_COMMON_END,$(BR2_EXTERNAL_NAMES))
ifneq ($(firstword $(BR2_EXTERNAL_NAMES)) $(lastword $(BR2_EXTERNAL_NAMES)),KL_COMMON KL_COMMON_END)
$(error KL_COMMON: the trees are "$(BR2_EXTERNAL_NAMES)": KL_COMMON loads first and KL_COMMON_END last)
endif
ifeq ($(filter 1 2,$(words $(KL_COMMON_MIDDLE))),)
$(error KL_COMMON: one SoC tree goes between KL_COMMON and KL_COMMON_END, not "$(KL_COMMON_MIDDLE)")
endif
ifeq ($(words $(KL_COMMON_MIDDLE)),2)
ifneq ($(firstword $(KL_COMMON_MIDDLE)),KL_MILAN)
$(error KL_COMMON: only KL_MILAN may load before the SoC tree, not $(firstword $(KL_COMMON_MIDDLE)))
endif
endif

# ---------------------------------------------------------------------------
# The root: a tree reads the BSP's files through KL_BSP_ROOT, never through a
# relative path out of itself. The BSP's Makefile gives it on every Buildroot
# call; it reaches the post-build scripts in their environment.
ifeq ($(filter /%,$(KL_BSP_ROOT)),)
$(error KL_COMMON: KL_BSP_ROOT is "$(KL_BSP_ROOT)": build through the BSP's Makefile, which gives its root)
endif
ifeq ($(wildcard $(KL_BSP_ROOT)/VERSION),)
$(error KL_COMMON: KL_BSP_ROOT=$(KL_BSP_ROOT) holds no VERSION: not a BSP root)
endif
export KL_BSP_ROOT

# ---------------------------------------------------------------------------
# Reproducible build (BR2_REPRODUCIBLE): KL_COMMON_END refuses any Buildroot
# but the pinned one, unmodified, and dates the build by the BSP commit.
KL_COMMON_BUILDROOT_REV = $(shell sed -n 's/^BUILDROOT_REV=//p' $(KL_BSP_ROOT)/buildroot.pin)
# The date is read by the common version tool, beside this tree, on the BSP.
KL_COMMON_EPOCH = $(shell python3 $(BR2_EXTERNAL_KL_COMMON_PATH)/../tools/version.py --root $(KL_BSP_ROOT) epoch)

# No directory of the output tree in the RPATH libtool links into a target
# binary: fix-rpath would blank it, but its length would stay in the binary
# (scripts/libtool-no-build-rpath.py). A post-configure hook of every target
# autotools package.
define KL_LIBTOOL_NO_BUILD_RPATH
	python3 $(BR2_EXTERNAL_KL_COMMON_PATH)/scripts/libtool-no-build-rpath.py $(@D) $(BASE_DIR)
endef
# The same with CMake: it links with the build tree's RPATH and empties it at
# install, but the old string's bytes stay in the binary (fw_printenv). Every
# target CMake package links with the installed RPATH from the start instead.
KL_CMAKE_INSTALL_RPATH = -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON

# ---------------------------------------------------------------------------
# Recipe fixes. Each is a switch: the SoC tree names the ones it needs in
# KL_COMMON_FIXES, and KL_COMMON_END applies those.
KL_COMMON_KNOWN_FIXES = bash-pipesize rauc-no-pkcs11 stress-ng-libs util-linux-libs

# bash-pipesize: bash measures PIPESIZE, which decides whether a here-document
# goes through a pipe, on the build host: builtins/psize.sh fills a pipe for
# 3 s. A host whose user holds many pipes gives a new one 2 pages, not 16, so
# the same commit built bash with 8192 or 65536. The probe answers the
# target's: Linux's 16 pages of 4 KiB, what an unloaded host measures. The
# check fails the build when a new bash changes the probe.
define KL_BASH_PIPESIZE
	$(SED) 's#^\./psize\.aux 2>"\$$TMPFILE" | sleep 3$$#echo 65536 >"$$TMPFILE"#' $(@D)/builtins/psize.sh
	grep -qx 'echo 65536 >"$$TMPFILE"' $(@D)/builtins/psize.sh
endef

# rauc-no-pkcs11: RAUC 1.15.2 with OpenSSL 3.6 forces OPENSSL_NO_ENGINE. A
# BSP that signs with a PEM key drops the deprecated PKCS#11 engine path.
KL_RAUC_NO_PKCS11 = -Dpkcs11_engine=false

# stress-ng-libs: stress-ng uses libcrypt, libkmod, zlib and libcap's header
# when its build finds them (the crypt, module and zlib stressors, capability
# checks), and Buildroot's recipe declares none: with per-package directories
# it would find none. Declared, so the image keeps them.
KL_STRESS_NG_LIBS = $(if $(BR2_PACKAGE_LIBXCRYPT),libxcrypt) $(if $(BR2_PACKAGE_KMOD),kmod) \
	$(if $(BR2_PACKAGE_ZLIB),zlib) $(if $(BR2_PACKAGE_LIBCAP),libcap)

# util-linux-libs: two packages install libblkid, libfdisk, libmount,
# libsmartcols and libuuid: util-linux-libs, and util-linux, which builds them
# again for its programs and installs after it. Without per-package
# directories the later install wins: util-linux's copies, the ones its
# programs were built with. With them, Buildroot merges the target folders in
# name order, and util-linux-libs' copies would win. The files both list are
# copied from util-linux's folder again, before the target is stripped.
define KL_UTIL_LINUX_LIBS_FROM_UTIL_LINUX
	sed -n 's/^util-linux,//p' $(UTIL_LINUX_DIR)/.files-list.txt | sort -u > $(BUILD_DIR)/kl-util-linux-files.txt
	set -o pipefail; sed -n 's/^util-linux-libs,//p' $(UTIL_LINUX_LIBS_DIR)/.files-list.txt | sort -u \
		| comm -12 - $(BUILD_DIR)/kl-util-linux-files.txt \
		| rsync -a --ignore-times --files-from=- $(PER_PACKAGE_DIR)/util-linux/target/ $(TARGET_DIR)/
endef

# The SoC tree adds its switches to this list.
KL_COMMON_FIXES ?=
KL_COMMON_DEFINED := y
