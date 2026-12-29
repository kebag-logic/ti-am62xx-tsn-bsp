################################################################################
#
# milan-telemetry
#
################################################################################

# milan-linux/telemetry, built on its own: it reads the shared memory of
# milan-bridge's daemons through two of milan-linux/src's readers, so the
# whole milan-linux tree is the source (milan-linux/telemetry/README.md)
MILAN_TELEMETRY_SITE = $(BR2_EXTERNAL_KL_AM62X_PATH)/../milan-linux
MILAN_TELEMETRY_SITE_METHOD = local
MILAN_TELEMETRY_LICENSE = Apache-2.0
# the host builds' objects and the milan-fpga link have no place here
MILAN_TELEMETRY_OVERRIDE_SRCDIR_RSYNC_EXCLUSIONS = --exclude build --exclude .milan-fpga

# the BSP's version, which the exporter reports (milan_exporter_build_info)
MILAN_TELEMETRY_VERSION_TEXT = $(shell cat $(BR2_EXTERNAL_KL_AM62X_PATH)/../VERSION)

MILAN_TELEMETRY_MAKE_OPTS = \
	CC="$(TARGET_CC)" \
	CFLAGS="$(TARGET_CFLAGS)" \
	LDFLAGS="$(TARGET_LDFLAGS)" \
	TM_VERSION=$(MILAN_TELEMETRY_VERSION_TEXT) \
	O=$(@D)/telemetry/out

define MILAN_TELEMETRY_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D)/telemetry $(MILAN_TELEMETRY_MAKE_OPTS) all
endef

define MILAN_TELEMETRY_INSTALL_TARGET_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D)/telemetry $(MILAN_TELEMETRY_MAKE_OPTS) \
		DESTDIR=$(TARGET_DIR) PREFIX=/usr install
endef

# the exporter's own user: no password, no home, no login shell
define MILAN_TELEMETRY_USERS
	telemetry -1 telemetry -1 * - - - Board telemetry exporter
endef

$(eval $(generic-package))
