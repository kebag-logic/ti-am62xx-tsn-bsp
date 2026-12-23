# KL_AM62X: the AM62x SoC tree. It loads between KL_COMMON and the closing
# tree KL_COMMON_END (common/README.md), which applies the logic both BSPs
# share; this tree holds the AM62x's own recipes and names the fixes it needs.
ifneq ($(KL_COMMON_DEFINED),y)
$(error KL_AM62X: load KL_COMMON first: build through the BSP's Makefile)
endif

# Include every package .mk under this external tree
include $(sort $(wildcard $(BR2_EXTERNAL_KL_AM62X_PATH)/package/*/*.mk))

# Use generic display names for network capture equipment in the board's hardware catalogue.
ifeq ($(BR2_PACKAGE_MILAN_BRIDGE),y)
define KL_USB_CATALOGUE_NAMES
	sed -i -f $(BR2_EXTERNAL_KL_AM62X_PATH)/board/bb-pocketbeagle2/usb-catalogue.sed $(@D)/hwdb/20-usb-vendor-model.hwdb
endef
EUDEV_POST_PATCH_HOOKS += KL_USB_CATALOGUE_NAMES
endif

# The common recipe fixes this image needs (common/kl-common/external.mk):
# bash's pipe size the target's, not the build host's; RAUC without the
# PKCS#11 engine (the bundle is signed with a PEM key); stress-ng's undeclared
# libraries; util-linux's libraries over util-linux-libs' copies.
KL_COMMON_FIXES += bash-pipesize rauc-no-pkcs11 stress-ng-libs util-linux-libs
