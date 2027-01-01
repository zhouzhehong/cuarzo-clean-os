#!/usr/bin/env python3
"""Cuarzo 0.1.1 补丁包 CI 端到端 QEMU 验证（t5 取证增强版）"""
import os
import re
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


def rm_f(path):
    return sudo(["rm", "-f", str(path)], check=False)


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
        rm_f(ppm)
        self.cmd(f"screendump {ppm}")
        for _ in range(25):
            if Path(ppm).exists() and Path(ppm).stat().st_size > 1000:
                break
            time.sleep(0.2)
        if not Path(ppm).exists():
            return None
        im = Image.open(ppm).convert("RGB")
        im.load()
        rm_f(ppm)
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
    """返回 (is_plymouth, black_ratio, white_center, color_ratio)。
    白苹果+细进度条是纯黑白灰画面：黑底占比高、中心有纯白像素、彩色像素极少。
    TianoCore Logo 含橙色/深蓝字母，color_ratio 高，会被排除。"""
    small = im.convert("RGB").resize((320, 180))
    px = small.load()
    black = 0
    nonblack = 0
    color_px = 0
    white_center = 0
    total = 320 * 180
    for y in range(180):
        for x in range(320):
            r, g, b = px[x, y]
            if r < 20 and g < 20 and b < 20:
                black += 1
            else:
                nonblack += 1
                if max(r, g, b) - min(r, g, b) > 40:
                    color_px += 1
            if 0.35 * 320 <= x <= 0.65 * 320 and 0.18 * 180 <= y <= 0.72 * 180:
                if r > 220 and g > 220 and b > 220:
                    white_center += 1
    black_ratio = black / total
    color_ratio = (color_px / nonblack) if nonblack > 0 else 0.0
    is_ply = (black_ratio > 0.65) and (white_center >= 40) and (color_ratio < 0.12)
    return is_ply, round(black_ratio, 3), white_center, round(color_ratio, 3)


def nonblack_ratio(im):
    small = im.convert("RGB").resize((160, 120))
    nb = sum(1 for p in small.getdata() if p[0] > 15 or p[1] > 15 or p[2] > 15)
    return round(nb / (160 * 120), 4)


def extract_from_disk(disk_img, path_in_disk, out_path):
    out_path = str(Path(out_path).resolve())
    rm_f(out_path)
    p = sudo(["debugfs", "-R", f"dump {path_in_disk} {out_path}", disk_img], check=False, timeout=120)
    sudo(["chmod", "0644", out_path], check=False)
    return p.returncode == 0 and Path(out_path).exists() and Path(out_path).stat().st_size > 0


def read_text_from_disk(disk_img, path_in_disk):
    tmp = f"/tmp/qtest_read_{os.getpid()}_{int(time.time()*1000)}.txt"
    rm_f(tmp)
    if not extract_from_disk(disk_img, path_in_disk, tmp):
        return ""
    txt = Path(tmp).read_text(errors="replace")
    rm_f(tmp)
    return txt


def find_run_file(payload_dir):
    d = Path(payload_dir)
    candidates = sorted(d.glob("Cuarzo-*-boot-patch*.run"))
    if not candidates:
        candidates = sorted(d.glob("*.run"))
    if not candidates:
        raise RuntimeError(f"在 {payload_dir} 下找不到补丁 .run 文件")
    def rnum(p):
        m = re.search(r"-r(\d+)", p.name)
        return int(m.group(1)) if m else 0
    return sorted(candidates, key=rnum, reverse=True)[0].resolve()


