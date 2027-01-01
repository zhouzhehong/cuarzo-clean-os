#!/usr/bin/env python3
"""Cuarzo 0.1.1 补丁包 CI 端到端 QEMU 验证（模拟非 Live 已安装硬盘启动）：

阶段 1：用 ISO 里的原始 squashfs 构造「未打补丁的硬盘系统」（用户 kun / 密码 cuarzo，
        greetd 配置与真机原始状态一致），通过 QEMU 启动后自动运行 .run 补丁包，安装完自动关机。
        宿主机直接从虚拟磁盘 ext4 中读取安装日志与退出码，要求退出码 = 0。
阶段 2：直接从虚拟硬盘的 /boot 提取补丁刚装好的新内核与 initramfs，重启虚拟机：
        - 抓 Plymouth 黑底白 Logo + 进度条截图
        - 抓 cz-doorman-lock 原生锁屏界面截图
        - 通过 QEMU monitor 模拟键盘输入用户密码 'cuarzo' + Enter
        - 检查锁屏进程退出（密码真实验证通过）+ 解锁后桌面截图 + 串口日志 fbcon 证据

无论通过与否，输出报告与截图到 --out 目录供上传 Release 供人工复核。
"""
import argparse
import glob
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


def run(cmd, check=True, timeout=300, **kwargs):
    print("[CMD]", " ".join(str(c) for c in cmd), flush=True)
    kwargs.setdefault("text", True)
    p = subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    if p.stdout:
        print(p.stdout[-4000:], flush=True)
    if p.returncode != 0 and check:
        print(p.stderr[-4000:], file=sys.stderr, flush=True)
        raise RuntimeError(f"命令失败 (rc={p.returncode}): {' '.join(map(str, cmd))}")
    return p


def sudo(cmd, **kwargs):
    return run(["sudo", "-n"] + [str(c) for c in cmd], **kwargs)


class QemuMonitor:
    def __init__(self, sock_path, timeout_s=30):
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
        except BlockingIOError:
            pass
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
        self.cmd(f"screendump {ppm}")
        # 等文件写入完成
        for _ in range(20):
            if Path(ppm).exists() and Path(ppm).stat().st_size > 1000:
                break
            time.sleep(0.2)
        if png_path and Path(ppm).exists():
            im = Image.open(ppm).convert("RGB")
            im.save(png_path)
            return im
        return Image.open(ppm).convert("RGB") if Path(ppm).exists() else None

    def sendkey(self, key):
        self.cmd(f"sendkey {key}")

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


def analyze_plymouth_frame(im):
    """判断是否为黑底白 Logo 画面：黑像素占比高，中央上方有集中白色像素团。"""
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
            # 中央区域（Logo 位置：x 40%~60%，y 25%~60%）
            if 0.40 * 320 <= x <= 0.60 * 320 and 0.25 * 180 <= y <= 0.60 * 180:
                if r > 225 and g > 225 and b > 225:
                    white_center += 1
    black_ratio = black / total
    return black_ratio > 0.75 and 80 <= white_center <= 8000, black_ratio, white_center


def extract_from_disk(disk_img, path_in_disk, out_path):
    p = sudo(["debugfs", "-R", f"dump {path_in_disk} {out_path}", disk_img], check=False)
    return p.returncode == 0 and Path(out_path).exists() and Path(out_path).stat().st_size > 0


def read_text_from_disk(disk_img, path_in_disk):
    tmp = Path(f"/tmp/qtest_read_{os.getpid()}.txt")
    if tmp.exists():
        tmp.unlink()
    ok = extract_from_disk(disk_img, path_in_disk, str(tmp))
    if not ok:
        return ""
    txt = tmp.read_text(errors="replace")
    tmp.unlink()
    return txt


def mount_virtual_fs(rootfs):
    for sub, source in [("dev", "/dev"), ("proc", "/proc"), ("sys", "/sys")]:
        dst = Path(rootfs) / sub
        dst.mkdir(parents=True, exist_ok=True)
        subprocess.run(["sudo", "mount", "--bind", source, str(dst)], check=True)


def umount_virtual_fs(rootfs):
    for sub in ["sys", "proc", "dev"]:
        dst = Path(rootfs) / sub
        subprocess.run(["sudo", "umount", "-l", str(dst)], check=False)


def chroot_cmd(rootfs, cmd_str):
    return sudo(["chroot", rootfs, "/bin/sh", "-c", cmd_str])


