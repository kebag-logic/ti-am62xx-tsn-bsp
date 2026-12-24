# KL_COMMON_END: the closing tree (common/README.md). It loads last and
# applies, once, the logic KL_COMMON defines: by now every tree has added its
# packages, so a loop over every package sees them all, flexptp-gptp of the
# SoC tree among them. It names no product.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

ifneq ($(KL_COMMON_DEFINED),y)
$(error KL_COMMON_END: KL_COMMON is not loaded: it defines what this tree applies)
endif
ifdef KL_COMMON_APPLIED
$(error KL_COMMON_END: the common logic is applied a second time)
endif
KL_COMMON_APPLIED := y

ifneq ($(filter-out $(KL_COMMON_KNOWN_FIXES),$(KL_COMMON_FIXES)),)
$(error KL_COMMON_END: unknown fix "$(filter-out $(KL_COMMON_KNOWN_FIXES),$(KL_COMMON_FIXES))" \
	in KL_COMMON_FIXES: the fixes are $(KL_COMMON_KNOWN_FIXES))
endif

# ---------------------------------------------------------------------------
# The recipe fixes the SoC tree selected (KL_COMMON_FIXES)
ifneq ($(filter bash-pipesize,$(KL_COMMON_FIXES)),)
BASH_POST_PATCH_HOOKS += KL_BASH_PIPESIZE
endif

ifneq ($(filter rauc-no-pkcs11,$(KL_COMMON_FIXES)),)
RAUC_CONF_OPTS += $(KL_RAUC_NO_PKCS11)
HOST_RAUC_CONF_OPTS += $(KL_RAUC_NO_PKCS11)
endif

# stress-ng.mk came before this file, and its configure step already holds its
# dependencies: the step gets these too.
ifneq ($(filter stress-ng-libs,$(KL_COMMON_FIXES)),)
ifeq ($(BR2_PACKAGE_STRESS_NG),y)
STRESS_NG_DEPENDENCIES += $(KL_STRESS_NG_LIBS)
$(STRESS_NG_TARGET_CONFIGURE): | $(KL_STRESS_NG_LIBS)
endif
endif

ifneq ($(filter util-linux-libs,$(KL_COMMON_FIXES)),)
ifeq ($(BR2_PER_PACKAGE_DIRECTORIES)$(BR2_PACKAGE_UTIL_LINUX)$(BR2_PACKAGE_UTIL_LINUX_LIBS),yyy)
TARGET_FINALIZE_HOOKS += KL_UTIL_LINUX_LIBS_FROM_UTIL_LINUX
endif
endif

# ---------------------------------------------------------------------------
# Reproducible build: the same BSP commit gives the same root file system,
# byte for byte, in any directory. Mandatory: not a switch.
ifeq ($(BR2_REPRODUCIBLE),y)

# Only with the Buildroot the BSP pins (buildroot.pin), unmodified.
KL_COMMON_BUILDROOT_HEAD := $(shell git -C $(TOPDIR) rev-parse -q --verify HEAD 2>/dev/null)
ifneq ($(KL_COMMON_BUILDROOT_HEAD),$(KL_COMMON_BUILDROOT_REV))
$(error Buildroot in $(TOPDIR) is at "$(KL_COMMON_BUILDROOT_HEAD)", not at $(KL_COMMON_BUILDROOT_REV) as buildroot.pin requires)
endif
ifneq ($(shell git -C $(TOPDIR) status --porcelain --untracked-files=no),)
$(error Buildroot in $(TOPDIR) has local changes: the build would not be the pinned one)
endif

# Every date in the image is the BSP commit's, as the kernel's
# KBUILD_BUILD_TIMESTAMP is, rather than Buildroot's own commit date. One set
# in the environment wins.
ifneq ($(origin SOURCE_DATE_EPOCH),environment)
SOURCE_DATE_EPOCH := $(or $(KL_COMMON_EPOCH),$(SOURCE_DATE_EPOCH))
endif

# Every target package: libtool packages take the RPATH hook, CMake packages
# the install RPATH.
KL_COMMON_TARGET = $(filter target,$($(call UPPERCASE,$(1))_TYPE))
$(foreach p,$(PACKAGES),$(if $(and $(call KL_COMMON_TARGET,$(p)),$(filter YES NO,$($(call UPPERCASE,$(p))_LIBTOOL_PATCH))),\
	$(eval $(call UPPERCASE,$(p))_POST_CONFIGURE_HOOKS += KL_LIBTOOL_NO_BUILD_RPATH)))
$(foreach p,$(PACKAGES),$(if $(and $(call KL_COMMON_TARGET,$(p)),$($(call UPPERCASE,$(p))_GENERATOR)),\
	$(eval $(call UPPERCASE,$(p))_CONF_OPTS += $(KL_CMAKE_INSTALL_RPATH))))

endif
