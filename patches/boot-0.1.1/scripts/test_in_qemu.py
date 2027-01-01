#!/usr/bin/env python3
"""Cuarzo 0.1.1 (r2) 补丁包 CI 端到端 QEMU 验证（完全模拟用户真机非 Live 硬盘启动）：

阶段 1：用 ISO 原始 squashfs 构造未打补丁的硬盘系统（用户 kun / 密码 cuarzo，greetd=tuigreet，
        /etc/default/grub 复刻真机实拍中的坏配置：带 resume=UUID=611a81d9-... 且含 quiet preempt=full），
        用 ISO 自带的原始旧内核 vmlinuz-7.4.0-cuarzo 与原始 initrd 在 OVMF UEFI 下启动，
        自动执行本次生成的 .run 补丁包并关机。宿主从虚拟磁盘 ext4 中读取安装退出码与详细日志。

阶段 2：直接从虚拟硬盘 /boot 提取补丁安装器亲手装好的 /boot/vmlinuz-7.4.0-cuarzo2 与
        亲手 update-initramfs 生成的 /boot/initrd.img-7.4.0-cuarzo2，在 OVMF UEFI + virtio-vga-gl 下重启：
        - 抓 Plymouth 黑底白 Logo + 进度条画面截图 (01_boot_logo_plymouth.png)
        - 依据 guest 内部观察日志确认 cz-doorman-lock 进程运行后截锁屏图 (02_lock_screen_cz_doorman.png)
        - 通过 QEMU monitor 模拟键盘输入密码 'cuarzo' + Enter
        - 依据 guest 内部观察日志确认 cz-doorman-lock 进程因验证通过退出（解锁），截桌面图 (03_desktop_after_password.png)

所有截图与报告由 workflow 上传到 Release 与报告分支。
"""
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

TEST_USER = "kun"
TEST_PASS = "cuarzo"
STALE_RESUME_UUID = "611a81d9-6bec-4eb9-91f0-290beb41bf9c"


def run(cmd, check=True, timeout=300, **kwargs):
    print("[CMD]", " ".join(str(c) for c in cmd), flush=True)
    kwargs.setdefault("text", True)
    p = subprocess.run([str(c) for c in cmd], capture_output=True, timeout=timeout, **kwargs)
    if p.stdout:
        print(p.stdout[-3000:], flush=True)
    if p.returncode != 0 and check:
        print(p.stderr[-3000:], file=sys.stderr, flush=True)
        raise RuntimeError(f"命令失败 (rc={p.returncode}): {' '.join(map(str, cmd))}")
    return p


def sudo(cmd, **kwargs):
    return run(["sudo", "-n"] + [str(c) for c in cmd], **kwargs)


def mount_virtual_fs(rootfs):
    for sub, source in [("dev", "/dev"), ("proc", "/proc"), ("sys", "/sys")]:
        dst = Path(rootfs) / sub
        dst.mkdir(parents=True, exist_ok=True)
        subprocess.run(["sudo", "mount", "--bind", source, str(dst)], check=True)


def umount_virtual_fs(rootfs):
    for sub in ["sys", "proc", "dev"]:
        dst = Path(rootfs) / sub
        subprocess.run(["sudo", "umount", "-l", str(dst)], check=False)


def chroot_cmd(rootfs, cmd_str, check=True):
    return sudo(["chroot", rootfs, "/bin/sh", "-c", cmd_str], check=check)