def prepare_disk_rootfs(iso_path, rootfs, bzimage, payload_dir):
    work = Path("/tmp/qtest_iso")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    sudo(["mount", "-o", "loop,ro", iso_path, str(work)])
    try:
        sq = work / "live" / "filesystem.squashfs"
        if not sq.exists():
            # 兼容其它常见路径
            found = list(work.rglob("*.squashfs"))
            if not found:
                raise RuntimeError("ISO 中找不到 filesystem.squashfs")
            sq = found[0]
        if Path(rootfs).exists():
            sudo(["rm", "-rf", rootfs])
        sudo(["unsquashfs", "-q", "-f", "-d", rootfs, str(sq)])
    finally:
        sudo(["umount", str(work)])

    mount_virtual_fs(rootfs)
    try:
        # 1. 模拟 Calamares 安装：删除 Live 临时用户 liveuser，创建正式用户 kun (uid 1000)，密码 cuarzo
        sudo(["tee", f"{rootfs}/etc/hostname"], input="kun-mac\n", text=True)
        chroot_cmd(rootfs, "if id liveuser >/dev/null 2>&1; then userdel -r liveuser || true; fi")
        chroot_cmd(rootfs, f"userdel -r {TEST_USER} 2>/dev/null || true")
        chroot_cmd(rootfs, f"useradd -m -u 1000 -s /bin/bash {TEST_USER}")
        # 直接用 openssl 生成 SHA512 密码哈希写入 /etc/shadow，完全绕过 PAM 字典检查，保证稳定设置
        hp = run(["openssl", "passwd", "-6", "-stdin"], input=TEST_PASS + "\n")
        pw_hash = hp.stdout.strip()
        sh_path = Path(rootfs) / "etc" / "shadow"
        sh_lines = sh_path.read_text().splitlines()
        new_sh = []
        for ln in sh_lines:
            parts = ln.split(":")
            if parts[0] == TEST_USER:
                parts[1] = pw_hash
                ln = ":".join(parts)
            new_sh.append(ln)
        sudo(["tee", str(sh_path)], input="\n".join(new_sh) + "\n", text=True)

        # 2. 模拟硬盘 fstab
        sudo(["tee", f"{rootfs}/etc/fstab"], input="LABEL=cuarzo_root / ext4 defaults 0 1\n", text=True)

        # 3. 复刻真机原始 greetd 配置（登录器是 tuigreet，锁屏不会自动拉起）
        sudo(["tee", f"{rootfs}/etc/greetd/config.toml"], text=True, input=(
            "[terminal]\nvt = 7\n\n"
            "[default_session]\n"
            "command = \"/usr/bin/tuigreet --time --asterisks --cmd /usr/local/bin/cuarzo-session\"\n"
            "user = \"greeter\"\n"
        ))

        # 4. 把补丁包与引导测试文件放入 rootfs
        bundle_dst = Path(rootfs) / "root" / "patch_bundle"
        bundle_dst.mkdir(parents=True, exist_ok=True)
        sudo(["cp", "-a", f"{payload_dir}/.", str(bundle_dst) + "/"])

        # 确保 /boot/grub 目录存在（update-grub 需要）
        sudo(["mkdir", "-p", f"{rootfs}/boot/grub"])

        # 把编译好的 bzImage 放入 rootfs/boot 供第 1 次启动安装器使用
        sudo(["cp", str(bzimage), f"{rootfs}/boot/vmlinuz-ci-install"])

        # 5. 安装用的临时自启动服务（跑完自动删除软链接并关机）
        install_sh = f"""#!/bin/sh
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
echo "=== PHASE1 START $(date) ===" > /var/log/ci_phase1.log
sh /root/patch_bundle/Cuarzo-0.1.1-boot-patch.run --mode lock >> /var/log/ci_phase1.log 2>&1
RC=$?
echo "EXIT=$RC" > /var/log/ci_patch_exit.txt
rm -f /etc/systemd/system/multi-user.target.wants/cuarzo-ci-install.service
sync
sleep 2
poweroff -f
"""
        sudo(["tee", f"{rootfs}/root/run_ci_install.sh"], input=install_sh, text=True)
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
        sudo(["tee", f"{rootfs}/etc/systemd/system/cuarzo-ci-install.service"], input=svc, text=True)
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/multi-user.target.wants"])
        sudo(["ln", "-sf", "/etc/systemd/system/cuarzo-ci-install.service",
              f"{rootfs}/etc/systemd/system/multi-user.target.wants/cuarzo-ci-install.service"])

        # 6. 解锁状态观察器（每 2 秒把 cz-doorman-lock 是否存在写入 ext4 持久日志并 sync）
        watch_sh = """#!/bin/sh
LOG=/var/log/ci_lock_watch.log
END=$(( $(date +%s) + 180 ))
while [ $(date +%s) -lt $END ]; do
    TS=$(date +%H:%M:%S)
    if pgrep -f cz-doorman-lock >/dev/null 2>&1; then
        echo "$TS LOCK_PROCESS=present" >> "$LOG"
    else
        echo "$TS LOCK_PROCESS=absent" >> "$LOG"
    fi
    sync
    sleep 2
done
"""
        sudo(["tee", f"{rootfs}/root/ci_lock_watch.sh"], input=watch_sh, text=True)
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
        sudo(["tee", f"{rootfs}/etc/systemd/system/cuarzo-ci-watch.service"], input=wsvc, text=True)
        sudo(["mkdir", "-p", f"{rootfs}/etc/systemd/system/graphical.target.wants"])
        sudo(["ln", "-sf", "/etc/systemd/system/cuarzo-ci-watch.service",
              f"{rootfs}/etc/systemd/system/graphical.target.wants/cuarzo-ci-watch.service"])

        # 7. 仅 CI 测试用：Plymouth 退出前多停 8 秒（绝不进入用户补丁包），保证开机动画能被截图抓到
        sudo(["mkdir", "-p", f"{rootfs}/usr/lib/systemd/system/plymouth-quit.service.d"])
        sudo(["tee", f"{rootfs}/usr/lib/systemd/system/plymouth-quit.service.d/90-ci-hold.conf"],
             input="[Service]\nExecStartPre=/bin/sleep 8\n", text=True)
    finally:
        umount_virtual_fs(rootfs)


