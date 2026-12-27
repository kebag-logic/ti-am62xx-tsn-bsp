################################################################################
#
# board-clock
#
################################################################################

# milan-linux/board-clock takes two sources of milan-linux/telemetry, so the
# whole milan-linux tree is the source (milan-linux/board-clock/README.md)
BOARD_CLOCK_SITE = $(BR2_EXTERNAL_KL_AM62X_PATH)/../milan-linux
BOARD_CLOCK_SITE_METHOD = local
BOARD_CLOCK_LICENSE = Apache-2.0
# the host builds' objects and the milan-fpga link have no place here
BOARD_CLOCK_OVERRIDE_SRCDIR_RSYNC_EXCLUSIONS = --exclude build --exclude .milan-fpga

# no date before the image's own is taken: external.mk's date of the BSP commit
BOARD_CLOCK_MAKE_OPTS = \
	CC="$(TARGET_CC)" \
	CFLAGS="$(TARGET_CFLAGS)" \
	LDFLAGS="$(TARGET_LDFLAGS)" \
	IMAGE_DATE_S=$(SOURCE_DATE_EPOCH) \
	O=$(@D)/board-clock/out

define BOARD_CLOCK_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D)/board-clock $(BOARD_CLOCK_MAKE_OPTS) all
endef

define BOARD_CLOCK_INSTALL_TARGET_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D)/board-clock $(BOARD_CLOCK_MAKE_OPTS) \
		DESTDIR=$(TARGET_DIR) PREFIX=/usr install
endef

# the service's own user: no password, no home, no login shell
define BOARD_CLOCK_USERS
	clock -1 clock -1 * - - - Board date service
endef

$(eval $(generic-package))
