# 内核精简配置说明（Linux 7.4-cuarzo）

基于 Debian 13 `linux-image-6.12` 官方 `.config` 作为硬件兼容性参考，升级到 kernel.org 原版 Linux 7.4 主线源码并执行 `olddefconfig`。

关键开关：
- `LOCALVERSION="-cuarzo"`，关闭 `MODULE_SIG` / `DEBUG_INFO` / `DEBUG_INFO_BTF`（加速编译、大幅缩小体积）。
- 核心存储内建：`CONFIG_EXT4_FS=y`、`CONFIG_ATA=y`；`NVME` / `SATA_AHCI` 模块化（由 initramfs `MODULES=most` 在挂载根分区前加载）。
- Live 引导支持：`CONFIG_SQUASHFS=y`、`CONFIG_OVERLAY_FS=m`。
- 显卡：`CONFIG_DRM=y`、`CONFIG_DRM_I915=m`、`CONFIG_DRM_VIRTIO_GPU=m`（便于虚拟机测试），显式禁用 `DRM_NOUVEAU` / `DRM_RADEON` / `DRM_AMDGPU`。
- 无线与有线：`IWLWIFI`/`IWLMVM`（`CFG80211`/`MAC80211=y`），仅保留 `WLAN_VENDOR_INTEL` 和 `NET_VENDOR_INTEL`/`NET_VENDOR_REALTEK`。
- 音频：仅保留 Intel HDA 核心与 Realtek / Generic / HDMI 编解码器。
- 裁剪子系统：`MEDIA_SUPPORT=n`、`KVM/VIRTUALIZATION=n`、`INFINIBAND=n`、`STAGING=n`、`CAN=n`、`NFC=n`、`IIO=n`、`USB_SERIAL=n`、触屏/游戏手柄等无关输入子系统关闭。
- 模块安装使用 `INSTALL_MOD_STRIP=1` 剥离符号表，减小安装后 `/lib/modules` 体积。

完整生成的 120KB+ `.config` 已包含在源码归档 `kernel/config-7.4-cuarzo` 中。