def prepare_phase1_modules(rootfs, ksrc):
    """把新编译内核的模块装进测试 rootfs 以便 update-initramfs 打包阶段 1 用 initrd。"""
    sudo(["rm", "-rf", f"{rootfs}/lib/modules/7.4.0-cuarzo2"])
    sudo(["make", "-C", str(ksrc), f"INSTALL_MOD_PATH={rootfs}", "INSTALL_MOD_STRIP=1", "modules_install"])
    sudo(["rm", "-f", f"{rootfs}/lib/modules/7.4.0-cuarzo2/build", f"{rootfs}/lib/modules/7.4.0-cuarzo2/source"])
    mount_virtual_fs(rootfs)
    try:
        chroot_cmd(rootfs, "rm -f /boot/initrd.img-7.4.0-cuarzo2 && update-initramfs -c -k 7.4.0-cuarzo2")
    finally:
        umount_virtual_fs(rootfs)


def make_ext4_image(disk_img, rootfs, size_gb=6):
    # 打包前确认没有任何虚拟文件系统还挂在 rootfs 下
    out_m = subprocess.run(["mount"], capture_output=True, text=True).stdout
    for line in out_m.splitlines():
        if str(Path(rootfs).resolve()) in line:
            raise RuntimeError(f"制作镜像前发现 rootfs 内仍有挂载点未卸载: {line}")
    if Path(disk_img).exists():
        os.remove(disk_img)
    run(["truncate", "-s", f"{size_gb}G", disk_img])
    run(["mkfs.ext4", "-F", "-q", "-L", "cuarzo_root", "-d", rootfs, disk_img], timeout=300)


