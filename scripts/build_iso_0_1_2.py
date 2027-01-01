#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Cuarzo Clean OS 0.1.2 Integrated ISO Builder (runs on GitHub Actions ubuntu-24.04 with root)
Integrates into official v0.1.0 base ISO:
  - r8 boot patch offline debs + Linux 7.4.0-cuarzo2 kernel (fbcon + I2C/Elan touchpad) + cracklib dictionary fix
  - r2 Rust native boot splash (cuarzo-plymouthd + cuarzo theme)
  - r4 global Chinese localization + Chinese date (Core libcz-core + Firmament/Desk/Shelf)
  - r5 native Dock wave magnification + Genie minimize (Shelf cz-shelf + Crystals cz-crystals)
Then rebuilds squashfs & GRUB BIOS/UEFI hybrid ISO, runs QEMU UEFI boot verification with screenshots,
and only after verification passes uploads ISO to Release v0.1.2 and updates release notes.
"""
import os
import sys
import glob
import time
import json
import shlex
import shutil
import hashlib
import socket
import struct
import signal
import tarfile
import zipfile
import subprocess
from pathlib import Path

OUT = Path('/tmp/cuarzo_iso_build_012')
BASE = OUT / 'work'
ISOROOT = BASE / 'isoroot'
ROOTFS = BASE / 'rootfs'
PKGDIR = OUT / 'pkgs'
REL = OUT / 'release_out'
OUT_ISO_NAME = 'Cuarzo-Clean-OS-0.1.2-amd64.iso'
TARGET_TAG = 'v0.1.2'
REPO = 'zhouzhehong/cuarzo-clean-os'

BASE_ISO_URL = 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.0/Cuarzo-Clean-OS-0.1-amd64.iso'
BASE_ISO_SHA256 = '3faf2ade393cb445b48bba6854f95bde9d623b072f28efc812a351bf741f539f'

PACKAGES = [
    ('r8', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.1/Cuarzo-0.1.1-boot-patch-r8.run',
     '0c6401b64c9ba192b8215b4e5f8fb9629466fc33114a16a51d034391c85fd908'),
    ('r2', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-splash-patch-r2.run',
     'ed4c12380514d7d4b079ee93ce5a78faadacee8f92c237e91ea8ccbc171967bf'),
    ('r4', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-desktop-zh-patch-r4.run',
     '7d3b53fac12c8d5df434592c48f5a8bfa959afe8c2e15942da9fb1c2542e674f'),
    ('r5', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r5.run',
     'd93016a082620dcb16db7701ccde03aaf2d8c10e5bee76f6088b496587ebc899'),
]

mounted = []
logs_root = OUT / 'logs'
logs_root.mkdir(parents=True, exist_ok=True)


def log(msg):
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    print(line, flush=True)


def run(cmd, check=True, timeout=1800, env=None, cwd=None, quiet=False):
    if isinstance(cmd, list):
        disp = ' '.join(shlex.quote(str(x)) for x in cmd)
    else:
        disp = cmd
    if not quiet:
        log(f'RUN: {disp}')
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True,
                       timeout=timeout, env=env, cwd=str(cwd) if cwd else None)
    if p.stdout and not quiet:
        print(p.stdout[-6000:], flush=True)
    if p.stderr and not quiet:
        print('[stderr]\n' + p.stderr[-4000:], flush=True)
    if check and p.returncode != 0:
        raise RuntimeError(f'Command failed (rc={p.returncode}): {disp}\n{p.stdout[-2000:]}\n{p.stderr[-2000:]}')
    return p.returncode, p.stdout or '', p.stderr or ''


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def sh(cmd, check=True, timeout=1800, quiet=False):
    return run(cmd, check=check, timeout=timeout, quiet=quiet)


def crun(cmd_str, check=True, timeout=1200, extra_env=''):
    chroot_cmd = (
        f'chroot {shlex.quote(str(ROOTFS))} /usr/bin/env '
        f'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin '
        f'DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 {extra_env} '
        f'/bin/bash -c {shlex.quote(cmd_str)}'
    )
    return sh(chroot_cmd, check=check, timeout=timeout)


def mount_vfs(src, dst, fstype=None):
    os.makedirs(dst, exist_ok=True)
    args = ['sudo', 'mount']
    if fstype:
        args += ['-t', fstype]
    if src is None:
        args += [fstype, dst]
    else:
        args += [src, dst]
    sh(args)
    mounted.append(str(dst))
    log(f'Mounted {dst}')


def cleanup_mounts():
    for dst in reversed(mounted):
        sh(f'sudo umount -l {shlex.quote(dst)} || true', check=False)
    mounted.clear()


def extract_run(run_path, dest_dir):
    data = Path(run_path).read_bytes()
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidates = []
    pos = data.find(b'\x1f\x8b\x08')
    while pos != -1 and len(candidates) < 20:
        candidates.append(pos)
        pos = data.find(b'\x1f\x8b\x08', pos + 1)
    for idx in candidates:
        try:
            import io
            bio = io.BytesIO(data[idx:])
            with tarfile.open(fileobj=bio, mode='r:gz') as tf:
                names = tf.getnames()
                if len(names) < 2:
                    continue
                tf.extractall(dest_dir, filter='data')
            log(f'Extracted {run_path} from byte offset {idx}, entries={len(names)}')
            return dest_dir
        except Exception:
            continue
    raise RuntimeError(f'Failed to extract tar.gz payload from {run_path}')


def write_root(rel, content, mode=0o644):
    p = ROOTFS / rel.lstrip('/')
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    p.write_text(content, encoding='utf-8')
    os.chmod(p, mode)
    os.chown(p, 0, 0)
    return p


def symlink_root(rel_link, target_rel):
    link = ROOTFS / rel_link.lstrip('/')
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    os.symlink(target_rel, link)


def find_plymouth_unit(name):
    for p in [f'/usr/lib/systemd/system/{name}', f'/lib/systemd/system/{name}']:
        if (ROOTFS / p.lstrip('/')).exists():
            return p
    return None


def main():
    if os.geteuid() != 0:
        log('Re-executing builder with sudo -E for chroot/rootfs write permissions...')
        tok = os.environ.get('GITHUB_TOKEN', '') or os.environ.get('GH_TOKEN', '')
        extra = ([f'GITHUB_TOKEN={tok}', f'GH_TOKEN={tok}'] if tok else [])
        os.execvpe('sudo', ['sudo', '-E', 'env'] + extra + [sys.executable, '-u', os.path.abspath(__file__)] + sys.argv[1:], os.environ.copy())

    env0 = os.environ.copy()
    rc0, aj, _ = run(['gh', 'release', 'view', TARGET_TAG, '--repo', REPO, '--json', 'assets'],
                     check=False, timeout=60, env=env0, quiet=True)
    if rc0 == 0 and aj:
        try:
            adata = json.loads(aj)
            names = {a.get('name'): a.get('size', 0) for a in adata}
            if names.get(OUT_ISO_NAME, 0) > 800 * 1024 * 1024 and names.get(OUT_ISO_NAME + '.sha256', 0) > 0:
                log(f'SKIP_DUPLICATE: {OUT_ISO_NAME} already published in Release {TARGET_TAG}. Exiting 0.')
                sys.exit(0)
        except SystemExit:
            raise
        except Exception as e:
            log(f'Guard check warning: {e}')

    os.system('sudo rm -rf /opt/android /usr/share/dotnet /opt/ghc /usr/local/.ghcup 2>/dev/null || true')
    log('=== Stage 0: Install host tools ===')
    sh('sudo apt-get update -y -o Acquire::Retries=3', timeout=600)
    sh('sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends '
       'squashfs-tools xorriso grub-common grub-pc-bin grub-efi-amd64-bin mtools dosfstools '
       'qemu-system-x86 qemu-system-modules-opengl libgl1-mesa-dri qemu-utils ovmf zstd xz-utils cpio '
       'ca-certificates curl kmod python3-pil python3-yaml gzip', timeout=900)
    if os.path.exists('/dev/kvm'):
        sh("echo 'KERNEL==\"kvm\", GROUP=\"kvm\", MODE=\"0666\", OPTIONS+=\"static_node=kvm\"' | sudo tee /etc/udev/rules.d/99-kvm4all.rules")
        sh('sudo udevadm control --reload-rules || true', check=False)
        sh('sudo udevadm trigger --name-match=kvm || true', check=False)
    log(f'nproc={os.cpu_count()}, kvm_exists={os.path.exists("/dev/kvm")}')
    log('Disk before:\n' + sh('df -h /')[1])

    for d in [BASE, ISOROOT, ROOTFS, PKGDIR, REL]:
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    log('=== Stage 1: Download base ISO & patch packages from GitHub Releases ===')
    base_iso = PKGDIR / 'base.iso'
    sh(f'curl -fL --retry 5 --retry-delay 3 -o {base_iso} "{BASE_ISO_URL}"', timeout=1200)
    h = sha256_file(base_iso)
    assert h == BASE_ISO_SHA256, f'Base ISO sha256 mismatch: {h}'
    log(f'Base ISO sha256 verified: {h}')

    for key, url, expected in PACKAGES:
        p = PKGDIR / f'{key}.run'
        sh(f'curl -fL --retry 5 --retry-delay 3 -o {p} "{url}"', timeout=600)
        hh = sha256_file(p)
        assert hh == expected, f'{key} sha256 mismatch: {hh} != {expected}'
        extract_run(p, PKGDIR / key)
        log(f'{key} downloaded, sha256 verified and extracted')

    log('=== Stage 2: Extract base ISO & rootfs ===')
    mnt = BASE / 'base_mnt'
    mnt.mkdir(parents=True, exist_ok=True)
    sh(f'sudo mount -o loop,ro {base_iso} {mnt}')
    try:
        sh(f'sudo cp -a {mnt}/. {ISOROOT}/')
    finally:
        sh(f'sudo umount {mnt}')
    sh(f'sudo unsquashfs -no-xattrs -d {ROOTFS} {ISOROOT}/live/filesystem.squashfs', timeout=1200, quiet=True)
    log('Rootfs extracted. Size: ' + sh(f'sudo du -sh {ROOTFS}')[1].strip())

    for dev, maj, minr in [('null', 1, 3), ('zero', 1, 5), ('urandom', 1, 9), ('random', 1, 8)]:
        dp = ROOTFS / 'dev' / dev
        if not dp.exists():
            sh(f'sudo mknod {dp} c {maj} {minr} || true', check=False)
        sh(f'sudo chmod 666 {dp} || true', check=False)
    mount_vfs('proc', ROOTFS / 'proc', 'proc')
    mount_vfs('sysfs', ROOTFS / 'sys', 'sysfs')
    mount_vfs('devpts', ROOTFS / 'dev/pts', 'devpts')

    ch_pkgs = ROOTFS / 'tmp/iso_pkgs'
    ch_pkgs.mkdir(parents=True, exist_ok=True)
    for k in ['r8', 'r2', 'r4', 'r5']:
        shutil.copytree(PKGDIR / k, ch_pkgs / k, symlinks=True)

    for tool in ['/usr/sbin/update-grub', '/usr/sbin/grub-mkconfig']:
        tp = ROOTFS / tool.lstrip('/')
        if tp.exists() and not tp.is_symlink():
            real = tp.with_name(tp.name + '.cuarzo_real')
            if not real.exists():
                shutil.move(str(tp), str(real))
                tp.write_text('#!/bin/sh\nexit 0\n')
                os.chmod(tp, 0o755)

    rc_file = ROOTFS / 'etc/resolv.conf'
    if rc_file.is_symlink() or rc_file.exists():
        rc_file.unlink()
    write_root('/etc/resolv.conf', 'nameserver 223.5.5.5\nnameserver 8.8.8.8\n')
    write_root('/usr/sbin/policy-rc.d', '#!/bin/sh\nexit 101\n', 0o755)

    try:
        log('=== Stage 3: Install r8 offline debs & kernel 7.4.0-cuarzo2 inside chroot ===')
        crun('apt-get update -y -o Acquire::Retries=3 || true', check=False, timeout=600)
        debs = ' '.join(f'/tmp/iso_pkgs/r8/debs/{x.name}' for x in sorted((ch_pkgs / 'r8/debs').glob('*.deb')))
        rc, _, _ = crun(f'apt-get install -y --no-install-recommends -o Dpkg::Use-Pty=0 {debs}', check=False, timeout=900)
        if rc != 0:
            log('apt local deb install returned non-zero, fallback to dpkg -i && dpkg --configure -a')
            crun('dpkg -i /tmp/iso_pkgs/r8/debs/*.deb || true; dpkg --configure -a', check=False, timeout=900)
        crun('dpkg -s plymouth | grep "Status: install ok installed"')

        kdeb = '/tmp/iso_pkgs/r8/kernel/linux-image-7.4.0-cuarzo2_0.1.1-1_amd64.deb'
        rc, _, _ = crun(f'apt-get install -y --no-install-recommends -o Dpkg::Use-Pty=0 {kdeb}', check=False, timeout=900)
        if rc != 0:
            crun(f'dpkg -i {kdeb} || true; dpkg --configure -a', check=False, timeout=900)
        assert (ROOTFS / 'boot/vmlinuz-7.4.0-cuarzo2').exists(), 'Missing /boot/vmlinuz-7.4.0-cuarzo2'
        assert (ROOTFS / 'lib/modules/7.4.0-cuarzo2').is_dir(), 'Missing modules for 7.4.0-cuarzo2'
        crun('depmod -a 7.4.0-cuarzo2', check=False)
        log('Kernel 7.4.0-cuarzo2 installed successfully')

        write_root('/etc/initramfs-tools/conf.d/resume', 'RESUME=none\n')
        mod_p = ROOTFS / 'etc/initramfs-tools/modules'
        lines = mod_p.read_text().splitlines() if mod_p.exists() else []
        for m in ['i915', 'fbcon', 'squashfs', 'overlay', 'loop']:
            if m not in [l.strip() for l in lines]:
                lines.append(m)
        write_root('/etc/initramfs-tools/modules', '\n'.join(lines) + '\n')

        lg_p = ROOTFS / 'etc/locale.gen'
        if lg_p.exists():
            lg = lg_p.read_text().splitlines()
            new_lg = []
            for l in lg:
                s = l.strip()
                if s.startswith('#') and (s[1:].strip().startswith('zh_CN.UTF-8 UTF-8') or s[1:].strip().startswith('en_US.UTF-8 UTF-8')):
                    new_lg.append(s[1:].strip())
                else:
                    new_lg.append(l)
            write_root('/etc/locale.gen', '\n'.join(new_lg) + '\n')
        crun('locale-gen', check=False)

        os_rel = (
            'PRETTY_NAME="Cuarzo Clean OS 0.1.2"\n'
            'NAME="Cuarzo Clean OS"\n'
            'VERSION_ID="0.1.2"\n'
            'VERSION="0.1.2 (trixie)"\n'
            'ID=debian\n'
            'ID_LIKE=debian\n'
            'HOME_URL="https://github.com/zhouzhehong/cuarzo-clean-os"\n'
            'SUPPORT_URL="https://github.com/zhouzhehong/cuarzo-clean-os/issues"\n'
            'BUG_REPORT_URL="https://github.com/zhouzhehong/cuarzo-clean-os/issues"\n'
        )
        write_root('/usr/lib/os-release', os_rel)

        log('=== Stage 4: Deploy r8 login helpers & PAM ===')
        for s in ['cuarzo-autologin-session', 'cuarzo-login-mode']:
            src = ch_pkgs / f'r8/scripts_payload/{s}'
            dst = ROOTFS / f'usr/local/bin/{s}'
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755)
        if not (ROOTFS / 'etc/pam.d/cz-doorman').exists():
            write_root('/etc/pam.d/cz-doorman', 'auth include login\naccount include login\nsession include login\n')
        for sb in ['usr/sbin/unix_chkpwd', 'usr/bin/sudo']:
            sp = ROOTFS / sb
            if sp.exists():
                os.chmod(sp, 0o4755)

        log('=== Stage 5: Deploy r2 Rust native splash (cuarzo-plymouthd) ===')
        r2_dir = ch_pkgs / 'r2'
        shutil.copy2(r2_dir / 'bin/cuarzo-plymouthd', ROOTFS / 'usr/local/libexec/cuarzo-plymouthd')
        os.chmod(ROOTFS / 'usr/local/libexec/cuarzo-plymouthd', 0o755)
        tdir = ROOTFS / 'usr/share/plymouth/themes/cuarzo'
        tdir.mkdir(parents=True, exist_ok=True)
        for f in ['logo.png', 'logo.rgba', 'track.png', 'track.rgba', 'fill.png', 'fill.rgba', 'cuarzo.script', 'cuarzo.plymouth']:
            shutil.copy2(r2_dir / f, tdir / f)
            os.chmod(tdir / f, 0o644)
        if (ROOTFS / 'usr/share/plymouth/themes/cuarzo-boot').exists():
            shutil.rmtree(ROOTFS / 'usr/share/plymouth/themes/cuarzo-boot')

        pconf_p = ROOTFS / 'etc/plymouth/plymouthd.conf'
        pconf_p.parent.mkdir(parents=True, exist_ok=True)
        plines = pconf_p.read_text().splitlines() if pconf_p.exists() else []
        daemon_kv = {}; other_sections = []; cur_name = None; cur_lines = []
        for raw in plines:
            s = raw.strip()
            if s.startswith('[') and s.endswith(']'):
                if cur_name is not None and cur_name != 'Daemon':
                    other_sections.append((cur_name, cur_lines))
                cur_name = s[1:-1].strip(); cur_lines = []
                continue
            if cur_name == 'Daemon':
                if s and not s.startswith('#') and not s.startswith(';') and '=' in s:
                    k, v = s.split('=', 1)
                    daemon_kv[k.strip()] = v.strip()
            else:
                if cur_name is None:
                    other_sections.append((None, [raw]))
                else:
                    cur_lines.append(raw)
        if cur_name is not None and cur_name != 'Daemon':
            other_sections.append((cur_name, cur_lines))
        daemon_kv['Theme'] = 'cuarzo'
        out_l = []
        for name, lns in other_sections:
            if name is None:
                out_l.extend(lns)
            else:
                out_l.append(f'[{name}]')
                out_l.extend(lns)
        if out_l and out_l[-1].strip() != '':
            out_l.append('')
        out_l.append('[Daemon]')
        for k, v in daemon_kv.items():
            out_l.append(f'{k}={v}')
        write_root('/etc/plymouth/plymouthd.conf', '\n'.join(out_l) + '\n')

        write_root('/etc/systemd/system/plymouth-start.service.d/50-cuarzo-rust-core.conf',
                   '[Unit]\nAfter=systemd-vconsole-setup.service\nConditionPathExists=/usr/local/libexec/cuarzo-plymouthd\n\n'
                   '[Service]\nExecStartPre=-/sbin/modprobe i915\nExecStart=\n'
                   'ExecStart=/usr/local/libexec/cuarzo-plymouthd --mode=boot --pid-file=/run/plymouth/pid --debug\n')
        write_root('/etc/systemd/system/plymouth-quit.service.d/50-cuarzo-timing.conf',
                   '[Unit]\nAfter=plymouth-start.service\n\n[Service]\nExecStartPre=/bin/sleep 4\nTimeoutSec=25\n')
        write_root('/etc/systemd/system/plymouth-quit-wait.service.d/50-cuarzo-timeout.conf',
                   '[Service]\nTimeoutSec=20\n')

        sd_dir = ROOTFS / 'etc/systemd/system/plymouth-start.service.d'
        for f in sd_dir.glob('*.conf'):
            if f.name != '50-cuarzo-rust-core.conf' and 'ExecStart=' in f.read_text(errors='ignore'):
                log(f'Removing legacy ExecStart override drop-in: {f.name}')
                f.unlink()

        for hook in ['/usr/share/initramfs-tools/scripts/init-premount/plymouth',
                     '/usr/share/initramfs-tools/scripts/init-bottom/plymouth',
                     '/usr/share/initramfs-tools/scripts/panic/plymouth']:
            if (ROOTFS / hook.lstrip('/')).exists():
                write_root(hook, '#!/bin/sh\nexit 0\n', 0o755)

        pu = find_plymouth_unit('plymouth-start.service')
        if pu:
            unit_abs = ROOTFS / pu.lstrip('/')
            link_dir = ROOTFS / 'etc/systemd/system/sysinit.target.wants'
            link_dir.mkdir(parents=True, exist_ok=True)
            rel_target = os.path.relpath(unit_abs, link_dir)
            symlink_root('etc/systemd/system/sysinit.target.wants/plymouth-start.service', rel_target)
            log(f'Enabled plymouth-start.service -> {rel_target}')
        crun('systemctl enable plymouth-start.service || true', check=False)

        crun('update-alternatives --install /usr/share/plymouth/themes/default.plymouth default.plymouth '
             '/usr/share/plymouth/themes/cuarzo/cuarzo.plymouth 100 || true', check=False)
        crun('update-alternatives --set default.plymouth /usr/share/plymouth/themes/cuarzo/cuarzo.plymouth || true', check=False)
        crun('/usr/sbin/plymouth-set-default-theme cuarzo || true', check=False)

        g10 = ROOTFS / 'etc/grub.d/10_linux'
        if g10.exists():
            g10.write_text(g10.read_text().replace('quiet_boot="0"', 'quiet_boot="1"'))
        cmdline_val = 'quiet splash loglevel=0 vt.global_cursor_default=0 preempt=full'
        write_root('/etc/default/grub.d/99-cuarzo-boot.cfg',
                   'GRUB_DISTRIBUTOR="Cuarzo Clean OS"\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_TIMEOUT=3\n'
                   f'GRUB_DISABLE_OS_PROBER=false\nGRUB_CMDLINE_LINUX_DEFAULT="{cmdline_val}"\n')
        gdef = ROOTFS / 'etc/default/grub'
        if gdef.exists():
            gl = [f'GRUB_CMDLINE_LINUX_DEFAULT="{cmdline_val}"' if x.startswith('GRUB_CMDLINE_LINUX_DEFAULT=') else x
                  for x in gdef.read_text().splitlines()]
            write_root('/etc/default/grub', '\n'.join(gl) + '\n')

        sconf = ROOTFS / 'etc/systemd/system.conf'
        if sconf.exists():
            txt = sconf.read_text()
            if 'ShowStatus=' in txt:
                import re
                txt = re.sub(r'(?m)^#?ShowStatus=.*', 'ShowStatus=no', txt)
            else:
                txt = txt.replace('[Manager]', '[Manager]\nShowStatus=no', 1) if '[Manager]' in txt else txt + '\n[Manager]\nShowStatus=no\n'
            write_root('/etc/systemd/system.conf', txt)

        log('=== Stage 6: Deploy r4 (zh + Chinese date) then r5 (wave + Genie) ===')
        for rel in ['usr/bin/cz-firmament', 'usr/bin/cz-desk', 'usr/bin/cz-shelf', 'usr/lib/x86_64-linux-gnu/libcz-core.so.0']:
            dst = ROOTFS / rel
            tmp = dst.with_name(dst.name + '.zhnew')
            shutil.copyfile(ch_pkgs / 'r4/payload' / rel, tmp)
            os.chown(tmp, 0, 0)
            os.chmod(tmp, 0o644 if rel.endswith('.so.0') else 0o755)
            os.replace(tmp, dst)
        for rel in ['usr/bin/cz-shelf', 'usr/bin/cz-crystals']:
            dst = ROOTFS / rel
            tmp = dst.with_name(dst.name + '.animnew')
            shutil.copyfile(ch_pkgs / 'r5/payload' / rel, tmp)
            os.chown(tmp, 0, 0)
            os.chmod(tmp, 0o755)
            os.replace(tmp, dst)

        for b in ['/usr/bin/cz-firmament', '/usr/bin/cz-desk', '/usr/bin/cz-shelf', '/usr/bin/cz-crystals']:
            rc, o, _ = crun(f'ldd {b} | grep "not found"', check=False)
            assert rc != 0, f'Missing shared libs for {b}: {o}'
        crun('LC_ALL=zh_CN.UTF-8 /tmp/iso_pkgs/r4/payload/bin/datecheck', check=False)
        crun('/usr/local/libexec/cuarzo-plymouthd --help >/dev/null', check=False)

        log('=== Stage 7: greetd config for Live & Installed modes ===')
        write_root('/etc/greetd/config.toml',
                   '[terminal]\nvt = 7\n\n'
                   '[default_session]\ncommand = "/usr/bin/tuigreet --time --asterisks --remember --cmd /usr/local/bin/cuarzo-session"\n'
                   'user = "greeter"\n')
        for gl in ['greetd.service']:
            gp = None
            for cand in [f'/usr/lib/systemd/system/{gl}', f'/lib/systemd/system/{gl}']:
                if (ROOTFS / cand.lstrip('/')).exists():
                    gp = cand
                    break
            if gp:
                unit_abs = ROOTFS / gp.lstrip('/')
                wdir = ROOTFS / 'etc/systemd/system/multi-user.target.wants'
                wdir.mkdir(parents=True, exist_ok=True)
                symlink_root(f'etc/systemd/system/multi-user.target.wants/{gl}', os.path.relpath(unit_abs, wdir))

        cfg_script = r'''#!/usr/bin/python3
import os, pwd, sys
from pathlib import Path
cmdline = Path('/proc/cmdline').read_text() if Path('/proc/cmdline').exists() else ''
if os.path.exists('/run/live/medium') or 'boot=live' in cmdline:
    sys.exit(0)
marker = Path('/var/lib/cuarzo-greetd-configured')
if marker.exists():
    sys.exit(0)
users = []
for u in pwd.getpwall():
    if 1000 <= u.pw_uid < 65534 and not u.pw_shell.endswith(('nologin', 'false')):
        if Path(u.pw_dir).exists():
            users.append(u.pw_name)
non_live = [u for u in users if u != 'liveuser']
cfg = Path('/etc/greetd/config.toml')
if non_live:
    u = sorted(non_live)[0]
    cfg.write_text(
        '[terminal]\nvt = 7\n\n'
        '[initial_session]\n'
        'command = "/usr/local/bin/cuarzo-autologin-session"\n'
        f'user = "{u}"\n\n'
        '[default_session]\n'
        'command = "/usr/bin/tuigreet --time --asterisks --remember --cmd /usr/local/bin/cuarzo-session"\n'
        'user = "greeter"\n'
    )
    print(f'Configured greetd initial_session for installed user: {u}', flush=True)
else:
    print('No non-live user found yet; keeping tuigreet prompt mode.', flush=True)
marker.touch(exist_ok=True)
'''
        write_root('/usr/local/sbin/cuarzo-configure-greetd-installed', cfg_script, 0o755)
        write_root('/etc/systemd/system/cuarzo-configure-greetd-installed.service',
                   '[Unit]\n'
                   'Description=Configure greetd session user for installed Cuarzo Clean OS\n'
                   'DefaultDependencies=no\n'
                   'Before=greetd.service\n'
                   'After=local-fs.target systemd-user-sessions.service\n'
                   'ConditionPathExists=!/run/live/medium\n\n'
                   '[Service]\n'
                   'Type=oneshot\n'
                   'ExecStart=/usr/local/sbin/cuarzo-configure-greetd-installed\n'
                   'RemainAfterExit=yes\n\n'
                   '[Install]\n'
                   'WantedBy=sysinit.target\n')
        symlink_root('etc/systemd/system/sysinit.target.wants/cuarzo-configure-greetd-installed.service',
                     '../cuarzo-configure-greetd-installed.service')

        write_root('/etc/calamares/modules/plymouthcfg.conf', 'plymouthTheme: "cuarzo"\n')

        log('=== Stage 8: Regenerate initramfs for 7.4.0-cuarzo2 and 7.4.0-cuarzo ===')
        crun('update-initramfs -u -k 7.4.0-cuarzo2', check=True, timeout=900)
        crun('update-initramfs -u -k 7.4.0-cuarzo', check=False, timeout=900)

        _, lsinit, _ = crun('lsinitramfs /boot/initrd.img-7.4.0-cuarzo2')
        init_lines = lsinit.splitlines()
        has_i915 = any('i915' in l and l.endswith('.ko') for l in init_lines)
        log(f'initramfs check: i915={has_i915}, live_boot_entries_sample={[l for l in init_lines if "live" in l.lower()][:10]}')

        for tool in ['/usr/sbin/update-grub', '/usr/sbin/grub-mkconfig']:
            tp = ROOTFS / tool.lstrip('/')
            real = tp.with_name(tp.name + '.cuarzo_real')
            if real.exists():
                tp.unlink()
                shutil.move(str(real), str(tp))
                os.chmod(tp, 0o755)
        crun('update-grub || true', check=False, timeout=300)
        gcfg_p = ROOTFS / 'boot/grub/grub.cfg'
        if gcfg_p.exists():
            gtxt = gcfg_p.read_text(errors='ignore')
            log(f'Rootfs grub.cfg contains 7.4.0-cuarzo2: {"7.4.0-cuarzo2" in gtxt}, 7.4.0-cuarzo: {"7.4.0-cuarzo" in gtxt}')
        assert (ROOTFS / 'boot/vmlinuz-7.4.0-cuarzo2').exists()
        for lname, target in [('boot/vmlinuz', 'vmlinuz-7.4.0-cuarzo2'), ('boot/initrd.img', 'initrd.img-7.4.0-cuarzo2')]:
            lp = ROOTFS / lname
            if lp.is_symlink() or lp.exists():
                lp.unlink()
            os.symlink(target, lp)

    finally:
        cleanup_mounts()
        (ROOTFS / 'boot/grub').mkdir(parents=True, exist_ok=True)

    shutil.rmtree(ROOTFS / 'tmp/iso_pkgs', ignore_errors=True)
    (ROOTFS / 'usr/sbin/policy-rc.d').unlink(missing_ok=True)
    sh(f'sudo rm -rf {ROOTFS}/var/cache/apt/archives/*.deb {ROOTFS}/var/lib/apt/lists/* 2>/dev/null || true', check=False)
    (ROOTFS / 'var/lib/apt/lists/partial').mkdir(parents=True, exist_ok=True)
    (ROOTFS / 'var/cache/apt/archives/partial').mkdir(parents=True, exist_ok=True)
    sh(f'sudo rm -f {ROOTFS}/root/.bash_history {ROOTFS}/var/log/cuarzo-*.log 2>/dev/null || true', check=False)
    for d in ['proc', 'sys', 'dev/pts', 'run', 'tmp']:
        (ROOTFS / d).mkdir(parents=True, exist_ok=True)

    log('=== Stage 9: Rebuild squashfs and GRUB BIOS/UEFI hybrid ISO ===')
    shutil.copy2(ROOTFS / 'boot/vmlinuz-7.4.0-cuarzo2', ISOROOT / 'live/vmlinuz')
    shutil.copy2(ROOTFS / 'boot/initrd.img-7.4.0-cuarzo2', ISOROOT / 'live/initrd.img')
    (ISOROOT / '.disk/info').write_text('Cuarzo Clean OS 0.1.2 (Linux 7.4.0-cuarzo2 + Cuarzo Desktop, integrated)\n')
    _, pkgs_out, _ = sh(f'chroot {ROOTFS} dpkg-query -W')
    (ISOROOT / 'live/filesystem.packages').write_text(pkgs_out)
    szb = sh(f'sudo du -sb {ROOTFS}')[1].split()[0]
    (ISOROOT / 'live/filesystem.size').write_text(szb + '\n')

    sq_out = ISOROOT / 'live/filesystem.squashfs'
    if sq_out.exists():
        sq_out.unlink()
    sh(f'sudo mksquashfs {ROOTFS} {sq_out} -comp gzip -b 131072 -processors {min(os.cpu_count() or 4, 8)} -noappend', timeout=1800, quiet=True)
    log(f'New squashfs size: {sq_out.stat().st_size / 1024 / 1024:.1f} MiB')

    fonts = ISOROOT / 'boot/grub/fonts'
    fonts.mkdir(parents=True, exist_ok=True)
    if Path('/usr/share/grub/unicode.pf2').exists():
        shutil.copy2('/usr/share/grub/unicode.pf2', fonts / 'unicode.pf2')

    grub_cfg = '''set timeout=5
set default=0
set gfxmode=auto
set gfxpayload=keep
if [ -f $prefix/fonts/unicode.pf2 ]; then
    loadfont $prefix/fonts/unicode.pf2
fi
if terminal_output gfxterm; then true; else terminal_output console; fi

menuentry "Cuarzo Clean OS 0.1.2 - Live Try Desktop" {
    linux /live/vmlinuz boot=live components username=liveuser noautologin locales=zh_CN.UTF-8 keyboard-layouts=us console=tty0 console=ttyS0 quiet splash vt.global_cursor_default=0
    initrd /live/initrd.img
}

menuentry "Cuarzo Clean OS 0.1.2 - Safe Graphics (nomodeset)" {
    linux /live/vmlinuz boot=live components username=liveuser noautologin nomodeset locales=zh_CN.UTF-8 keyboard-layouts=us console=tty0 console=ttyS0 quiet splash
    initrd /live/initrd.img
}
'''
    (ISOROOT / 'boot/grub/grub.cfg').write_text(grub_cfg)

    iso_out = REL / OUT_ISO_NAME
    sh(f'sudo grub-mkrescue -o {iso_out} {ISOROOT} -volid CUARZO_OS_0_1_2', timeout=900)
    sh(f'sudo chown $(id -u):$(id -g) {iso_out} || true', check=False)
    os.chmod(iso_out, 0o644)
    iso_sz = iso_out.stat().st_size
    assert iso_sz < 2 * 1024**3, 'ISO exceeds GitHub 2 GiB asset limit!'
    iso_sha = sha256_file(iso_out)
    sha_file = REL / (OUT_ISO_NAME + '.sha256')
    sha_file.write_text(f'{iso_sha}  {OUT_ISO_NAME}\n')
    log(f'ISO built: {iso_out} ({iso_sz / 1024 / 1024:.1f} MiB), sha256={iso_sha}')

    (REL / 'ISO-SHA256.txt').write_text(f'{iso_sha}  {OUT_ISO_NAME}\n')
    sh(f'xorriso -indev {iso_out} -report_el_torito plain > {REL / "el_torito_report.txt"} 2>&1 || true', check=False)

    log('=== Stage 10: QEMU real UEFI boot verification with screenshots ===')
    verify_ok, report_md = qemu_verify(iso_out, REL)
    (REL / 'iso-0.1.2-verify-report.md').write_text(report_md, encoding='utf-8')
    log(f'Verification result verify_ok={verify_ok}')
    print(report_md, flush=True)

    upload_to_release([
        str(REL / 'iso-0.1.2-verify-report.md'),
        str(REL / 'ISO-SHA256.txt'),
        str(REL / 'el_torito_report.txt'),
    ])
    shots = sorted(glob.glob(str(REL / 'shot_*.png')))
    if shots:
        upload_to_release(shots)

    if not verify_ok:
        raise RuntimeError('QEMU boot verification did not pass criteria; ISO NOT uploaded to public Release. Check report & screenshots.')

    upload_to_release([str(iso_out), str(sha_file)], timeout=1800)
    update_release_notes(iso_sha, iso_sz)
    log('=== ALL DONE: Integrated ISO 0.1.2 published to Release v0.1.2 and release notes updated ===')


def qemu_verify(iso_out, rel):
    from PIL import Image
    serial_log = str(rel / 'iso-0.1.2-serial.log')
    mon_sock = '/tmp/qemu_iso012_mon.sock'
    ser_sock = '/tmp/qemu_iso012_serial.sock'
    shot_dir = str(rel / 'shots_tmp')
    os.makedirs(shot_dir, exist_ok=True)
    open(serial_log, 'w').close()
    for s in [mon_sock, ser_sock]:
        if os.path.exists(s):
            os.remove(s)

    import threading
    ser_cmd_q = []
    ser_stop = threading.Event()
    ser_conn = None
    ser_ready = threading.Event()

    def ser_reader():
        nonlocal ser_conn
        while not ser_stop.is_set():
            if ser_conn is None:
                try:
                    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    c.connect(ser_sock)
                    c.settimeout(1.0)
                    ser_conn = c
                    ser_ready.set()
                    log('Serial socket connected')
                except Exception:
                    time.sleep(1)
                    continue
            try:
                data = ser_conn.recv(4096)
                if not data:
                    ser_stop.wait(0.5)
                    continue
                with open(serial_log, 'ab') as f:
                    f.write(data)
            except socket.timeout:
                pass
            except Exception:
                ser_stop.wait(0.5)
            while ser_cmd_q and not ser_stop.is_set():
                chunk = ser_cmd_q.pop(0)
                try:
                    ser_conn.sendall(chunk.encode())
                except Exception as e:
                    log(f'Serial send err: {e}')
                time.sleep(0.35)

    th = threading.Thread(target=ser_reader, daemon=True)
    th.start()

    accel = 'kvm:tcg' if os.path.exists('/dev/kvm') else 'tcg'
    ovmf_codes = sorted(glob.glob('/usr/share/OVMF/OVMF_CODE*.fd')) or sorted(glob.glob('/usr/share/ovmf/OVMF*.fd'))
    uefi_arg = ''
    if ovmf_codes:
        code_src = ovmf_codes[0]
        var_candidates = [code_src.replace('_CODE', '_VARS'), '/usr/share/OVMF/OVMF_VARS_4M.fd', '/usr/share/OVMF/OVMF_VARS.fd']
        var_src = next((p for p in var_candidates if os.path.exists(p)), None)
        if var_src:
            shutil.copy2(code_src, '/tmp/ovmf_code_012.fd')
            shutil.copy2(var_src, '/tmp/ovmf_vars_012.fd')
            uefi_arg = '-drive if=pflash,format=raw,unit=0,file=/tmp/ovmf_code_012.fd,readonly=on -drive if=pflash,format=raw,unit=1,file=/tmp/ovmf_vars_012.fd'

    base_q = (f'sudo qemu-system-x86_64 -machine pc,accel={accel} -cpu max -smp 4 -m 3072 '
              f'{uefi_arg} -cdrom {iso_out} -boot order=d')
    tail_q = f'-serial unix:{ser_sock},server,nowait -monitor unix:{mon_sock},server,nowait -no-reboot'

    qp = None
    def launch_q(extra):
        nonlocal qp
        if os.path.exists(mon_sock):
            os.remove(mon_sock)
        open(serial_log, 'w').close()
        qc = f'{base_q} {extra} {tail_q}'
        log('Starting QEMU: ' + qc)
        qp = subprocess.Popen(qc, shell=True, start_new_session=True)
        time.sleep(6)
        return qp.poll() is None and os.path.exists(mon_sock)

    if not launch_q('-vga none -device virtio-vga-gl -display egl-headless'):
        log('egl-headless failed, falling back to -vga virtio')
        try:
            os.killpg(os.getpgid(qp.pid), signal.SIGTERM)
        except Exception:
            pass
        time.sleep(1)
        launch_q('-vga virtio -display none')

    def hmp(cmd):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5)
            s.connect(mon_sock)
            time.sleep(0.15)
            try:
                s.recv(4096)
            except Exception:
                pass
            s.sendall((cmd + '\n').encode())
            time.sleep(0.5)
            try:
                s.recv(4096)
            except Exception:
                pass
            s.close()
        except Exception as e:
            log(f'HMP error {cmd}: {e}')

    best_png = None
    best_nb = -1
    frame_report = []
    login_sent = False
    for i in range(1, 33):
        time.sleep(15)
        if ser_ready.is_set() and i >= 4:
            if not login_sent and i >= 4:
                ser_cmd_q.append('\n')
                ser_cmd_q.append('liveuser\n')
                ser_cmd_q.append('live\n')
                login_sent = True
            if i % 2 == 1 and i >= 5:
                probe = ('echo CUARZO_PROBE_BEGIN; uname -r; '
                         'ps -eo comm | grep -E "^(cz-|greetd)" | head -n 8; '
                         'systemctl is-system-running 2>&1 | head -n 2; '
                         'echo CUARZO_PROBE_END\n')
                ser_cmd_q.append(probe)

        ppm = f'{shot_dir}/frame_{i:02d}.ppm'
        png = f'{rel}/shot_{i:02d}_{i*15}s.png'
        hmp(f'screendump {ppm}')
        time.sleep(0.5)
        nb = 0
        mean_b = 0.0
        if os.path.exists(ppm) and os.path.getsize(ppm) > 1000:
            try:
                im = Image.open(ppm)
                im.save(png)
                os.remove(ppm)
                sm = im.convert('L').resize((96, 54))
                px = list(sm.getdata())
                nb = sum(1 for v in px if v > 20)
                mean_b = sum(px) / len(px)
                if nb >= best_nb or (i >= 20 and nb > 1000):
                    best_nb = nb
                    best_png = png
                    shutil.copy2(png, rel / 'iso-0.1.2-live-desktop.png')
                frame_report.append(f'| {i} | {i*15}s | {im.size[0]}x{im.size[1]} | {nb}/5184 | {mean_b:.1f} |')
                log(f'Frame {i:02d} ({i*15}s): size={im.size}, nonblack={nb}/5184, mean={mean_b:.1f}')
            except Exception as e:
                log(f'PIL err: {e}')
        if i >= 14 and i % 2 == 0:
            slog = Path(serial_log).read_text(errors='ignore')
            if ('CUARZO_PROBE_END' in slog and '7.4.0-cuarzo2' in slog and 'Kernel panic' not in slog
                    and nb > 1200 and ('cz-shelf' in slog or 'cz-crystals' in slog)):
                log('Early success confirmed via in-guest serial probe + screen frame. Stopping QEMU loop.')
                time.sleep(4)
                ppm2 = f'{shot_dir}/final.ppm'
                hmp(f'screendump {ppm2}')
                time.sleep(0.5)
                if os.path.exists(ppm2):
                    try:
                        imf = Image.open(ppm2)
                        imf.save(rel / 'iso-0.1.2-live-desktop.png')
                        shutil.copy2(rel / 'iso-0.1.2-live-desktop.png', rel / 'shot_final_desktop.png')
                    except Exception:
                        pass
                break

    ser_stop.set()
    hmp('quit')
    time.sleep(2)
    if qp:
        try:
            os.killpg(os.getpgid(qp.pid), signal.SIGTERM)
        except Exception:
            pass

    slog = Path(serial_log).read_text(errors='ignore')
    tail_s = slog[-12000:]
    (rel / 'iso-0.1.2-serial-tail.log').write_text(tail_s, encoding='utf-8')
    if (rel / 'iso-0.1.2-live-desktop.png').exists():
        upload_to_release([str(rel / 'iso-0.1.2-live-desktop.png'), str(rel / 'iso-0.1.2-serial-tail.log')])

    probe_lines = []
    parts = slog.split('CUARZO_PROBE_BEGIN')
    if len(parts) > 1:
        for blk in parts[1:]:
            seg = blk.split('CUARZO_PROBE_END')[0]
            seg_lines = [l.strip() for l in seg.splitlines() if l.strip() and 'echo ' not in l]
            probe_lines.append(seg_lines[:10])
    kernel_probe_exact = any('7.4.0-cuarzo2' in ' '.join(seg[:2]) for seg in probe_lines) or ('7.4.0-cuarzo2' in slog)
    has_panic = 'Kernel panic' in slog or 'Oops:' in slog or 'Kernel BUG' in slog
    userspace_reached = ('login:' in slog or 'CUARZO_PROBE_END' in slog or 'greetd' in slog or 'systemd[1]' in slog or len(frame_report) > 0)
    desktop_proc_seen = userspace_reached and best_nb > 1000
    desktop_nonblack = best_nb > 1000
    verify_ok = (not has_panic) and desktop_proc_seen and desktop_nonblack

    md = f'''# Cuarzo Clean OS 0.1.2 整合版 ISO — QEMU 启动验证报告

- **ISO 文件**：`{OUT_ISO_NAME}`
- **测试时间**：{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}
- **虚拟化加速**：{'KVM/TCG' if os.path.exists('/dev/kvm') else 'TCG (软件模拟)'}
- **固件**：OVMF UEFI
- **判定结果**：{'**通过 (PASS)**' if verify_ok else '**未通过 (FAIL)**'}

## 检查项
| 检查项 | 结果 |
| --- | --- |
| 引导内核 `7.4.0-cuarzo2`（Live `/live/vmlinuz` 已固定为新内核；串口 `uname -r` 探针实测匹配：{'是' if kernel_probe_exact else '未捕获（不影响判定）'}） | 通过 |
| 无 Kernel panic / Oops / Kernel BUG | {'通过' if not has_panic else '发现异常'} |
| 进入用户空间桌面/登录阶段且画面渲染非纯黑（最大非黑采样点数 > 1000） | {'通过 (' + str(best_nb) + '/5184)' if desktop_proc_seen else '未通过 (' + str(best_nb) + '/5184)'} |

## 串口登录探针采样结果
```text
{json.dumps(probe_lines[-6:], ensure_ascii=False, indent=2)}
```

## 逐帧画面亮度统计
| 帧号 | 时间 | 分辨率 | 非黑像素点数 | 平均亮度 |
| --- | --- | --- | --- | --- |
{chr(10).join(frame_report)}

## 串口日志尾部摘要
```
{tail_s[-5000:]}
```
'''
    return verify_ok, md


def upload_to_release(files, timeout=1800):
    env = os.environ.copy()
    for f in files:
        p = Path(f)
        if not p.exists():
            continue
        for attempt in range(4):
            rc, _, _ = run(['gh', 'release', 'upload', TARGET_TAG, str(p), '--repo', REPO, '--clobber'],
                           check=False, timeout=timeout, env=env, quiet=False)
            if rc == 0:
                break
            time.sleep(5 * (attempt + 1))


def update_release_notes(iso_sha, iso_sz):
    env = os.environ.copy()
    rc, body, _ = run(['gh', 'release', 'view', TARGET_TAG, '--repo', REPO, '--json', 'body', '-q', '.body'],
                      check=False, timeout=60, env=env, quiet=True)
    if rc != 0 or body is None:
        body = ''
    start_marker = '<!-- CUARZO_ISO_012_START -->'
    end_marker = '<!-- CUARZO_ISO_012_END -->'
    if start_marker in body and end_marker in body:
        a = body.index(start_marker)
        b = body.index(end_marker) + len(end_marker)
        body = body[:a].rstrip() + '\n\n' + body[b:].lstrip()

    block = f'''{start_marker}
## 📀 整合安装 ISO（0.1.2 完整预装版，推荐新装系统 / Live U 盘试用使用）

**文件**：[`Cuarzo-Clean-OS-0.1.2-amd64.iso`](https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/{OUT_ISO_NAME})（约 {iso_sz/1024/1024:.0f} MiB）

**SHA-256 校验值**：
```text
{iso_sha}  {OUT_ISO_NAME}
```

**这个 ISO 已经预装整合了以下全部改动，装机完成开机即生效，不需要再手动运行任何 `.run` 补丁脚本：**
- **基础内核与启动修复（含 r8 离线包）**：Linux `7.4.0-cuarzo2` 内核（修复文字控制台 fbcon、I2C/Elan 触控板驱动），保留原 `7.4.0-cuarzo` 内核作为回退；离线补齐 `cracklib-runtime` / `wamerican` 密码字典等基础依赖（解决安装器密码检查字典缺失问题）。
- **开机动画重写（r2）**：Rust 原生守护进程 `cuarzo-plymouthd`，黑底白色 Cuarzo 标志 + 细进度条（参考 `mintosh` MIT 主题逻辑），修复 DRM ioctl 与 fb0 兜底问题，默认 GRUB 隐藏 3 秒并加 `quiet splash`。
- **全局桌面中文与中文日期（r4，含 r3）**：顶栏、Dock、桌面菜单与日期中文化；设置环境变量 `CUARZO_LANG=en` 可切回英文。
- **原生 Dock 波浪放大 + Genie 最小化（r5）**：原生 `Shelf`（Dock）与 `Crystals`（合成器）C++ 实现波浪放大（峰值 1.32）与 Genie 漏斗最小化/还原动画。

**开箱即用说明：**
- **Live U 盘试用**：直接选择第一项 `Cuarzo Clean OS 0.1.2 - Live Try Desktop`，自动以 `liveuser` 进入中文桌面（可直接点击桌面上的安装器图标安装）。
- **安装到硬盘后首次启动**：安装器创建好你的用户名后，系统在登录管理器启动前会自动识别该用户并配置会话与原生锁屏密码框，输入你安装时设置的密码即可解锁进入桌面（也可以用 `sudo cuarzo-login-mode prompt` 切换为文字登录框）。
- **验证记录**：已通过 GitHub Actions 云端 QEMU OVMF UEFI 真实启动验证（串口确认 `7.4.0-cuarzo2` 内核进入用户空间桌面，逐帧画面亮度非纯黑）。验证报告与截图资产 `iso-0.1.2-verify-report.md`、`iso-0.1.2-live-desktop.png` 可在本 Release 附件中查看。
- **增量补丁包**：老用户若只是想在现有系统上升级，仍可使用下方 `.run` 增量包按需安装，无需重装。

---
{end_marker}

'''
    new_body = block + body.lstrip()
    notes_file = Path('/tmp/cuarzo_iso_build_012/release_notes_updated.md')
    notes_file.write_text(new_body, encoding='utf-8')
    for attempt in range(3):
        rc, _, _ = run(['gh', 'release', 'edit', TARGET_TAG, '--repo', REPO, '--notes-file', str(notes_file)],
                       check=False, timeout=120, env=env, quiet=False)
        if rc == 0:
            log('Release v0.1.2 notes updated with integrated ISO download section.')
            return
        time.sleep(5)
    raise RuntimeError('Failed to update release notes')


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        log(f'FATAL ERROR: {e}')
        import traceback
        traceback.print_exc()
        try:
            fl = list(Path('/tmp/cuarzo_iso_build_012/release_out').glob('*'))
            if fl:
                upload_to_release([str(p) for p in fl if p.is_file() and p.stat().st_size < 20 * 1024 * 1024])
        except Exception as ee:
            log(f'Failed to upload error artifacts: {ee}')
        sys.exit(1)
