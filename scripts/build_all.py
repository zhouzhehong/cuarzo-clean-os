#!/usr/bin/env python3
"""
Self-contained build for GitHub-hosted runner (ubuntu-24.04, full root VM):
1. Host packages -> 2. Vanilla Linux 7.4 build (slim config, critical boot drivers built-in) ->
3. Debian 13 minbase chroot + native Cuarzo -> Audit -> kernel & initrd ->
4. squashfs + BIOS/UEFI GRUB hybrid ISO -> 5. QEMU boot + screenshots + serial memory probe.
"""
import os, sys, subprocess, shutil, time, socket, signal, hashlib

BASE = '/tmp/cuarzo-build'
CHROOT = f'{BASE}/chroot'
ISOROOT = f'{BASE}/iso'
OUT = os.path.join(os.getcwd(), 'out')
KREL_FILE = '/tmp/cb_krel.txt'
os.makedirs(BASE, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

def log(m):
    print(f'[{time.strftime("%H:%M:%S")}] {m}', flush=True)

def run(cmd, check=True, cwd=None, timeout=None):
    log('RUN: ' + (cmd if isinstance(cmd, str) else ' '.join(cmd)))
    r = subprocess.run(cmd, shell=isinstance(cmd, str), cwd=cwd, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f'Command failed rc={r.returncode}: {cmd}')
    return r.returncode

def out(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    return r.stdout.strip()

def crun(cmd, check=True):
    log('CHROOT: ' + cmd[:200])
    r = subprocess.run(['sudo', 'chroot', CHROOT, '/bin/bash', '-c',
                        'export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; '
                        'export DEBIAN_FRONTEND=noninteractive; ' + cmd],
                       capture_output=True, text=True)
    if r.stdout.strip():
        log('  stdout: ' + r.stdout[-1000:].replace('\n', ' | '))
    if r.returncode != 0 and r.stderr.strip():
        log('  stderr: ' + r.stderr[-1000:].replace('\n', ' | '))
    if check and r.returncode != 0:
        raise RuntimeError(f'Chroot failed rc={r.returncode}: {cmd[:150]}\n{r.stderr[-1000:]}')
    return r.stdout

def write_chroot(relpath, content, mode='0644'):
    p = os.path.join(CHROOT, relpath.lstrip('/'))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f'/tmp/cb_write_{int(time.time()*1000000)}'
    open(tmp, 'w').write(content)
    os.chmod(tmp, int(mode, 8))
    run(['sudo', 'cp', '-f', tmp, p])
    os.remove(tmp)
    run(['sudo', 'chmod', mode, p])

def mount_chroot():
    unmount_chroot()
    for src, dst in [('/dev', f'{CHROOT}/dev'), ('/proc', f'{CHROOT}/proc'), ('/sys', f'{CHROOT}/sys')]:
        os.makedirs(dst, exist_ok=True)
        run(['sudo', 'mount', '--bind', src, dst])
    run(['sudo', 'mount', '-t', 'tmpfs', '-o', 'mode=0755', 'tmpfs', f'{CHROOT}/run'])

def unmount_chroot():
    lines = open('/proc/self/mountinfo').read().splitlines()
    mps = []
    for ln in lines:
        parts = ln.split()
        if len(parts) > 4 and (parts[4] == CHROOT or parts[4].startswith(CHROOT + '/')):
            mps.append(parts[4].replace('\\040', ' '))
    for mp in sorted(set(mps), key=len, reverse=True):
        r = subprocess.run(['sudo', 'umount', mp], capture_output=True)
        if r.returncode != 0:
            subprocess.run(['sudo', 'umount', '-l', mp], capture_output=True)

try:
    log('=== Stage 1: Free runner disk & install host build packages ===')
    run('sudo rm -rf /opt/android /usr/share/dotnet /opt/ghc /usr/local/.ghcup 2>/dev/null || true', check=False)
    run('sudo apt-get update -y -o Acquire::Retries=3')
    run('sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends '
        'debootstrap squashfs-tools xorriso grub-common grub-pc-bin grub-efi-amd64-bin '
        'mtools dosfstools qemu-system-x86 qemu-system-modules-opengl libgl1-mesa-dri qemu-utils ovmf zstd xz-utils cpio '
        'ca-certificates curl gnupg bc bison flex libssl-dev libelf-dev kmod '
        'python3-pil python3-yaml git')
    log('Disk after cleanup:\n' + out('df -h /'))
    log(f'nproc={out("nproc")}, mem={out("free -h | head -n2").replace(chr(10), " | ")}')
    log('KVM device exists: ' + str(os.path.exists('/dev/kvm')))
    if os.path.exists('/dev/kvm'):
        run('echo \'KERNEL=="kvm", GROUP="kvm", MODE="0666", OPTIONS+="static_node=kvm"\' | sudo tee /etc/udev/rules.d/99-kvm4all.rules')
        run('sudo udevadm control --reload-rules || true')
        run('sudo udevadm trigger --name-match=kvm || true')
        run('sudo chmod 666 /dev/kvm || true', check=False)

    # ---------------- Stage 2: Vanilla Linux 7.4 kernel (cached) ----------------
    log('=== Stage 2: Vanilla Linux 7.4 mainline kernel ===')
    kcache = '/tmp/cb_kernel_cache'
    run(f'sudo mkdir -p {kcache} && sudo chmod -R a+rX {kcache}')
    modstage = '/tmp/mod_stage'
    cached = os.path.exists(f'{kcache}/bzImage') and os.path.exists(f'{kcache}/modules.tar.zst') and os.path.exists(f'{kcache}/krel.txt')
    ksrc_root = '/tmp/kern7_4'
    SRC = f'{ksrc_root}/linux-7.4'

    if cached:
        log('KERNEL CACHE HIT - reusing prebuilt kernel artifacts!')
        run('sudo chmod -R u+rwX /tmp/cb_kernel_cache')
        krel = open(f'{kcache}/krel.txt').read().strip()
        run(f'sudo rm -rf {modstage} && sudo mkdir -p {modstage}')
        run(f'sudo tar --zstd -xf {kcache}/modules.tar.zst -C {modstage}')
        run(f'sudo cp {kcache}/bzImage /tmp/bzImage_cached')
        run(f'sudo cp {kcache}/kernel-config /tmp/kernel_config_cached')
        open(KREL_FILE, 'w').write(krel)
        run('sudo chown $(id -u):$(id -g) /tmp/bzImage_cached /tmp/kernel_config_cached')
        shutil.copy2('/tmp/kernel_config_cached', f'{OUT}/kernel-config-7.4-cuarzo')
    else:
        log('KERNEL CACHE MISS - compiling Linux 7.4 from source...')
        run(f'sudo rm -rf {ksrc_root} && sudo mkdir -p {ksrc_root}')
        tgz = f'{ksrc_root}/linux-7.4.tar.xz'
        run(f'curl -fL --retry 5 -o {tgz} https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.4.tar.xz', timeout=900)
        run(f'sudo tar -xf {tgz} -C {ksrc_root}')
        run('make defconfig', cwd=SRC)
        run(f'''cd {SRC} && ./scripts/config \
  --set-str SYSTEM_TRUSTED_KEYS "" \
  --set-str SYSTEM_REVOCATION_KEYS "" \
  --set-str LOCALVERSION "-cuarzo" \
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
  -d USB_SERIAL -d INPUT_TOUCHSCREEN \
  -e USER_NS -e FUSE_FS -e BPF_SYSCALL -e BPF_JIT -e CGROUP_BPF \
  -e ZRAM -e ZSMALLOC''')
        run('make olddefconfig', cwd=SRC)
        cfg_lines = open(f'{SRC}/.config').read().splitlines()
        n_mod = sum(1 for l in cfg_lines if l.endswith('=m'))
        log(f'Kernel (=m) module count: {n_mod}')
        for must in ('CONFIG_EXT4_FS=y', 'CONFIG_SQUASHFS=y', 'CONFIG_OVERLAY_FS=y', 'CONFIG_USB_STORAGE=y',
                     'CONFIG_BLK_DEV_SR=y', 'CONFIG_BLK_DEV_LOOP=y', 'CONFIG_BLK_DEV_NVME=y', 'CONFIG_SATA_AHCI=y',
                     'CONFIG_DRM_I915=m', 'CONFIG_IWLWIFI=m', 'CONFIG_IWLMVM=m',
                     'CONFIG_USER_NS=y', 'CONFIG_FUSE_FS=y', 'CONFIG_ZRAM=y'):
            assert must in cfg_lines, f'Missing config {must}'
        assert '# CONFIG_DRM_NOUVEAU is not set' in cfg_lines

        run('make -j$(nproc) bzImage modules', cwd=SRC)
        run(f'sudo rm -rf {modstage}')
        run(f'make modules_install INSTALL_MOD_PATH={modstage} INSTALL_MOD_STRIP=1', cwd=SRC)
        krel = out(f'make -C {SRC} -s kernelrelease')
        log(f'Kernel release string: {krel}')
        open(KREL_FILE, 'w').write(krel)
        shutil.copy2(f'{SRC}/.config', f'{OUT}/kernel-config-7.4-cuarzo')
        # Save kernel artifacts into cache dir for subsequent runs
        run(f'sudo cp {SRC}/arch/x86/boot/bzImage {kcache}/bzImage')
        run(f'sudo cp {SRC}/.config {kcache}/kernel-config')
        run(f'sudo tar --zstd -cf {kcache}/modules.tar.zst -C {modstage} lib/modules/{krel}')
        open('/tmp/krel_tmp', 'w').write(krel)
        run(f'sudo cp /tmp/krel_tmp {kcache}/krel.txt')
        run(f'sudo chmod -R a+rX {kcache}')

    SRC = f'{ksrc_root}/linux-7.4'

    # ---------------- Stage 3: Debian 13 minbase chroot ----------------
    log('=== Stage 3: Build Debian 13 minbase chroot + native Cuarzo desktop ===')
    run(f'sudo rm -rf {BASE} && sudo mkdir -p {CHROOT}')
    run(['sudo', 'debootstrap', '--variant=minbase', '--arch=amd64',
         '--include=apt,ca-certificates,gnupg,curl',
         'trixie', CHROOT, 'https://deb.debian.org/debian/'], timeout=900)

    sources = ('deb https://deb.debian.org/debian trixie main contrib non-free non-free-firmware\n'
               'deb https://deb.debian.org/debian trixie-updates main contrib non-free non-free-firmware\n'
               'deb https://security.debian.org/debian-security trixie-security main contrib non-free non-free-firmware\n')
    write_chroot('/etc/apt/sources.list', sources)
    run('curl -fsSL --retry 5 https://download.opensuse.org/repositories/home:/cuarzo/Debian_13/Release.key -o /tmp/cuarzo.key')
    run('gpg --batch --yes --no-tty --dearmor -o /tmp/cuarzo.gpg /tmp/cuarzo.key')
    run(f'sudo mkdir -p {CHROOT}/etc/apt/keyrings && sudo cp -f /tmp/cuarzo.gpg {CHROOT}/etc/apt/keyrings/cuarzo.gpg')
    write_chroot('/etc/apt/sources.list.d/cuarzo.list',
                 'deb [signed-by=/etc/apt/keyrings/cuarzo.gpg] https://download.opensuse.org/repositories/home:/cuarzo/Debian_13/ /\n')
    write_chroot('/usr/sbin/policy-rc.d', '#!/bin/sh\nexit 101\n', mode='0755')
    write_chroot('/etc/apt/apt.conf.d/99parallel',
                 'Acquire::http::Max-Connections "12";\nAcquire::https::Max-Connections "12";\nAcquire::Retries "5";\n')
    run(f'sudo rm -f {CHROOT}/etc/resolv.conf && sudo cp -L /etc/resolv.conf {CHROOT}/etc/resolv.conf')

    mount_chroot()
    try:
        crun('apt-get update -o Acquire::Retries=5 -o Acquire::ForceIPv4=true -o Acquire::http::Timeout=60 -o Acquire::https::Timeout=60')
        allowlist = [
            'systemd-sysv','libpam-systemd','udev','dbus','dbus-user-session','kmod','initramfs-tools',
            'locales','console-setup','keyboard-configuration','sudo','ca-certificates','rsync','pciutils','usbutils',
            'grub-common','grub-pc-bin','grub-efi','grub-efi-amd64-bin','efibootmgr','os-prober',
            'network-manager','firmware-iwlwifi','firmware-misc-nonfree','intel-microcode',
            'cuarzo-desktop','libgl1-mesa-dri','libegl-mesa0','libgbm1','libdrm2','mesa-vulkan-drivers','qt6-wayland','xwayland',
            'pipewire-bin','wireplumber','pipewire-pulse','rtkit','pulseaudio-utils','sound-theme-freedesktop',
            'gsettings-desktop-schemas','xdg-desktop-portal','xdg-desktop-portal-cz','xdg-desktop-portal-gtk','xdg-utils',
            'udisks2','libglib2.0-bin','upower','gstreamer1.0-libav','gstreamer1.0-pipewire','ffmpegthumbnailer',
            'fonts-noto-cjk','fonts-noto-color-emoji','fcitx5','fcitx5-chinese-addons',
            'live-boot','live-boot-initramfs-tools','live-config','live-config-systemd',
            'fuse3','systemd-zram-generator',
            'calamares','calamares-settings-debian','greetd','tuigreet',
            'foot','mousepad','xfce4-taskmanager','btop'
        ]
        inst_cmd = ('apt-get install -y --no-install-recommends -o Acquire::ForceIPv4=true '
                    '-o Acquire::Retries=5 ' + ' '.join(allowlist))
        installed_ok = False
        for attempt in range(1, 6):
            try:
                crun(inst_cmd, check=True)
                installed_ok = True
                break
            except RuntimeError as err:
                log(f'apt-get install attempt {attempt} failed, retrying in 5s: {str(err)[:300]}')
                time.sleep(5)
        assert installed_ok, 'apt-get install failed after 5 attempts'

        # Force key drivers into initramfs so display/Wi-Fi/sound/USB work on real hardware
        write_chroot('/etc/initramfs-tools/modules',
                     'i915\niwlwifi\niwlmvm\nvirtio_gpu\nsnd_hda_intel\nsnd_hda_codec_realtek\nsnd_hda_codec_hdmi\n')

        krel = open(KREL_FILE).read().strip()
        bz_src = '/tmp/bzImage_cached' if cached else f'{SRC}/arch/x86/boot/bzImage'
        cfg_src = '/tmp/kernel_config_cached' if cached else f'{SRC}/.config'
        run(f'sudo mkdir -p {CHROOT}/lib/modules')
        run(f'sudo rm -rf {CHROOT}/lib/modules/{krel}')
        run(f'sudo cp -r {modstage}/lib/modules/{krel} {CHROOT}/lib/modules/{krel}')
        run(f'sudo rm -f {CHROOT}/lib/modules/{krel}/build {CHROOT}/lib/modules/{krel}/source')
        run(f'sudo cp {bz_src} {CHROOT}/boot/vmlinuz-{krel}')
        run(f'sudo cp {cfg_src} {CHROOT}/boot/config-{krel}')
        crun(f'depmod -a {krel} || true')
        crun(f'update-initramfs -c -k {krel}')
        assert os.path.exists(f'{CHROOT}/boot/initrd.img-{krel}'), 'initrd not generated'
        run(f'sudo ln -sf vmlinuz-{krel} {CHROOT}/boot/vmlinuz')
        run(f'sudo ln -sf initrd.img-{krel} {CHROOT}/boot/initrd.img')
        lsinit = out(f'sudo chroot {CHROOT} lsinitramfs /boot/initrd.img-{krel}')
        for mod in ['i915', 'iwlwifi', 'iwlmvm', 'virtio_gpu', 'usb_storage', 'xhci_hcd']:
            found = [l for l in lsinit.splitlines() if f'{mod}.ko' in l]
            log(f'initramfs check {mod}: {len(found)} -> {found[:1]}')
    finally:
        unmount_chroot()

    # Build the patched native Shelf and Crystals executables from their exact OBS-pinned
    # upstream commits. The overlay package diverts, rather than overwrites, the stock binaries.
    log('=== Stage 3b: Build native Genie + Dock wave animation patch ===')
    mount_chroot()
    try:
        run([sys.executable, 'scripts/build_cuarzo_animation_patch.py', '--chroot', CHROOT, '--out', OUT])
    finally:
        unmount_chroot()

    # ---------------- Audit & system configuration ----------------
    log('=== Stage 4: Strict purity audit + system config ===')
    mount_chroot()
    pkgs_out = crun('dpkg-query -W -f=\'${Package}\t${Architecture}\t${Version}\n\'')
    plist = [l.split('\t') for l in pkgs_out.splitlines() if '\t' in l]
    names = {p[0] for p in plist}
    arches = {p[1] for p in plist}
    assert arches <= {'amd64', 'all'}, f'Non amd64 packages: {arches}'
    forbidden = {'nautilus','thunar','pcmanfm','dolphin','gnome-shell','gdm3','mutter','totem',
                 'gnome-terminal','evolution-data-server','plasma-desktop','kde-plasma-desktop','xterm'}
    bad = sorted(names & forbidden)
    gnome_shell_pkgs = [n for n in names if n.startswith('gnome-') or n == 'gdm3']
    assert not bad, f'Forbidden packages present: {bad}'
    assert not gnome_shell_pkgs, f'GNOME packages present: {gnome_shell_pkgs}'

    run(f'sudo rm -f {CHROOT}/usr/sbin/policy-rc.d')
    write_chroot('/etc/hostname', 'cuarzo-clean\n')
    write_chroot('/etc/hosts', '127.0.0.1 localhost\n127.0.1.1 cuarzo-clean\n')
    write_chroot('/etc/default/locale', 'LANG=zh_CN.UTF-8\n')
    crun('sed -i "s/^# *\\(zh_CN.UTF-8 UTF-8\\)/\\1/; s/^# *\\(en_US.UTF-8 UTF-8\\)/\\1/" /etc/locale.gen && locale-gen')
    write_chroot('/etc/default/keyboard',
                 'XKBMODEL="pc105"\nXKBLAYOUT="us"\nXKBVARIANT=""\nXKBOPTIONS=""\nBACKSPACE="guess"\n')
    write_chroot('/etc/NetworkManager/NetworkManager.conf',
                 '[main]\nplugins=keyfile\ndns=default\nrc-manager=file\n')
    run(f'sudo rm -f {CHROOT}/etc/resolv.conf')
    write_chroot('/etc/resolv.conf', '# Generated by NetworkManager\nnameserver 1.1.1.1\nnameserver 8.8.8.8\n')

    crun('useradd -m -u 1000 -s /bin/bash -G sudo,video,render,audio,netdev,plugdev liveuser || true')
    crun('echo "liveuser:live" | chpasswd')
    write_chroot('/etc/sudoers.d/liveuser', 'liveuser ALL=(ALL:ALL) NOPASSWD:ALL\n', mode='0440')
    run(f'sudo chown root:root {CHROOT}/etc/sudoers.d/liveuser')
    crun('id greeter >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /run/greeter greeter')
    os.makedirs(f'{CHROOT}/var/cache/greetd', exist_ok=True)
    crun('chown -R greeter:greeter /var/cache/greetd || true', check=False)

    # Exact official upstream /etc/pam.d/greetd from Debian greetd package (offline, pristine)
    write_chroot('/etc/pam.d/greetd', '''#%PAM-1.0
@include login

-auth        optional        pam_gnome_keyring.so
-auth        optional        pam_kwallet5.so

-session     optional        pam_gnome_keyring.so auto_start
-session     optional        pam_kwallet5.so auto_start
''')

    greetd_bin = '/usr/sbin/greetd' if os.path.exists(f'{CHROOT}/usr/sbin/greetd') else '/usr/bin/greetd'
    # Auto-detect Cuarzo session command
    session_cmd = '/usr/bin/cuarzo-session'
    if not os.path.exists(f'{CHROOT}{session_cmd}'):
        cand = [x for x in ['cuarzo-session', 'startcuarzo', 'cuarzo'] if os.path.exists(f'{CHROOT}/usr/bin/{x}')]
        if cand:
            session_cmd = f'/usr/bin/{cand[0]}'
        else:
            wsdir = f'{CHROOT}/usr/share/wayland-sessions'
            if os.path.isdir(wsdir):
                for fn in sorted(os.listdir(wsdir)):
                    if 'cuarzo' in fn.lower():
                        for ln in open(os.path.join(wsdir, fn)).read().splitlines():
                            if ln.startswith('Exec='):
                                session_cmd = ln[5:].strip()
                                break
    log(f'Real Cuarzo session command: {session_cmd}')
    bins = sorted(x for x in os.listdir(f'{CHROOT}/usr/bin') if any(k in x.lower() for k in ('cuarzo', 'shelf', 'firmament', 'crystals', 'desk')))
    log('Cuarzo-related bins in /usr/bin: ' + ', '.join(bins))
    real_bin = session_cmd
    # Wrapper defaults GAPI to GL when render node exists, else RS (pure CPU raster)
    write_chroot('/usr/local/bin/cuarzo-session', f'''#!/bin/sh
export XDG_RUNTIME_DIR="${{XDG_RUNTIME_DIR:-/run/user/$(id -u)}}"
mkdir -p "$XDG_RUNTIME_DIR" 2>/dev/null || true
chmod 700 "$XDG_RUNTIME_DIR" 2>/dev/null || true
if [ -z "$CZ_REAM_GAPI" ]; then
    if ls /dev/dri/renderD* >/dev/null 2>&1; then
        CZ_REAM_GAPI=GL
    else
        CZ_REAM_GAPI=RS
    fi
fi
export CZ_REAM_GAPI
if [ "$CZ_REAM_GAPI" = "RS" ]; then
    export WEBKIT_DISABLE_DMABUF_RENDERER="${{WEBKIT_DISABLE_DMABUF_RENDERER:-1}}"
fi
export CZ_ASSET_BROKER_MODE="${{CZ_ASSET_BROKER_MODE:-local}}"
export CZ_REAM_VK_ALLOW_CPU="${{CZ_REAM_VK_ALLOW_CPU:-1}}"
export XDG_SESSION_TYPE=wayland
export QT_QPA_PLATFORM="${{QT_QPA_PLATFORM:-wayland;xcb}}"
exec {real_bin} "$@"
''', mode='0755')
    session_cmd = '/usr/local/bin/cuarzo-session'

    write_chroot('/etc/greetd/config.toml', f'''[terminal]
vt = 7

[default_session]
command = "/usr/bin/tuigreet --time --asterisks --cmd {session_cmd}"
user = "greeter"
''')
    write_chroot('/etc/greetd/config-live.toml', f'''[terminal]
vt = 7

[initial_session]
command = "{session_cmd}"
user = "liveuser"

[default_session]
command = "/usr/bin/tuigreet --time --asterisks --cmd {session_cmd}"
user = "greeter"
''')
    write_chroot('/etc/systemd/system-generators/cuarzo-live-autologin', f'''#!/bin/sh
grep -q 'boot=live' /proc/cmdline 2>/dev/null || exit 0
id liveuser >/dev/null 2>&1 || exit 0
[ -f /etc/sudoers.d/liveuser ] || exit 0
d=/run/systemd/system/greetd.service.d
mkdir -p "$d"
cat > "$d/zz-live-autologin.conf" <<'CONF'
[Unit]
Conflicts=getty@tty7.service
After=systemd-user-sessions.service getty@tty7.service

[Service]
ExecStart=
ExecStart={greetd_bin} -c /etc/greetd/config-live.toml
CONF
''', mode='0755')

    crun('systemctl enable greetd NetworkManager')
    crun('systemctl set-default graphical.target')
    os.makedirs(f'{CHROOT}/etc/systemd/system/graphical.target.wants', exist_ok=True)
    lnk = f'{CHROOT}/etc/systemd/system/graphical.target.wants/greetd.service'
    if os.path.lexists(lnk): os.remove(lnk)
    os.symlink('/usr/lib/systemd/system/greetd.service', lnk)

    for unit in ('apt-daily.timer', 'apt-daily-upgrade.timer', 'packagekit.service'):
        up = f'{CHROOT}/etc/systemd/system/{unit}'
        if os.path.lexists(up): os.remove(up)
        os.symlink('/dev/null', up)

    write_chroot('/etc/environment.d/90-fcitx5.conf',
                 'GTK_IM_MODULE=fcitx\nQT_IM_MODULE=fcitx\nXMODIFIERS=@im=fcitx\n')

    write_chroot('/etc/systemd/system/cuarzo-cleanup-liveuser.service', '''[Unit]
Description=Remove Live trial user on installed system
After=systemd-user-sessions.service
ConditionPathExists=!/run/live/medium
ConditionPathExists=/etc/sudoers.d/liveuser

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'deluser --remove-home liveuser || userdel -r -f liveuser || true; rm -f /etc/sudoers.d/liveuser /etc/greetd/config-live.toml /etc/systemd/system-generators/cuarzo-live-autologin /etc/systemd/system/cuarzo-memprobe.service /usr/local/libexec/cuarzo-memprobe.sh; systemctl disable cuarzo-cleanup-liveuser.service || true'

[Install]
WantedBy=multi-user.target
''')
    os.makedirs(f'{CHROOT}/etc/systemd/system/multi-user.target.wants', exist_ok=True)
    clnk = f'{CHROOT}/etc/systemd/system/multi-user.target.wants/cuarzo-cleanup-liveuser.service'
    if os.path.lexists(clnk): os.remove(clnk)
    os.symlink('../cuarzo-cleanup-liveuser.service', clnk)

    gdef_p = f'{CHROOT}/etc/default/grub'
    if os.path.exists(gdef_p):
        gl = ['GRUB_CMDLINE_LINUX_DEFAULT="quiet"' if x.startswith('GRUB_CMDLINE_LINUX_DEFAULT=') else x
              for x in open(gdef_p).read().splitlines()]
        write_chroot('/etc/default/grub', '\n'.join(gl) + '\n')

    # Clean any live-config / stale getty autologin drop-ins (prevents getpwnam(user) restart loop)
    run(f'sudo rm -rf {CHROOT}/etc/systemd/system/getty@*.service.d '
        f'{CHROOT}/etc/systemd/system/serial-getty@*.service.d '
        f'{CHROOT}/run/systemd/system/getty@*.service.d', check=False)

    # ZRAM compressed RAM swap config (for 4GB real hardware OOM protection)
    write_chroot('/etc/systemd/zram-generator.conf', '''[zram0]
zram-size = min(ram / 2, 2048)
compression-algorithm = lz4
swap-priority = 100
''')
    write_chroot('/etc/sysctl.d/99-cuarzo-zram.conf', 'vm.swappiness = 180\nvm.page-cluster = 0\n')

    write_chroot('/usr/local/libexec/cuarzo-memprobe.sh', r'''#!/bin/sh
sleep 50
{
  echo "=== CUARZO_MEM_REPORT_BEGIN ==="
  date -u
  free -m
  echo "--- swaps (zram) ---"
  cat /proc/swaps
  echo "--- top 25 RSS (MB) ---"
  ps -eo rss,comm --sort=-rss | head -n 26 | awk 'NR==1{print; next}{printf "%.1f MB  %s\n", $1/1024, $2}'
  echo "--- Cuarzo family RSS total ---"
  ps -eo rss,comm | awk '/cz-|crystals/ {s+=$1} END {printf "Cuarzo cz-* RSS sum: %.1f MB\n", s/1024}'
  echo "--- failed system units ---"
  systemctl --failed --no-pager
  echo "--- failed user units ---"
  sudo -u liveuser XDG_RUNTIME_DIR=/run/user/$(id -u liveuser) systemctl --user --no-pager --failed
  echo "--- key services ---"
  systemctl is-active upower.service NetworkManager.service
  pgrep -a crystals
  ls -la /dev/dri
  echo "=== CUARZO_MEM_REPORT_END ==="
} > /dev/ttyS0 2>&1

# Launch real Cuarzo / desktop apps on the Wayland compositor to verify client windows
VOY="$(command -v cz-voyager || command -v voyager || true)"
if [ -n "$VOY" ]; then
  sudo -u liveuser env XDG_RUNTIME_DIR=/run/user/$(id -u liveuser) WAYLAND_DISPLAY=louvre QT_QPA_PLATFORM=wayland \
    setsid "$VOY" </dev/null >/tmp/voyager-win.log 2>&1 &
  echo "Launched browser: $VOY" > /dev/ttyS0
else
  echo "Voyager binary not found!" > /dev/ttyS0
fi
sleep 8
sudo -u liveuser env XDG_RUNTIME_DIR=/run/user/$(id -u liveuser) WAYLAND_DISPLAY=louvre \
  setsid /usr/bin/foot /usr/bin/btop </dev/null >/tmp/foot-win.log 2>&1 &
echo "Launched terminal window with btop" > /dev/ttyS0
sleep 20
{
  echo "=== APP_WINDOW_LOGS_BEGIN ==="
  echo "--- voyager log ---"
  tail -n 15 /tmp/voyager-win.log 2>/dev/null || true
  echo "--- foot log ---"
  tail -n 15 /tmp/foot-win.log 2>/dev/null || true
  echo "--- window procs ---"
  pgrep -a foot
  pgrep -a btop
  pgrep -a voyager
  echo "=== APP_WINDOW_LOGS_END ==="
} > /dev/ttyS0 2>&1
''', mode='0755')

    write_chroot('/etc/systemd/system/cuarzo-memprobe.service', '''[Unit]
Description=Cuarzo Live memory usage probe (diagnostic)
ConditionPathExists=/run/live/medium
After=basic.target

[Service]
Type=simple
KillMode=process
ExecStart=/usr/local/libexec/cuarzo-memprobe.sh

[Install]
WantedBy=multi-user.target
''')
    mlk = f'{CHROOT}/etc/systemd/system/multi-user.target.wants/cuarzo-memprobe.service'
    run(f'sudo mkdir -p {os.path.dirname(mlk)}')
    if os.path.lexists(mlk): os.remove(mlk)
    run(f'sudo ln -s ../cuarzo-memprobe.service {mlk}')

    write_chroot('/home/liveuser/Desktop/Install-Cuarzo-OS.desktop', '''[Desktop Entry]
Type=Application
Name=Install Cuarzo Clean OS
Name[zh_CN]=安装 Cuarzo Clean OS
Name[en_US]=Install Cuarzo Clean OS
Comment=Install to hard disk via Calamares
Exec=sh -c "sudo -E /usr/bin/calamares"
Icon=calamares
Terminal=false
Categories=System;Settings;
StartupNotify=true
''', mode='0755')
    run(f'sudo chown -R 1000:1000 {CHROOT}/home/liveuser')
    run(f'sudo chmod 0755 {CHROOT}/home/liveuser/Desktop')

    crun('apt-get clean || true')
    run(f'sudo rm -f {CHROOT}/usr/sbin/policy-rc.d')
    run(f'sudo truncate -s 0 {CHROOT}/etc/machine-id')
    run(f'sudo bash -c "rm -rf {CHROOT}/var/lib/apt/lists/*Packages* {CHROOT}/var/lib/apt/lists/*InRelease 2>/dev/null || true; find {CHROOT}/tmp -mindepth 1 -maxdepth 1 -exec rm -rf {{}} + 2>/dev/null || true"', check=False)

    unmount_chroot()
    mnt_after = [l.split()[4] for l in open('/proc/self/mountinfo').read().splitlines() if CHROOT in l.split()[4]]
    assert not mnt_after, f'Mounts still present: {mnt_after}'

    du_rootfs = out(f'sudo du -sh {CHROOT}').split()[0]
    audit_lines = [
        'Cuarzo Clean OS 0.1 - Build & Purity Audit Report',
        '=================================================',
        f'Kernel: {krel} (vanilla mainline 7.4 from kernel.org, defconfig + laptop hardware whitelist)',
        f'Total packages in rootfs: {len(plist)}',
        f'Architectures: {sorted(arches)}',
        f'GNOME packages: {len(gnome_shell_pkgs)} (0 confirmed)',
        f'Forbidden duplicate apps: {bad} (0 confirmed)',
        f'Installed size of rootfs: {du_rootfs}',
        '',
        'Cuarzo native apps: desk(files/archive), retina(images/pdf), settings, voyager(browser), firmament(top bar),',
        'shelf(dock), launchpad, gazette(notifications), crystals(compositor), doorman(lock).',
        'Base fallbacks (only missing in Cuarzo): foot(terminal), mousepad(text editor), xfce4-taskmanager(GUI task mgr), btop(CLI).',
        '',
        'Installed packages:',
    ] + sorted(f'{p[0]} ({p[1]}) {p[2]}' for p in plist)
    open(f'{OUT}/FINAL_AUDIT.txt', 'w').write('\n'.join(audit_lines) + '\n')

    # ---------------- Stage 5: Pack squashfs + BIOS/UEFI hybrid ISO ----------------
    log('=== Stage 5: Pack squashfs and GRUB hybrid ISO ===')
    run(f'sudo rm -rf {ISOROOT} && sudo mkdir -p {ISOROOT}/live {ISOROOT}/boot/grub/fonts {ISOROOT}/.disk')
    run(['sudo', 'cp', f'{CHROOT}/boot/vmlinuz-{krel}', f'{ISOROOT}/live/vmlinuz'])
    run(['sudo', 'cp', f'{CHROOT}/boot/initrd.img-{krel}', f'{ISOROOT}/live/initrd.img'])
    open('/tmp/cb_info', 'w').write('Cuarzo Clean OS 0.1 (Linux 7.4 + Cuarzo Desktop)\n')
    run(['sudo', 'cp', '/tmp/cb_info', f'{ISOROOT}/.disk/info'])
    open('/tmp/filesystem.packages', 'w').write(crun('dpkg-query -W'))
    run(['sudo', 'cp', '/tmp/filesystem.packages', f'{ISOROOT}/live/filesystem.packages'])
    szb = out(f'sudo du -sb {CHROOT}').split()[0]
    open('/tmp/filesystem.size', 'w').write(szb + '\n')
    run(['sudo', 'cp', '/tmp/filesystem.size', f'{ISOROOT}/live/filesystem.size'])

    kcfg_txt = open(cfg_src).read()
    if 'CONFIG_SQUASHFS_ZSTD=y' in kcfg_txt:
        sq_comp = ['-comp', 'zstd', '-Xcompression-level', '15']
    elif 'CONFIG_SQUASHFS_XZ=y' in kcfg_txt:
        sq_comp = ['-comp', 'xz']
    else:
        assert 'CONFIG_SQUASHFS_ZLIB=y' in kcfg_txt, 'No matching squashfs compressor in kernel config'
        sq_comp = ['-comp', 'gzip']
    log(f'Using squashfs compression flags matching kernel config: {sq_comp}')
    run(['sudo', 'mksquashfs', CHROOT, f'{ISOROOT}/live/filesystem.squashfs'] + sq_comp +
        ['-b', '131072', '-processors', '4', '-noappend'], timeout=1800)
    log(f'Squashfs size: {os.path.getsize(ISOROOT+"/live/filesystem.squashfs")/1024/1024:.1f} MB')
    if os.path.exists('/usr/share/grub/unicode.pf2'):
        run(f'sudo cp /usr/share/grub/unicode.pf2 {ISOROOT}/boot/grub/fonts/unicode.pf2')

    grub_cfg = '''set timeout=5
set default=0
set gfxmode=auto
set gfxpayload=keep
if [ -f $prefix/fonts/unicode.pf2 ]; then
    loadfont $prefix/fonts/unicode.pf2
fi
if terminal_output gfxterm; then true; else terminal_output console; fi

menuentry "Cuarzo Clean OS - Live Try Desktop" {
    linux /live/vmlinuz boot=live components username=liveuser noautologin locales=zh_CN.UTF-8 keyboard-layouts=us console=tty0 console=ttyS0
    initrd /live/initrd.img
}

menuentry "Cuarzo Clean OS - Safe Graphics (nomodeset)" {
    linux /live/vmlinuz boot=live components username=liveuser noautologin nomodeset locales=zh_CN.UTF-8 keyboard-layouts=us console=tty0 console=ttyS0
    initrd /live/initrd.img
}
'''
    open('/tmp/grub.cfg', 'w').write(grub_cfg)
    run(['sudo', 'cp', '/tmp/grub.cfg', f'{ISOROOT}/boot/grub/grub.cfg'])
    iso_path = f'{OUT}/Cuarzo-Clean-OS-0.1-amd64.iso'
    if os.path.exists(iso_path): os.remove(iso_path)
    run(f'sudo grub-mkrescue -o {iso_path} {ISOROOT} -volid CUARZO_OS_0_1', timeout=900)
    log('El Torito boot records:\n' + out(f'xorriso -indev {iso_path} -report_el_torito plain 2>/dev/null || true'))
    run(f'sudo chown $(id -u):$(id -g) {iso_path} || true', check=False)
    os.chmod(iso_path, 0o644)
    iso_sz = os.path.getsize(iso_path)
    log(f'ISO created: {iso_sz/1024/1024:.1f} MB')
    assert iso_sz < 2 * 1024**3, 'ISO exceeds GitHub 2GB asset limit!'

    h = hashlib.sha256()
    with open(iso_path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''): h.update(chunk)
    open(f'{OUT}/SHA256SUMS.txt', 'w').write(f'{h.hexdigest()}  Cuarzo-Clean-OS-0.1-amd64.iso\n')
    with open(f'{OUT}/FINAL_AUDIT.txt', 'a') as fa:
        fa.write(f'\nISO size: {iso_sz} bytes ({iso_sz/1024/1024:.1f} MiB)\nSHA256: {h.hexdigest()}\n')

    # ---------------- Stage 6: QEMU real boot + screenshots + memory report ----------------
    log('=== Stage 6: QEMU boot verification with screenshots ===')
    shot_dir = f'{OUT}/qemu_shots'
    os.makedirs(shot_dir, exist_ok=True)
    serial_log = f'{BASE}/qemu_serial.log'
    open(serial_log, 'w').close()
    mon_sock = '/tmp/qemu_mon.sock'
    if os.path.exists(mon_sock): os.remove(mon_sock)

    accel = 'kvm:tcg' if os.path.exists('/dev/kvm') else 'tcg'
    import glob
    ovmf_codes = sorted(glob.glob('/usr/share/OVMF/OVMF_CODE*.fd')) or sorted(glob.glob('/usr/share/ovmf/OVMF*.fd'))
    uefi_arg = ''
    if ovmf_codes:
        code_src = ovmf_codes[0]
        var_candidates = [code_src.replace('_CODE', '_VARS'), '/usr/share/OVMF/OVMF_VARS_4M.fd', '/usr/share/OVMF/OVMF_VARS.fd']
        var_src = next((p for p in var_candidates if os.path.exists(p)), None)
        if var_src:
            shutil.copy2(code_src, '/tmp/ovmf_code.fd')
            shutil.copy2(var_src, '/tmp/ovmf_vars.fd')
            uefi_arg = '-drive if=pflash,format=raw,unit=0,file=/tmp/ovmf_code.fd,readonly=on -drive if=pflash,format=raw,unit=1,file=/tmp/ovmf_vars.fd'
            log(f'Using UEFI (OVMF) dual-pflash: {code_src} + {var_src}')
    else:
        log('OVMF not found, falling back to BIOS boot')
    base_q = (f'sudo qemu-system-x86_64 -machine pc,accel={accel} -cpu max -smp 4 -m 3072 '
              f'{uefi_arg} -cdrom {iso_path} -boot order=d')
    tail_q = f'-serial file:{serial_log} -monitor unix:{mon_sock},server,nowait -no-reboot'

    qp = None
    def launch_q(extra):
        global qp
        if os.path.exists(mon_sock): os.remove(mon_sock)
        open(serial_log, 'w').close()
        qc = f'{base_q} {extra} {tail_q}'
        log('Starting QEMU: ' + qc)
        qp = subprocess.Popen(qc, shell=True, start_new_session=True)
        time.sleep(6)
        return qp.poll() is None and os.path.exists(mon_sock)

    if not launch_q('-vga none -device virtio-vga-gl -display egl-headless'):
        log('virtio-vga-gl egl-headless failed to stay up, falling back to -vga virtio')
        try:
            os.killpg(os.getpgid(qp.pid), signal.SIGTERM)
        except Exception:
            pass
        time.sleep(1)
        launch_q('-vga virtio -display none')

    from PIL import Image
    def hmp(cmd):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5)
            s.connect(mon_sock)
            time.sleep(0.15)
            try: s.recv(4096)
            except Exception: pass
            s.sendall((cmd + '\n').encode())
            time.sleep(0.4)
            try: s.recv(4096)
            except Exception: pass
            s.close()
        except Exception as e:
            log(f'HMP error {cmd}: {e}')

    for i in range(1, 21):
        time.sleep(15)
        ppm = f'{shot_dir}/frame_{i:02d}.ppm'
        png = f'{shot_dir}/frame_{i:02d}.png'
        hmp(f'screendump {ppm}')
        time.sleep(0.5)
        if os.path.exists(ppm) and os.path.getsize(ppm) > 1000:
            try:
                im = Image.open(ppm)
                im.save(png)
                os.remove(ppm)
                sm = im.convert('L').resize((64, 36))
                nb = sum(1 for v in sm.getdata() if v > 20)
                log(f'QEMU frame {i:02d} ({i*15}s): size={im.size}, nonblack={nb}/2304')
            except Exception as e:
                log(f'PIL err: {e}')
        if i in (4, 8, 12, 16, 20):
            tail = open(serial_log, errors='ignore').read()[-1800:]
            log(f'Serial tail @{i*15}s:\n' + tail)

    hmp('quit')
    time.sleep(2)
    try:
        os.killpg(os.getpgid(qp.pid), signal.SIGTERM)
    except Exception:
        pass
    stxt = open(serial_log, errors='ignore').read()
    open(f'{OUT}/qemu_serial_tail.txt', 'w').write(stxt[-200000:])
    log('All stages complete! ISO and screenshots ready.')
except Exception as e:
    import traceback
    log(f'FATAL ERROR: {e}')
    traceback.print_exc()
    sys.exit(1)