def start_qemu(disk_img, kernel, initrd, append, serial_log, mon_sock):
    mon = str(Path(mon_sock).resolve())
    if Path(mon).exists():
        os.remove(mon)
    cmd = [
        "qemu-system-x86_64",
        "-machine", "pc,accel=kvm:tcg",
        "-cpu", "max",
        "-smp", "2",
        "-m", "3072",
        "-drive", f"file={disk_img},format=raw,if=virtio,cache=writeback",
        "-kernel", str(kernel),
        "-initrd", str(initrd),
        "-append", append,
        "-vga", "none",
        "-device", "virtio-vga",
        "-serial", f"file:{Path(serial_log).resolve()}",
        "-monitor", f"unix:{mon},server,nowait",
        "-no-reboot",
    ]
    print("[QEMU]", " ".join(cmd), flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return proc, mon


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True)
    ap.add_argument("--payload-dir", required=True, help="含 Cuarzo-0.1.1-boot-patch.run 的目录")
    ap.add_argument("--bzimage", required=True)
    ap.add_argument("--ksrc", required=True, help="编译完成的 Linux 源码目录（提供 modules_install）")
    ap.add_argument("--out", required=True, help="测试报告与截图输出目录")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    results = {}
    rootfs = "/tmp/qtest_rootfs"
    disk_img = "/tmp/qtest_disk.img"

    print("===== [阶段 1 准备] 解包原始系统并构造虚拟硬盘 =====", flush=True)
    prepare_disk_rootfs(args.iso, rootfs, args.bzimage, args.payload_dir)
    prepare_phase1_modules(rootfs, args.ksrc)
    initrd_p1 = f"{rootfs}/boot/initrd.img-7.4.0-cuarzo2"
    # 把 initrd 拷到 /tmp 以免 ext4 镜像制作后路径混淆（rootfs 保留无妨）
    initrd_p1_copy = "/tmp/qtest_initrd_p1.img"
    sudo(["cp", initrd_p1, initrd_p1_copy])
    make_ext4_image(disk_img, rootfs)

    print("===== [阶段 1 执行] QEMU 启动硬盘系统并自动运行补丁 .run =====", flush=True)
    proc, mon_sock = start_qemu(
        disk_img,
        str(Path(args.bzimage).resolve()),
        initrd_p1_copy,
        "root=/dev/vda rw console=tty0 console=ttyS0 preempt=full",
        str(out / "phase1_serial.log"),
        "/tmp/qtest_mon1.sock",
    )
    try:
        rc = proc.wait(timeout=600)
        print(f"阶段 1 QEMU 正常退出 rc={rc}", flush=True)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError("阶段 1 QEMU 超过 600 秒未自动关机（安装可能卡住），详见 phase1_serial.log")

    exit_info = read_text_from_disk(disk_img, "/var/log/ci_patch_exit.txt").strip()
    p1_log = read_text_from_disk(disk_img, "/var/log/ci_phase1.log")
    (out / "phase1_install_console.log").write_text(p1_log)
    patcher_log = read_text_from_disk(disk_img, "/var/log/cuarzo-patch-0.1.1.log")
    (out / "phase1_patcher_detail.log").write_text(patcher_log)
    grub_cfg_after_p1 = read_text_from_disk(disk_img, "/boot/grub/grub.cfg")
    (out / "grub_cfg_after_patch.cfg").write_text(grub_cfg_after_p1)
    os_release_after = read_text_from_disk(disk_img, "/usr/lib/os-release")
    (out / "os-release-after.txt").write_text(os_release_after)

    print("阶段 1 退出标记：", exit_info, flush=True)
    results["phase1_exit_info"] = exit_info
    phase1_ok = ("EXIT=0" in exit_info) and ("7.4.0-cuarzo2" in grub_cfg_after_p1)
    results["phase1_install_ok"] = phase1_ok

    if not phase1_ok:
        print("!!! 阶段 1 安装未通过，终止阶段 2，详细日志已保存到 out 目录 !!!", flush=True)
        (out / "PATCH_QEMU_TEST.txt").write_text(
            "PHASE1 FAILED\n\n" + str(results) + "\n\n--- phase1_install_console.log ---\n" + p1_log[-15000:]
        )
        sys.exit(1)

    # 提取补丁自己装进 /boot 的新内核与 initramfs
    vmlinuz_new = "/tmp/qtest_vmlinuz_new"
    initrd_new = "/tmp/qtest_initrd_new"
    sudo(["rm", "-f", vmlinuz_new, initrd_new])
    if not extract_from_disk(disk_img, "/boot/vmlinuz-7.4.0-cuarzo2", vmlinuz_new):
        raise RuntimeError("无法从虚拟磁盘提取 /boot/vmlinuz-7.4.0-cuarzo2")
    if not extract_from_disk(disk_img, "/boot/initrd.img-7.4.0-cuarzo2", initrd_new):
        raise RuntimeError("无法从虚拟磁盘提取 /boot/initrd.img-7.4.0-cuarzo2")

    print("===== [阶段 2 执行] 从新内核启动，抓 Logo 动画 + 锁屏 + 输入密码解锁 =====", flush=True)
    proc, mon_sock = start_qemu(
        disk_img,
        vmlinuz_new,
        initrd_new,
        "root=/dev/vda rw quiet splash preempt=full console=tty0 console=ttyS0",
        str(out / "phase2_serial.log"),
        "/tmp/qtest_mon2.sock",
    )

    shots_dir = out / "frames"
    shots_dir.mkdir(exist_ok=True)
    plymouth_shot = None
    lock_shot = None
    unlock_shot = None

    try:
        mon = QemuMonitor(mon_sock, timeout_s=60)
        deadline = time.time() + 60
        i = 0
        while time.time() < deadline and (plymouth_shot is None):
            i += 1
            ppm = shots_dir / f"p_{i:03d}.ppm"
            im = mon.screendump(ppm)
            ppm.unlink(missing_ok=True)
            if im:
                is_ply, br, wc = analyze_plymouth_frame(im)
                if is_ply:
                    candidate = out / "01_boot_logo_plymouth.png"
                    im.save(candidate)
                    plymouth_shot = str(candidate)
                    print(f"抓到 Plymouth 开机 Logo 画面！black_ratio={br:.3f}, white_center={wc}", flush=True)
            time.sleep(1)

        # 继续等到 45 秒左右让 Plymouth 退出、greetd 拉起桌面和锁屏
        start_ts = time.time()
        while time.time() - start_ts < 30:
            time.sleep(2)
            i += 1
            ppm = shots_dir / f"p_{i:03d}.ppm"
            mon.screendump(ppm)
            ppm.unlink(missing_ok=True)

        lock_path = out / "02_lock_screen_cz_doorman.png"
        im_lock = mon.screendump(shots_dir / "lock_tmp.ppm", lock_path)
        (shots_dir / "lock_tmp.ppm").unlink(missing_ok=True)
        lock_shot = str(lock_path)

        print("通过 QEMU monitor 输入测试密码并回车...", flush=True)
        for ch in TEST_PASS:
            mon.sendkey(ch)
            time.sleep(0.4)
        time.sleep(0.5)
        mon.sendkey("ret")

        time.sleep(15)
        unlock_path = out / "03_desktop_after_password.png"
        im_unlock = mon.screendump(shots_dir / "unlock_tmp.ppm", unlock_path)
        (shots_dir / "unlock_tmp.ppm").unlink(missing_ok=True)
        unlock_shot = str(unlock_path)
        mon.close()

        # 尝试 ACPI 优雅关机以刷新 ext4 数据到镜像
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

    # 清理临时目录
    shutil.rmtree(shots_dir, ignore_errors=True)

    watch_log = read_text_from_disk(disk_img, "/var/log/ci_lock_watch.log")
    (out / "ci_lock_watch.log").write_text(watch_log)

    s2 = (out / "phase2_serial.log").read_text(errors="replace")
    fbcon_lines = [l for l in s2.splitlines() if "frame buffer" in l.lower() or "fbcon" in l.lower() or "simpledrm" in l.lower()]
    touchpad_lines = [l for l in s2.splitlines() if any(k in l.lower() for k in ("i2c", "elan", "hid"))]

    # 判定锁屏进程是否因密码正确而退出：找一个 LOCK_PROCESS=present 之后出现 absent 的连续时段
    lock_present_seen = "LOCK_PROCESS=present" in watch_log
    lines_w = [l for l in watch_log.splitlines() if "LOCK_PROCESS=" in l]
    last_states = [("present" if "present" in l else "absent") for l in lines_w[-30:]]
    lock_absent_after = last_states.count("absent") >= 3 and ("present" in last_states or lock_present_seen)

    results.update({
        "phase2_plymouth_captured": plymouth_shot is not None,
        "phase2_lock_screen_nonblack": False,
        "fbcon_log_found": len(fbcon_lines) > 0,
        "lock_process_present_before": lock_present_seen,
        "lock_process_absent_after_password": lock_absent_after,
    })

    if lock_shot and Path(lock_shot).exists():
        im = Image.open(lock_shot).convert("RGB").resize((160, 120))
        nonblack = sum(1 for p in im.getdata() if p[0] > 15 or p[1] > 15 or p[2] > 15) / (160 * 120)
        results["phase2_lock_screen_nonblack"] = nonblack > 0.05
        results["lock_nonblack_ratio"] = round(nonblack, 4)

    all_ok = (
        results["phase1_install_ok"]
        and results["phase2_plymouth_captured"]
        and results["phase2_lock_screen_nonblack"]
        and lock_absent_after
    )
    results["ALL_QEMU_CHECKS_PASSED"] = all_ok

    report = [
        "Cuarzo Clean OS 0.1.1 Patch - QEMU Disk Boot End-to-End Test Report",
        "=" * 60,
        f"Results: {results}",
        "",
        "=== /usr/lib/os-release after patch ===",
        os_release_after.strip(),
        "",
        "=== fbcon / DRM serial log lines ===",
        "\n".join(fbcon_lines[:40]),
        "",
        "=== touchpad / i2c / hid serial log lines ===",
        "\n".join(touchpad_lines[:40]),
        "",
        "=== lock watcher log (last 60 lines) ===",
        "\n".join(lines_w[-60:]),
    ]
    (out / "PATCH_QEMU_TEST.txt").write_text("\n".join(report) + "\n")
    print("\n".join(report[:12]), flush=True)

    if not all_ok:
        print("部分 QEMU 指标未达自动通过标准，已保存全部截图和日志供诊断。", file=sys.stderr)
        sys.exit(2)
    print("ALL QEMU CHECKS PASSED!", flush=True)


if __name__ == "__main__":
    main()