class QemuMonitor:
    def __init__(self, sock_path, timeout_s=60):
        self.sock_path = sock_path
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.settimeout(10)
                self.s.connect(sock_path)
                time.sleep(0.2)
                self._drain()
                return
            except Exception:
                time.sleep(0.5)
        raise RuntimeError("无法连接 QEMU monitor socket: " + sock_path)

    def _drain(self):
        self.s.setblocking(False)
        try:
            while True:
                data = self.s.recv(65536)
                if not data:
                    break
        except Exception:
            pass
        finally:
            self.s.setblocking(True)
            self.s.settimeout(10)

    def cmd(self, c):
        self.s.sendall((c + "\n").encode())
        time.sleep(0.25)
        self._drain()

    def screendump(self, ppm_path, png_path=None):
        ppm = str(Path(ppm_path).resolve())
        Path(ppm).unlink(missing_ok=True)
        self.cmd(f"screendump {ppm}")
        for _ in range(25):
            if Path(ppm).exists() and Path(ppm).stat().st_size > 1000:
                break
            time.sleep(0.2)
        if not Path(ppm).exists():
            return None
        im = Image.open(ppm).convert("RGB")
        if png_path:
            im.save(str(png_path))
        return im

    def sendkey(self, key):
        self.cmd(f"sendkey {key}")

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


def analyze_plymouth_frame(im):
    w, h = im.size
    small = im.resize((320, 180))
    px = small.load()
    black = 0
    white_center = 0
    total = 320 * 180
    for y in range(180):
        for x in range(320):
            r, g, b = px[x, y]
            if r < 20 and g < 20 and b < 20:
                black += 1
            if 0.38 * 320 <= x <= 0.62 * 320 and 0.20 * 180 <= y <= 0.65 * 180:
                if r > 220 and g > 220 and b > 220:
                    white_center += 1
    black_ratio = black / total
    return black_ratio > 0.70 and 60 <= white_center <= 9000, round(black_ratio, 3), white_center


def extract_from_disk(disk_img, path_in_disk, out_path):
    out_path = str(Path(out_path).resolve())
    Path(out_path).unlink(missing_ok=True)
    p = sudo(["debugfs", "-R", f"dump {path_in_disk} {out_path}", disk_img], check=False, timeout=60)
    return p.returncode == 0 and Path(out_path).exists() and Path(out_path).stat().st_size > 0


def read_text_from_disk(disk_img, path_in_disk):
    tmp = f"/tmp/qtest_read_{os.getpid()}.txt"
    if not extract_from_disk(disk_img, path_in_disk, tmp):
        return ""
    txt = Path(tmp).read_text(errors="replace")
    Path(tmp).unlink(missing_ok=True)
    return txt


def find_run_file(payload_dir):
    d = Path(payload_dir)
    candidates = sorted(d.glob("Cuarzo-*-boot-patch*.run"))
    if not candidates:
        candidates = sorted(d.glob("*.run"))
    if not candidates:
        raise RuntimeError(f"在 {payload_dir} 下找不到补丁 .run 文件")
    for c in candidates:
        if "r2" in c.name:
            return c.resolve()
    return candidates[0].resolve()