def prepare_disk_rootfs(iso_path, rootfs, run_path):
    work = Path("/tmp/qtest_iso")
    if work.exists():
        sudo(["rm", "-rf", str(work)])
    work.mkdir(parents=True)
    sudo(["mount", "-o", "loop,ro", iso_path, str(work)])
    try:
        sq = work / "live" / "filesystem.squashfs"
        if not sq.exists():
            sq = next(work.rglob("*.squashfs"))
        sudo(["rm", "-rf", "/tmp/qtest_sqboot"])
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

        # 轻量零负担观察器：平时纯 bash 内建检查 PID（零 fork），解锁后一次性落盘全部取证日志并退出
        watch_sh = r"""#!/bin/bash
exec 2>/dev/null
LOG=/var/log/ci_lock_watch.log
START_TS=$(date +%s)
END=$(( START_TS + 300 ))
absent_streak=0
seen_present=0
i=0
while [ $(date +%s) -lt $END ]; do
    TS=$(date +%H:%M:%S)
    PIDS=""
    for d in /proc/[0-9]*; do
        [ -r "$d/cmdline" ] || continue
        a0=""
        IFS= read -r -d '' a0 < "$d/cmdline" || true
        case "$a0" in
            */cz-doorman-lock|cz-doorman-lock) PIDS="$PIDS ${d#/proc/}" ;;
        esac
    done
    if [ -n "$PIDS" ]; then
        seen_present=1
        echo "$TS LOCK_PROCESS=present PIDS=$PIDS" >> "$LOG"
        absent_streak=0
    else
        echo "$TS LOCK_PROCESS=absent" >> "$LOG"
        if [ "$seen_present" = "1" ]; then
            absent_streak=$((absent_streak + 1))
        fi
    fi
    if [ $((i % 5)) -eq 0 ] && [ -e /run/user/1000/cuarzo-login-lock.log ]; then
        cp -L /run/user/1000/cuarzo-login-lock.log /var/log/ci_guest_lock.log 2>/dev/null && sync -f /var/log/ci_guest_lock.log 2>/dev/null || true
    fi
    if [ "$absent_streak" -ge 6 ]; then
        cp -L /run/user/1000/cuarzo-login-lock.log /var/log/ci_guest_lock.log 2>/dev/null && sync -f /var/log/ci_guest_lock.log 2>/dev/null || true
        cat /tmp/cuarzo-gpu-mode.log > /var/log/ci_guest_gpu_mode.log 2>/dev/null || true
        journalctl -b -u plymouth-start.service -u plymouth-quit.service --no-pager > /var/log/ci_ply_verbose.log 2>&1 || true
        ls -la /var/log/ > /var/log/ci_var_log_ls.txt 2>&1 || true
        cp -L /var/log/plymouth-debug.log /var/log/ci_ply_debug_log.txt 2>/dev/null || true
        ls -la /sys/class/drm /dev/dri > /var/log/ci_guest_drm.txt 2>&1 || true
        journalctl -b --no-pager > /var/log/ci_guest_journal_tail.log 2>&1 || true
        touch /var/log/ci_watch_final_done
        exit 0
    fi
    i=$((i + 1))
    sleep 1
done
# 超时兜底也落盘一次
cp -L /run/user/1000/cuarzo-login-lock.log /var/log/ci_guest_lock.log 2>/dev/null && sync -f /var/log/ci_guest_lock.log 2>/dev/null || true
journalctl -b -u plymouth-start.service -u plymouth-quit.service --no-pager > /var/log/ci_ply_verbose.log 2>&1 || true
journalctl -b --no-pager > /var/log/ci_guest_journal_tail.log 2>&1 || true
touch /var/log/ci_watch_final_done
"""
        sudo(["tee", f"{rootfs}/root/ci_lock_watch.sh"], input=watch_sh)
        sudo(["chmod", "0755", f"{rootfs}/root/ci_lock_watch.sh"])
        wsvc = """[Unit]
Description=CI lock watcher
After=systemd-journald.service local-fs.target
Wants=systemd-journald.service

[Service]
Type=simple
ExecStart=/root/ci_lock_watch.sh

[Install]
WantedBy=multi-user.target
"""
        sudo(["tee", f"{rootfs}/etc/systemd/system/cuarzo-ci-watch.service"], input=wsvc)
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/multi-user.target.wants"])
        sudo(["ln", "-sf", "/etc/systemd/system/cuarzo-ci-watch.service",
              f"{rootfs}/etc/systemd/system/multi-user.target.wants/cuarzo-ci-watch.service"])

        # 测试专用：先退出 initramfs 带过来的极简实例，再以完整图形模式启动带 debug 的 plymouthd
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/plymouth-start.service.d"])
        ply_dropin = (
            "[Service]\n"
            "Type=simple\n"
            "TimeoutSec=60\n"
            "ExecStartPre=-/usr/bin/plymouth quit\n"
            "ExecStartPre=-/bin/sleep 2\n"
            "ExecStartPre=-/bin/sh -c 'if [ -f /run/plymouth/pid ]; then kill $(cat /run/plymouth/pid) 2>/dev/null || true; fi'\n"
            "ExecStart=\n"
            "ExecStart=/usr/sbin/plymouthd --mode=boot --pid-file=/run/plymouth/pid --debug --verbose\n"
            "ExecStartPost=-/usr/bin/plymouth show-splash\n"
        )
        sudo(["tee", f"{rootfs}/etc/systemd/system/plymouth-start.service.d/90-ci-verbose.conf"], input=ply_dropin)

        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/plymouth-quit.service.d"])
        sudo(["tee", f"{rootfs}/etc/systemd/system/plymouth-quit.service.d/90-ci-hold.conf"],
             input="[Service]\nTimeoutSec=60\nExecStartPre=/bin/sleep 8\n")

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
    rm_f(disk_img)
    run(["truncate", "-s", f"{size_gb}G", disk_img])
    sudo(["chmod", "0666", disk_img])
    sudo(["mkfs.ext4", "-F", "-q", "-L", "cuarzo_root", "-d", rootfs, disk_img], timeout=300)
    sudo(["chmod", "0666", disk_img])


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
        ["-vga", "none", "-device", "virtio-vga", "-display", "none"],
        ["-vga", "none", "-device", "virtio-vga-gl", "-display", "egl-headless"],
    ] if prefer_gl else [["-vga", "virtio", "-display", "none"]]

    for disp in disp_sets:
        Path(serial_log).write_text("")
        cmd = base + disp
        print("[QEMU]", " ".join(cmd), flush=True)
        # stdin/stdout/stderr 全部 DEVNULL，避免 PIPE 满 64KB 阻塞 QEMU 或串口 stdin 干扰
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(4)
        if proc.poll() is None:
            return proc, mon
        print(f"[QEMU] 显示参数 {disp} 启动失败，尝试下一组。", flush=True)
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
        "root=/dev/vda rw console=ttyS0 console=tty0 preempt=full",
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
    # /dev/console 取最后一个 console= 参数：让 tty0 在最后贴近真机，同时保留 ttyS0 收内核 printk
    proc, mon_sock = start_qemu(
        disk_img, vmlinuz_new, initrd_new,
        "root=/dev/vda rw quiet splash loglevel=3 preempt=full console=ttyS0 console=tty0",
        str(out / "phase2_serial.log"), "/tmp/qtest_mon2.sock", prefer_gl=True,
    )

    plymouth_shot = None
    lock_seen_by_watcher = False
    unlock_seen_by_watcher = False
    lock_ratios = {}

    try:
        mon = QemuMonitor(mon_sock, timeout_s=60)
        # 1. 每 0.3s 抓一次，持续 55s；抽帧生成 3 张九宫格（覆盖整个开机动画时间窗）
        from PIL import ImageDraw
        start_ts = time.time()
        last_frame_path = out / "boot_latest_before_plymouth.png"
        candidates = []
        best_wc = 0
        best_frame = None
        best_frame_info = ""
        frame_idx = 0
        while time.time() - start_ts < 55:
            ppm = f"/tmp/qtest_frame_{os.getpid()}.ppm"
            im = mon.screendump(ppm)
            t_rel = time.time() - start_ts
            if im is not None:
                im.save(last_frame_path)
                is_ply, br, wc, cr = analyze_plymouth_frame(im)
                if (frame_idx % 3 == 0 or is_ply) and len(candidates) < 27:
                    candidates.append((t_rel, wc, br, cr, im.copy()))
                frame_idx += 1
                if is_ply and wc >= best_wc:
                    best_wc = wc
                    best_frame = im.copy()
                    best_frame_info = f"t={t_rel:.1f}s wc={wc} br={br} cr={cr}"
            time.sleep(0.3)

        cw, ch = 640, 400
        for page in range(3):
            montage = Image.new("RGB", (3 * cw, 3 * ch), (30, 30, 30))
            draw = ImageDraw.Draw(montage)
            for idx in range(9):
                ci = page * 9 + idx
                gx, gy = (idx % 3) * cw, (idx // 3) * ch
                item = candidates[ci] if ci < len(candidates) else (candidates[-1] if candidates else None)
                if item is not None:
                    tr, wc, br, cr, frm = item
                    montage.paste(frm.resize((cw, ch)), (gx, gy))
                    draw.rectangle([gx, gy, gx + 310, gy + 24], fill=(0, 0, 0))
                    draw.text((gx + 4, gy + 4), f"#{ci} t={tr:.1f}s wc={wc} br={br}", fill=(255, 255, 0))
            montage.save(out / f"ply_montage_{page}.png")

        candidate_ply = out / "01_boot_logo_plymouth.png"
        if best_frame is not None:
            best_frame.save(candidate_ply)
            plymouth_shot = str(candidate_ply)
            print(f"抓到 Plymouth 白苹果画面！{best_frame_info}", flush=True)
        elif last_frame_path.exists():
            shutil.copy2(last_frame_path, candidate_ply)

        # 2. 等锁屏进程稳定运行（连续 >=6 次 present 且非崩溃重启，最多 120s）
        start_lock = time.time()
        t_first_present = None
        while time.time() - start_lock < 120:
            watch_log = read_text_from_disk(disk_img, "/var/log/ci_lock_watch.log")
            lines_w = [l for l in watch_log.splitlines() if "LOCK_PROCESS=" in l]
            stable = 0
            last_pids = None
            for l in reversed(lines_w[-12:]):
                if "LOCK_PROCESS=present" not in l:
                    break
                pid_part = l.split("PIDS=")[-1].strip() if "PIDS=" in l else ""
                if last_pids is None:
                    last_pids = pid_part
                if pid_part == last_pids:
                    stable += 1
                else:
                    break
            if stable >= 6:
                lock_seen_by_watcher = True
                t_first_present = time.time()
                print(f"确认 cz-doorman-lock 已稳定运行（连续 {stable} 次 present）！t={int(time.time()-start_lock)}s", flush=True)
                break
            time.sleep(3)

        lock_paths = []
        if t_first_present is not None:
            for label, target_delay in [("02a_lock_5s.png", 5), ("02b_lock_15s.png", 15)]:
                wait_s = target_delay - (time.time() - t_first_present)
                if wait_s > 0:
                    time.sleep(wait_s)
                p = out / label
                im = mon.screendump(f"/tmp/qtest_lock_{os.getpid()}.ppm", str(p))
                r = nonblack_ratio(im) if im is not None else 0.0
                lock_ratios[label] = r
                lock_paths.append((p, r))
                print(f"锁屏截图 {label}: nonblack_ratio={r}", flush=True)

        best_lock = max(lock_paths, key=lambda x: x[1]) if lock_paths else (None, 0.0)
        lock_path = out / "02_lock_screen_cz_doorman.png"
        if best_lock[0] is not None:
            shutil.copy2(best_lock[0], lock_path)

        print(f"开始输入密码 '{TEST_PASS}' + Enter...", flush=True)
        for ch in TEST_PASS:
            mon.sendkey(ch)
            time.sleep(0.4)
        time.sleep(0.6)
        mon.sendkey("ret")
        time.sleep(12)

        unlock_path = out / "03_desktop_after_password.png"
        mon.screendump(f"/tmp/qtest_unlock_{os.getpid()}.ppm", unlock_path)

        wstart = time.time()
        while time.time() - wstart < 40:
            chk = sudo(["debugfs", "-R", "stat /var/log/ci_watch_final_done", disk_img], check=False)
            if chk.returncode == 0 and "File not found" not in (chk.stderr + chk.stdout) and "Inode:" in (chk.stdout + chk.stderr):
                print("观察器最终日志已落盘", flush=True)
                break
            time.sleep(2)

        # 正常 ACPI 关机，确保所有日志完整落盘
        mon.close()
        try:
            m2 = QemuMonitor(mon_sock, timeout_s=5)
            m2.cmd("system_powerdown")
            m2.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=90)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    for fname, guest_path in [
        ("ci_lock_watch.log", "/var/log/ci_lock_watch.log"),
        ("ci_guest_lock.log", "/var/log/ci_guest_lock.log"),
        ("ci_guest_journal_tail.log", "/var/log/ci_guest_journal_tail.log"),
        ("ci_guest_gpu_mode.log", "/var/log/ci_guest_gpu_mode.log"),
        ("ci_guest_drm.txt", "/var/log/ci_guest_drm.txt"),
        ("ci_var_log_ls.txt", "/var/log/ci_var_log_ls.txt"),
    ]:
        txt = read_text_from_disk(disk_img, guest_path)
        (out / fname).write_text(txt if txt else "(not found in guest disk)\n")

    pj = read_text_from_disk(disk_img, "/var/log/ci_guest_journal_tail.log")
    ply_journal_lines = [ln for ln in pj.splitlines() if "plymouth" in ln.lower()]
    (out / "ci_ply_verbose.log").write_text("\n".join(ply_journal_lines) + "\n")

    guest_lock_full = (out / "ci_guest_lock.log").read_text(errors="replace")
    unlock_seen_by_watcher = ("unlocked successfully" in guest_lock_full)
    plymouth_shot = plymouth_shot if (plymouth_shot and Path(plymouth_shot).exists()) else None

    s2 = (out / "phase2_serial.log").read_text(errors="replace")
    (out / "phase2_serial_tail.txt").write_text(s2[-60000:])
    fbcon_lines = [l for l in s2.splitlines() if "frame buffer" in l.lower() or "fbcon" in l.lower() or "simpledrm" in l.lower()]

    lock_ratio = round(max(lock_ratios.values()), 4) if lock_ratios else 0.0
    unlock_ratio = nonblack_ratio(Image.open(unlock_path)) if unlock_path.exists() else 0.0

    results.update({
        "phase2_plymouth_captured": plymouth_shot is not None,
        "phase2_lock_process_present": lock_seen_by_watcher,
        "phase2_lock_nonblack_ratio": lock_ratio,
        "phase2_lock_all_ratios": lock_ratios,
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

    watch_log = (out / "ci_lock_watch.log").read_text(errors="replace")
    guest_lock_log = (out / "ci_guest_lock.log").read_text(errors="replace")
    report = [
        "Cuarzo Clean OS 0.1.1 (r8 / t8) Patch - QEMU UEFI Disk Boot End-to-End Test Report",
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
        "=== cz-doorman-lock guest log (tail 80 lines) ===",
        "\n".join(guest_lock_log.splitlines()[-80:]),
        "",
        "=== lock watcher log (last 60 lines) ===",
        "\n".join(watch_log.splitlines()[-60:]),
    ]
    (out / "PATCH_QEMU_TEST.txt").write_text("\n".join(report) + "\n")
    print("\n".join(report[:14]), flush=True)

    sys.exit(0 if all_ok else 2)


if __name__ == "__main__":
    main()
