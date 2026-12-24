# br2-external

The Buildroot external tree of this BSP (`BR2_EXTERNAL`, name `KL_AM62X`): packages, defconfigs and root file system overlays. Its guide is [Buildroot external tree](../docs/build/buildroot.md).

It loads between the two [common trees](../common/README.md), which hold the logic every BSP shares. It reads the BSP's files through `KL_BSP_ROOT`, never through `../`.