def prepare_disk_rootfs(iso_path, rootfs, run_path):
    work = Path("/tmp/qtest_iso")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    sudo(["mount", "-o", "loop,ro", iso_path, str(work)])
    try:
        sq = work / "live" / "filesystem.squashfs"
        if not sq.exists():
            sq = next(work.rglob("*.squashfs"))
        run(["unsquashfs", "-q", "-f", "-d", "/tmp/qtest_sqboot", str(sq),
             "/boot/vmlinuz-7.4.0-cuarzo", "/boot/initrd.img-7.4.0-cuarzo"])
        if Path(rootfs).exists():
            sudo(["rm", "-rf", rootfs])
        sudo(["unsquashfs", "-q", "-f", "-d", rootfs, str(sq)])
    finally:
        sudo(["umount", str(work)])

    mount_virtual_fs(rootfs)
    try:
        sudo(["tee", f"{rootfs}/etc/hostname"], input="kun-mac\n")
        chroot_cmd(rootfs, "if id liveuser >/dev/null 2>&1; then userdel -r liveuser || true; fi")
        chroot_cmd(rootfs, f"userdel -r {TEST_USER} 2>/dev/null || true")
        chroot_cmd(rootfs, f"useradd -m -u 1000 -s /bin/bash {TEST_USER}")
        hp = run(["openssl", "passwd", "-6", "-stdin"], input=TEST_PASS + "\n")
        pw_hash = hp.stdout.strip()
        sh_path = Path(rootfs) / "etc" / "shadow"
        sh_raw = sudo(["cat", str(sh_path)]).stdout
        new_sh = []
        for ln in sh_raw.splitlines():
            parts = ln.split(":")
            if parts and parts[0] == TEST_USER:
                parts[1] = pw_hash
                ln = ":".join(parts)
            new_sh.append(ln)
        sudo(["tee", str(sh_path)], input="\n".join(new_sh) + "\n")

        sudo(["tee", f"{rootfs}/etc/fstab"],
             input="LABEL=cuarzo_root / ext4 defaults 0 1\n")

        sudo(["tee", f"{rootfs}/etc/greetd/config.toml"], input=(
            "[terminal]\nvt = 7\n\n"
            "[default_session]\n"
            "command = \"/usr/bin/tuigreet --time --asterisks --cmd /usr/local/bin/cuarzo-session\"\n"
            "user = \"greeter\"\n"
        ))

        grub_orig = sudo(["cat", f"{rootfs}/etc/default/grub"], check=False).stdout
        grub_lines = []
        found = False
        for ln in grub_orig.splitlines():
            if ln.startswith("GRUB_CMDLINE_LINUX_DEFAULT="):
                grub_lines.append(f'GRUB_CMDLINE_LINUX_DEFAULT="quiet resume=UUID={STALE_RESUME_UUID} preempt=full"')
                found = True
            else:
                grub_lines.append(ln)
        if not found:
            grub_lines.append(f'GRUB_CMDLINE_LINUX_DEFAULT="quiet resume=UUID={STALE_RESUME_UUID} preempt=full"')
        sudo(["tee", f"{rootfs}/etc/default/grub"], input="\n".join(grub_lines) + "\n")

        sudo(["mkdir", "-p", f"{rootfs}/boot/grub", f"{rootfs}/root/patch_bundle"])
        sudo(["cp", str(run_path), f"{rootfs}/root/patch_bundle/{Path(run_path).name}"])
        sudo(["chmod", "0755", f"{rootfs}/root/patch_bundle/{Path(run_path).name}"])

        run_name = Path(run_path).name
        install_sh = f"""#!/bin/sh
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
echo "=== PHASE1 START $(date) ===" > /var/log/ci_phase1.log
echo "kernel before: $(uname -r)" >> /var/log/ci_phase1.log
sh "/root/patch_bundle/{run_name}" --mode lock >> /var/log/ci_phase1.log 2>&1
RC=$?
echo "EXIT=$RC" > /var/log/ci_patch_exit.txt
echo "=== PHASE1 END rc=$RC $(date) ===" >> /var/log/ci_phase1.log
rm -f /etc/systemd/system/multi-user.target.wants/cuarzo-ci-install.service
sync
sleep 2
poweroff -f
"""
        sudo(["tee", f"{rootfs}/root/run_ci_install.sh"], input=install_sh)
        sudo(["chmod", "0755", f"{rootfs}/root/run_ci_install.sh"])
        svc = """[Unit]
Description=CI patch installer (phase 1)
After=local-fs.target systemd-udev-settle.service
Wants=local-fs.target

[Service]
Type=oneshot
ExecStart=/root/run_ci_install.sh
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
"""
        sudo(["tee", f"{rootfs}/etc/systemd/system/cuarzo-ci-install.service"], input=svc)
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/multi-user.target.wants"])
        sudo(["ln", "-sf", "/etc/systemd/system/cuarzo-ci-install.service",
              f"{rootfs}/etc/systemd/system/multi-user.target.wants/cuarzo-ci-install.service"])

        watch_sh = r"""#!/bin/sh
LOG=/var/log/ci_lock_watch.log
has_lock() {
    for p in /proc/[0-9]*/cmdline; do
        [ -r "$p" ] || continue
        CMD=$(tr '\000' ' ' < "$p" 2>/dev/null)
        case "$CMD" in
            *cz-doorman-lock*) return 0 ;;
        esac
    done
    return 1
}
END=$(( $(date +%s) + 300 ))
while [ $(date +%s) -lt $END ]; do
    TS=$(date +%H:%M:%S)
    if has_lock; then
        echo "$TS LOCK_PROCESS=present" >> "$LOG"
    else
        echo "$TS LOCK_PROCESS=absent" >> "$LOG"
    fi
    sync
    sleep 2
done
"""
        sudo(["tee", f"{rootfs}/root/ci_lock_watch.sh"], input=watch_sh)
        sudo(["chmod", "0755", f"{rootfs}/root/ci_lock_watch.sh"])
        wsvc = """[Unit]
Description=CI lock watcher
After=graphical.target

[Service]
Type=simple
ExecStart=/root/ci_lock_watch.sh

[Install]
WantedBy=graphical.target
"""
        sudo(["tee", f"{rootfs}/etc/systemd/system/cuarzo-ci-watch.service"], input=wsvc)
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/graphical.target.wants"])
        sudo(["ln", "-sf", "/etc/systemd/system/cuarzo-ci-watch.service",
              f"{rootfs}/etc/systemd/system/graphical.target.wants/cuarzo-ci-watch.service"])

        sudo(["mkdir", "-p", f"{rootfs}/usr/lib/systemd/system/plymouth-quit.service.d"])
        sudo(["tee", f"{rootfs}/usr/lib/systemd/system/plymouth-quit.service.d/90-ci-hold.conf"],
             input="[Service]\nExecStartPre=/bin/sleep 10\n")

        sudo(["ln", "-sf", "/usr/lib/systemd/system/graphical.target", f"{rootfs}/etc/systemd/system/default.target"])
        if not (Path(rootfs) / "etc/systemd/system/graphical.target.wants/greetd.service").exists():
            sudo(["ln", "-sf", "/usr/lib/systemd/system/greetd.service",
                  f"{rootfs}/etc/systemd/system/graphical.target.wants/greetd.service"])
    finally:
        umount_virtual_fs(rootfs)


