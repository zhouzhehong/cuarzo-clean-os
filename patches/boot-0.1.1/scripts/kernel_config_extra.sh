#!/bin/sh
# 在解压好的 Linux 7.4 源码根目录执行：
# 完整复刻原 ISO 内核配置配方（build_all.py + qos_patch.py 的开关），再追加
#   1) 开机动画/文字控制台所需：FRAMEBUFFER_CONSOLE(fbcon)、SIMPLEDRM、DRM_FBDEV
#   2) 触控板所需：Intel LPSS、DesignWare I2C、I2C_HID、HID_MULTITOUCH、Elan / PS2 Elantech 等
#   3) LOCALVERSION=-cuarzo2（与旧内核 7.4.0-cuarzo 并存、不覆盖、可回滚）
set -e

make defconfig

./scripts/config \
  --set-str SYSTEM_TRUSTED_KEYS "" \
  --set-str SYSTEM_REVOCATION_KEYS "" \
  --set-str LOCALVERSION "-cuarzo2" \
  -d LOCALVERSION_AUTO \
  -d MODULE_SIG -d MODULE_SIG_FORCE -d MODULE_SIG_ALL \
  -d DEBUG_INFO -d DEBUG_INFO_DWARF5 -d DEBUG_INFO_DWARF4 -d DEBUG_INFO_BTF \
  -e DEBUG_INFO_NONE \
  -e EXT4_FS -e SQUASHFS -e OVERLAY_FS -e TMPFS \
  -e ISO9660_FS -e BLK_DEV_LOOP -e BLK_DEV_SR \
  -e USB_STORAGE -e USB_UAS \
  -e ATA -e SATA_AHCI -e ATA_PIIX -e BLK_DEV_NVME -e NVME_CORE \
  -e USB_XHCI_HCD -e USB_EHCI_HCD -m USB_OHCI_HCD -m USB_UHCI_HCD \
  -e USB_HID -e HID -e HID_GENERIC \
  -m DRM_I915 -m DRM_VIRTIO_GPU -e DRM \
  -d DRM_NOUVEAU -d DRM_RADEON -d DRM_AMDGPU \
  -m IWLWIFI -m IWLMVM -e CFG80211 -e MAC80211 \
  -m E1000E -m R8169 \
  -m SND_HDA_INTEL -m SND_HDA_CODEC_REALTEK -m SND_HDA_CODEC_GENERIC -m SND_HDA_CODEC_HDMI \
  -d MEDIA_SUPPORT -d KVM -d VIRTUALIZATION -d INFINIBAND -d STAGING -d CAN -d NFC \
  -d USB_SERIAL \
  -e USER_NS -e FUSE_FS -e BPF_SYSCALL -e BPF_JIT -e CGROUP_BPF \
  -e ZRAM -e ZSMALLOC \
  -d PREEMPT_NONE -d PREEMPT_VOLUNTARY -d PREEMPT_LAZY -e PREEMPT \
  -e MEMCG -e PSI -e CFS_BANDWIDTH \
  \
  -e FB -e FB_CORE -e FB_DEVICE \
  -e FRAMEBUFFER_CONSOLE \
  -e VT_HW_CONSOLE_BINDING \
  -e DRM_SIMPLEDRM \
  -e DRM_FBDEV_EMULATION \
  -e DRM_CLIENT_SELECTION \
  -e DRM_CLIENT_DEFAULT_FBDEV \
  --set-str DRM_CLIENT_DEFAULT "fbdev" \
  -e X86_INTEL_LPSS \
  -e MFD_INTEL_LPSS \
  -e MFD_INTEL_LPSS_PCI \
  -e MFD_INTEL_LPSS_ACPI \
  -e I2C \
  -e I2C_DESIGNWARE_CORE \
  -e I2C_DESIGNWARE_PCI \
  -e I2C_HID \
  -e I2C_HID_ACPI \
  -e HID_MULTITOUCH \
  -e HID_ASUS \
  -e INPUT \
  -e INPUT_KEYBOARD \
  -e INPUT_MOUSE \
  -e MOUSE_PS2 \
  -e MOUSE_PS2_ELANTECH \
  -e MOUSE_PS2_SYNAPTICS \
  -e MOUSE_PS2_ALPS \
  -e MOUSE_PS2_LOGIPS2PP \
  -e MOUSE_PS2_TRACKPOINT \
  -e MOUSE_PS2_CYPRESS \
  -e MOUSE_PS2_FOCALTECH \
  -e MOUSE_ELAN_I2C \
  -e MOUSE_ELAN_I2C_I2C \
  -e MOUSE_ELAN_I2C_SMBUS \
  -e MOUSE_SYNAPTICS_I2C \
  -e MOUSE_PS2_SENTELIC \
  -e SERIO_I8042 \
  -e SERIO_LIBPS2 \
  -e ASUS_WMI \
  -e ASUS_NB_WMI \
  -e VIRTIO \
  -e VIRTIO_PCI \
  -e VIRTIO_BLK \
  -d LOGO \
  -d LOGO_LINUX_MONO \
  -d LOGO_LINUX_VGA16 \
  -d LOGO_LINUX_CLUT224

