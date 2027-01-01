#!/bin/sh
# 在编译完成的 Linux 7.4 源码树中打包 Debian 标准内核镜像包
# 参数: <内核源码目录> <输出 .deb 目录>
set -eu

KSRC="$(CDPATH= cd -- "$1" && pwd)"
OUTDIR="$(CDPATH= cd -- "$2" 2>/dev/null || mkdir -p "$2" && CDPATH= cd -- "$2" && pwd)"
KREL="7.4.0-cuarzo2"
PKG="$OUTDIR/pkg-linux-image"

rm -rf "$PKG"
mkdir -p "$PKG/DEBIAN" "$PKG/boot" "$PKG/lib/modules"
cp -a "$KSRC/arch/x86/boot/bzImage" "$PKG/boot/vmlinuz-$KREL"
cp -a "$KSRC/.config" "$PKG/boot/config-$KREL"
cp -a "$KSRC/System.map" "$PKG/boot/System.map-$KREL"

STAGE="$OUTDIR/mod_stage"
rm -rf "$STAGE"
make -C "$KSRC" modules_install INSTALL_MOD_PATH="$STAGE" INSTALL_MOD_STRIP=1

mkdir -p "$PKG/lib/modules"
cp -a "$STAGE/lib/modules/$KREL" "$PKG/lib/modules/$KREL"
# 移除指向编译目录的符号链接，避免目标机器路径失效
rm -f "$PKG/lib/modules/$KREL/build" "$PKG/lib/modules/$KREL/source"

cat > "$PKG/DEBIAN/control" <<EOF
Package: linux-image-$KREL
Version: 0.1.1-1
Section: kernel
Priority: optional
Architecture: amd64
Maintainer: Cuarzo Clean OS Team <zhouzhehong@users.noreply.github.com>
Depends: initramfs-tools | linux-initramfs-tool, kmod
Provides: linux-image-generic, linux-image-7.4.0-cuarzo
Conflicts: linux-image-7.4.0-cuarzo2
Description: Cuarzo Clean OS Linux 7.4 kernel (fbcon + touchpad drivers)
 Vanilla Linux 7.4 kernel configured on the known-good Cuarzo baseline,
 adding framebuffer console (fbcon/simpledrm) and Intel LPSS / DesignWare I2C
 / Elan / HID-Multitouch touchpad drivers, built-in (=y) for early boot.
EOF

cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
KREL="7.4.0-cuarzo2"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

if [ -d "/lib/modules/$KREL" ]; then
    depmod -a "$KREL" || true
fi

mkdir -p /etc/initramfs-tools
touch /etc/initramfs-tools/modules
grep -q '^i915$' /etc/initramfs-tools/modules || echo "i915" >> /etc/initramfs-tools/modules

if [ ! -f "/boot/initrd.img-$KREL" ]; then
    update-initramfs -c -k "$KREL" || true
else
    update-initramfs -u -k "$KREL" || true
fi

exit 0
EOF
chmod 0755 "$PKG/DEBIAN/postinst"

cat > "$PKG/DEBIAN/prerm" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod 0755 "$PKG/DEBIAN/prerm"

OUT_DEB="$OUTDIR/linux-image-7.4.0-cuarzo2_0.1.1-1_amd64.deb"
dpkg-deb --root-owner-group -Zxz --build "$PKG" "$OUT_DEB"
rm -rf "$PKG" "$STAGE"
ls -lh "$OUT_DEB"