def make_ext4_image(disk_img, rootfs, size_gb=8):
    out_m = subprocess.run(["mount"], capture_output=True, text=True).stdout
    for line in out_m.splitlines():
        if str(Path(rootfs).resolve()) in line:
            raise RuntimeError(f"制作镜像前发现仍有挂载点: {line}")
    if Path(disk_img).exists():
        os.remove(disk_img)
    run(["truncate", "-s", f"{size_gb}G", disk_img])
    run(["mkfs.ext4", "-F", "-q", "-L", "cuarzo_root", "-d", rootfs, disk_img], timeout=300)


def uefi_drives():
    import glob
    ovmf_codes = sorted(glob.glob('/usr/share/OVMF/OVMF_CODE*.fd')) or sorted(glob.glob('/usr/share/ovmf/OVMF*.fd'))
    args = []
    if ovmf_codes:
        code_src = ovmf_codes[0]
        var_candidates = [code_src.replace('_CODE', '_VARS'), '/usr/share/OVMF/OVMF_VARS_4M.fd', '/usr/share/OVMF/OVMF_VARS.fd']
        var_src = next((p for p in var_candidates if os.path.exists(p)), None)
        if var_src:
            shutil.copy2(code_src, '/tmp/ovmf_code_ci.fd')
            shutil.copy2(var_src, '/tmp/ovmf_vars_ci.fd')
            args = [
                '-drive', 'if=pflash,format=raw,unit=0,file=/tmp/ovmf_code_ci.fd,readonly=on',
                '-drive', 'if=pflash,format=raw,unit=1,file=/tmp/ovmf_vars_ci.fd',
            ]
    return args