make olddefconfig

python3 - <<'PYCHECK'
from pathlib import Path
import sys
cfg = {}
for line in Path('.config').read_text().splitlines():
    if line.startswith('CONFIG_') and '=' in line:
        k, v = line.split('=', 1)
        cfg[k] = v

required = {
    'CONFIG_LOCALVERSION': '"-cuarzo2"',
    'CONFIG_DRM_I915': 'm',
    'CONFIG_IWLWIFI': 'm',
    'CONFIG_IWLMVM': 'm',
    'CONFIG_CFG80211': 'y',
    'CONFIG_MAC80211': 'y',
    'CONFIG_SND_HDA_INTEL': 'm',
    'CONFIG_SATA_AHCI': 'y',
    'CONFIG_BLK_DEV_NVME': 'y',
    'CONFIG_EXT4_FS': 'y',
    'CONFIG_SQUASHFS': 'y',
    'CONFIG_OVERLAY_FS': 'y',
    'CONFIG_USB_STORAGE': 'y',
    'CONFIG_USB_XHCI_HCD': 'y',
    'CONFIG_PREEMPT': 'y',
    'CONFIG_MEMCG': 'y',
    'CONFIG_PSI': 'y',
    'CONFIG_CFS_BANDWIDTH': 'y',
    'CONFIG_ZRAM': 'y',
    'CONFIG_FB': 'y',
    'CONFIG_FRAMEBUFFER_CONSOLE': 'y',
    'CONFIG_DRM_SIMPLEDRM': 'y',
    'CONFIG_DRM_FBDEV_EMULATION': 'y',
    'CONFIG_X86_INTEL_LPSS': 'y',
    'CONFIG_I2C_DESIGNWARE_CORE': 'y',
    'CONFIG_I2C_DESIGNWARE_PCI': 'y',
    'CONFIG_I2C_HID': 'y',
    'CONFIG_I2C_HID_ACPI': 'y',
    'CONFIG_HID_MULTITOUCH': 'y',
    'CONFIG_MOUSE_PS2_ELANTECH': 'y',
    'CONFIG_MOUSE_ELAN_I2C': 'y',
}
bad = []
for k, want in required.items():
    got = cfg.get(k)
    if got != want:
        bad.append(f"{k}: want={want} got={got}")
if cfg.get('CONFIG_LOGO') is not None:
    bad.append('CONFIG_LOGO should be disabled')
if cfg.get('CONFIG_DRM_NOUVEAU') is not None:
    bad.append('CONFIG_DRM_NOUVEAU must be disabled')
if bad:
    print("KERNEL CONFIG ASSERT FAILED:")
    print("\n".join(bad))
    sys.exit(1)
print("KERNEL CONFIG ALL ASSERTIONS PASSED")
PYCHECK