def start_qemu(disk_img, kernel, initrd, append, serial_log, mon_sock, prefer_gl=True):
    mon = str(Path(mon_sock).resolve())
    if Path(mon).exists():
        os.remove(mon)
    base = [
        "qemu-system-x86_64",
        "-machine", "pc,accel=kvm:tcg",
        "-cpu", "max",
        "-smp", "4",
        "-m", "3072",
    ] + uefi_drives() + [
        "-drive", f"file={disk_img},format=raw,if=virtio,cache=writeback",
        "-kernel", str(Path(kernel).resolve()),
        "-initrd", str(Path(initrd).resolve()),
        "-append", append,
        "-serial", f"file:{Path(serial_log).resolve()}",
        "-monitor", f"unix:{mon},server,nowait",
        "-no-reboot",
    ]
    disp_sets = [
        ["-vga", "none", "-device", "virtio-vga-gl", "-display", "egl-headless"],
        ["-vga", "virtio", "-display", "none"],
        ["-vga", "std", "-display", "none"],
    ] if prefer_gl else [["-vga", "virtio", "-display", "none"], ["-vga", "std", "-display", "none"]]

    for disp in disp_sets:
        Path(serial_log).write_text("")
        cmd = base + disp
        print("[QEMU]", " ".join(cmd), flush=True)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(4)
        if proc.poll() is None:
            return proc, mon
        out, err = proc.communicate()
        print(f"[QEMU] 显示参数 {disp} 启动失败，尝试下一组。err={err.decode(errors='replace')[-500:]}", flush=True)
    raise RuntimeError("所有 QEMU 显示参数均无法启动")


def check_new_kernel_grub_no_resume(grub_cfg):
    linux_lines_new = [
        ln.strip() for ln in grub_cfg.splitlines()
        if ln.strip().startswith("linux") and "vmlinuz-7.4.0-cuarzo2" in ln
    ]
    ok = len(linux_lines_new) > 0 and all("resume=" not in ln for ln in linux_lines_new)
    return ok, linux_lines_new


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--payload-dir", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    run_path = find_run_file(args.payload_dir)
    print(f"[INFO] 本次测试的补丁包: {run_path} ({run_path.stat().st_size:,} 字节)", flush=True)

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    results = {}

    rootfs = "/tmp/qtest_rootfs"
    disk_img = "/tmp/qtest_disk.img"

    print("===== [阶段 1 准备] 用原始 squashfs 构造未打补丁的硬盘系统 =====", flush=True)
    prepare_disk_rootfs(args.iso, rootfs, run_path)
    p1_kernel = "/tmp/qtest_sqboot/boot/vmlinuz-7.4.0-cuarzo"
    p1_initrd = "/tmp/qtest_sqboot/boot/initrd.img-7.4.0-cuarzo"
    make_ext4_image(disk_img, rootfs)

    print("===== [阶段 1 执行] OVMF UEFI + 原版旧内核启动并自动运行补丁 =====", flush=True)
    proc, mon_sock = start_qemu(
        disk_img, p1_kernel, p1_initrd,
        "root=/dev/vda rw console=tty0 console=ttyS0 preempt=full",
        str(out / "phase1_serial.log"), "/tmp/qtest_mon1.sock", prefer_gl=False,
    )
    try:
        rc = proc.wait(timeout=900)
        print(f"阶段 1 QEMU 退出 rc={rc}", flush=True)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError("阶段 1 QEMU 超过 900 秒未自动关机，详见 phase1_serial.log")

    exit_info = read_text_from_disk(disk_img, "/var/log/ci_patch_exit.txt").strip()
    p1_log = read_text_from_disk(disk_img, "/var/log/ci_phase1.log")
    patcher_log = read_text_from_disk(disk_img, "/var/log/cuarzo-patch-0.1.1.log")
    grub_cfg = read_text_from_disk(disk_img, "/boot/grub/grub.cfg")
    os_release_after = read_text_from_disk(disk_img, "/usr/lib/os-release")

    (out / "phase1_install_console.log").write_text(p1_log)
    (out / "phase1_patcher_detail.log").write_text(patcher_log)
    (out / "grub_cfg_after_patch.cfg").write_text(grub_cfg)
    (out / "os-release-after.txt").write_text(os_release_after)

    grub_ok, new_linux_lines = check_new_kernel_grub_no_resume(grub_cfg)
    has_old_entry = "7.4.0-cuarzo" in grub_cfg.replace("7.4.0-cuarzo2", "")

    results["phase1_exit_info"] = exit_info
    results["phase1_install_ok"] = ("EXIT=0" in exit_info)
    results["phase1_grub_new_no_resume"] = grub_ok
    results["phase1_grub_old_fallback_present"] = has_old_entry
    results["phase1_new_linux_lines"] = new_linux_lines

    if not results["phase1_install_ok"] or not grub_ok:
        print("!!! 阶段 1 安装或 GRUB 校验未通过，保存诊断信息后结束 !!!", flush=True)
        (out / "PATCH_QEMU_TEST.txt").write_text(
            "PHASE1 FAILED\nResults: " + repr(results) +
            "\n\n--- phase1_install_console.log tail ---\n" + p1_log[-12000:] +
            "\n\n--- phase1_patcher_detail.log tail ---\n" + patcher_log[-12000:]
        )
        sys.exit(1)

    vmlinuz_new = "/tmp/qtest_vmlinuz_new"
    initrd_new = "/tmp/qtest_initrd_new"
    if not extract_from_disk(disk_img, "/boot/vmlinuz-7.4.0-cuarzo2", vmlinuz_new):
        raise RuntimeError("虚拟磁盘中缺少 /boot/vmlinuz-7.4.0-cuarzo2")
    if not extract_from_disk(disk_img, "/boot/initrd.img-7.4.0-cuarzo2", initrd_new):
        raise RuntimeError("虚拟磁盘中缺少 /boot/initrd.img-7.4.0-cuarzo2")

    print("===== [阶段 2 执行] 补丁后的新内核+新initramfs 启动：Logo -> 锁屏 -> 输密码解锁 =====", flush=True)
    proc, mon_sock = start_qemu(
        disk_img, vmlinuz_new, initrd_new,
        "root=/dev/vda rw quiet splash preempt=full console=tty0 console=ttyS0",
        str(out / "phase2_serial.log"), "/tmp/qtest_mon2.sock", prefer_gl=True,
    )

    plymouth_shot = None
    lock_seen_by_watcher = False
    unlock_seen_by_watcher = False

    try:
        mon = QemuMonitor(mon_sock, timeout_s=60)
        start_ts = time.time()
        last_frame_path = out / "boot_latest_before_plymouth.png"
        while time.time() - start_ts < 120:
            ppm = f"/tmp/qtest_frame_{os.getpid()}.ppm"
            im = mon.screendump(ppm)
            Path(ppm).unlink(missing_ok=True)
            if im is not None:
                im.save(last_frame_path)
                is_ply, br, wc = analyze_plymouth_frame(im)
                if is_ply:
                    candidate = out / "01_boot_logo_plymouth.png"
                    im.save(candidate)
                    plymouth_shot = str(candidate)
                    print(f"抓到 Plymouth 开机画面！black={br}, white_center={wc}, t={int(time.time()-start_ts)}s", flush=True)
                    break
            time.sleep(1)

        if plymouth_shot is None and last_frame_path.exists():
            shutil.copy2(last_frame_path, out / "01_boot_logo_plymouth.png")

        start_lock = time.time()
        while time.time() - start_lock < 150:
            watch_log = read_text_from_disk(disk_img, "/var/log/ci_lock_watch.log")
            if "LOCK_PROCESS=present" in watch_log:
                lock_seen_by_watcher = True
                print(f"观察器确认 cz-doorman-lock 正在运行！t={int(time.time()-start_lock)}s，等待 6 秒渲染后截图", flush=True)
                time.sleep(6)
                break
            time.sleep(4)

        lock_path = out / "02_lock_screen_cz_doorman.png"
        mon.screendump(f"/tmp/qtest_lock_{os.getpid()}.ppm", lock_path)
        Path(f"/tmp/qtest_lock_{os.getpid()}.ppm").unlink(missing_ok=True)

        print(f"开始输入密码 '{TEST_PASS}' + Enter...", flush=True)
        for ch in TEST_PASS:
            mon.sendkey(ch)
            time.sleep(0.4)
        time.sleep(0.6)
        mon.sendkey("ret")

        start_u = time.time()
        while time.time() - start_u < 45:
            watch_log = read_text_from_disk(disk_img, "/var/log/ci_lock_watch.log")
            present_positions = [i for i, l in enumerate(watch_log.splitlines()) if "LOCK_PROCESS=present" in l]
            lines_after = watch_log.splitlines()[(present_positions[-1] + 1):] if present_positions else watch_log.splitlines()[-10:]
            absent_after = sum(1 for l in lines_after if "LOCK_PROCESS=absent" in l)
            if absent_after >= 2:
                unlock_seen_by_watcher = True
                print(f"观察器确认锁屏进程已退出（密码验证通过）！t={int(time.time()-start_u)}s", flush=True)
                break
            time.sleep(2)

        time.sleep(10)
        unlock_path = out / "03_desktop_after_password.png"
        mon.screendump(f"/tmp/qtest_unlock_{os.getpid()}.ppm", unlock_path)
        Path(f"/tmp/qtest_unlock_{os.getpid()}.ppm").unlink(missing_ok=True)

        mon.close()
        try:
            m2 = QemuMonitor(mon_sock, timeout_s=5)
            m2.cmd("system_powerdown")
            m2.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    watch_log = read_text_from_disk(disk_img, "/var/log/ci_lock_watch.log")
    (out / "ci_lock_watch.log").write_text(watch_log)

    s2 = (out / "phase2_serial.log").read_text(errors="replace")
    (out / "phase2_serial_tail.txt").write_text(s2[-60000:])
    fbcon_lines = [l for l in s2.splitlines() if "frame buffer" in l.lower() or "fbcon" in l.lower() or "simpledrm" in l.lower()]

    lock_ratio = 0.0
    unlock_ratio = 0.0
    for key, path in [("lock_nonblack", out / "02_lock_screen_cz_doorman.png"), ("unlock_nonblack", out / "03_desktop_after_password.png")]:
        if path.exists():
            im = Image.open(path).convert("RGB").resize((160, 120))
            nb = sum(1 for p in im.getdata() if p[0] > 15 or p[1] > 15 or p[2] > 15) / (160 * 120)
            if key == "lock_nonblack":
                lock_ratio = round(nb, 4)
            else:
                unlock_ratio = round(nb, 4)

    results.update({
        "phase2_plymouth_captured": plymouth_shot is not None,
        "phase2_lock_process_present": lock_seen_by_watcher,
        "phase2_lock_nonblack_ratio": lock_ratio,
        "phase2_unlock_after_password": unlock_seen_by_watcher,
        "phase2_unlock_nonblack_ratio": unlock_ratio,
        "fbcon_log_found": len(fbcon_lines) > 0,
    })
    all_ok = (
        results["phase1_install_ok"]
        and results["phase1_grub_new_no_resume"]
        and results["phase2_plymouth_captured"]
        and lock_seen_by_watcher
        and lock_ratio > 0.05
        and unlock_seen_by_watcher
    )
    results["ALL_QEMU_CHECKS_PASSED"] = all_ok

    report = [
        "Cuarzo Clean OS 0.1.1 (r2) Patch - QEMU UEFI Disk Boot End-to-End Test Report",
        "=" * 64,
        f"Results: {results}",
        "",
        "=== new kernel linux lines in grub.cfg ===",
        "\n".join(new_linux_lines),
        "",
        "=== /usr/lib/os-release after patch ===",
        os_release_after.strip(),
        "",
        "=== fbcon / simpledrm serial log lines ===",
        "\n".join(fbcon_lines[:30]),
        "",
        "=== lock watcher log (last 50 lines) ===",
        "\n".join(watch_log.splitlines()[-50:]),
    ]
    (out / "PATCH_QEMU_TEST.txt").write_text("\n".join(report) + "\n")
    print("\n".join(report[:14]), flush=True)

    sys.exit(0 if all_ok else 2)


if __name__ == "__main__":
    main()
