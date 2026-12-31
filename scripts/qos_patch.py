import re
import py_compile

import os, hashlib
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build_all.py')
s = open(p).read()

def rep(old, new, count=1):
    global s
    assert s.count(old) == count, f"Expected {count} occurrence(s), found {s.count(old)} for: {old[:100]}"
    s = s.replace(old, new)

# 1. Host gcc for static compile of cuarzo-qosd
rep("'python3-pil python3-yaml')", "'python3-pil python3-yaml gcc')")

# 2. Verify cached kernel actually contains MEMCG/PSI/CFS_BANDWIDTH (never serve stale cache)
rep("""    if cached:
        log('KERNEL CACHE HIT - reusing prebuilt kernel artifacts!')""",
"""    if cached and os.path.exists(f'{kcache}/kernel-config'):
        kcfg_cached = open(f'{kcache}/kernel-config').read().splitlines()
        if not all(x in kcfg_cached for x in ('CONFIG_MEMCG=y', 'CONFIG_PSI=y', 'CONFIG_CFS_BANDWIDTH=y', 'CONFIG_PREEMPT=y')):
            log('Cached kernel lacks QoS configs (MEMCG/PSI/CFS_BANDWIDTH/PREEMPT) -> treating as cache MISS')
            cached = False
    if cached:
        log('KERNEL CACHE HIT - reusing prebuilt kernel artifacts!')""")

# 3. Enable QoS kernel configs & assert them
rep("  -e ZRAM -e ZSMALLOC''')",
    "  -e ZRAM -e ZSMALLOC -d PREEMPT_NONE -d PREEMPT_VOLUNTARY -d PREEMPT_LAZY -e PREEMPT \\\n  -e MEMCG -e PSI -e CFS_BANDWIDTH''')")
rep("""                     'CONFIG_USER_NS=y', 'CONFIG_FUSE_FS=y', 'CONFIG_ZRAM=y'):""",
    """                     'CONFIG_USER_NS=y', 'CONFIG_FUSE_FS=y', 'CONFIG_ZRAM=y',
                     'CONFIG_MEMCG=y', 'CONFIG_PSI=y', 'CONFIG_CFS_BANDWIDTH=y',
                     'CONFIG_PREEMPT=y'):""")

# 4. Install-time GRUB preempt=full and Live GRUB entries preempt=full
rep("gl = ['GRUB_CMDLINE_LINUX_DEFAULT=\"quiet\"' if x.startswith('GRUB_CMDLINE_LINUX_DEFAULT=') else x",
    "gl = ['GRUB_CMDLINE_LINUX_DEFAULT=\"quiet preempt=full\"' if x.startswith('GRUB_CMDLINE_LINUX_DEFAULT=') else x")
rep("boot=live components username=liveuser noautologin locales=",
    "boot=live components username=liveuser noautologin preempt=full locales=", count=1)
rep("boot=live components username=liveuser noautologin nomodeset locales=",
    "boot=live components username=liveuser noautologin nomodeset preempt=full locales=", count=1)

# 5. Insert Cuarzo QoS build & system config right before memprobe script
qos_block = r"""    # ---------------- Cuarzo QoS Engine (Apple-style 4-tier QoS + PSI adaptive) ----------------
    log('=== Stage 4b: Build & install Cuarzo QoS Engine ===')
    script_dir = os.path.dirname(os.path.abspath(__file__))
    qos_src = os.path.join(script_dir, 'cuarzo-qosd.c')
    assert os.path.exists(qos_src), f'Missing {qos_src}'
    run(f'gcc -O2 -Wall -Wextra -Werror -static -s -o /tmp/cuarzo-qosd-bin {qos_src}')
    st_out = out('/tmp/cuarzo-qosd-bin --selftest')
    log('QoS unit selftest: ' + st_out)
    assert 'CUARZO_QOS_SELFTEST_PASS' in st_out
    run(f'sudo cp /tmp/cuarzo-qosd-bin {CHROOT}/usr/local/sbin/cuarzo-qosd')
    run(f'sudo chmod 0755 {CHROOT}/usr/local/sbin/cuarzo-qosd')

    write_chroot('/etc/cuarzo-qos/qos.conf', '''# Cuarzo QoS 配置（纯全自动优先级调度）
# 已彻底移除模式开关与 CPU 强制绑核：所有进程的核心分配完全由内核自动决定
cpu_psi_threshold=25.0
mem_psi_threshold=3.0
''')
    write_chroot('/etc/cuarzo-qos/ui.list', '''# 最高交互优先级层（UI 合成器、Dock、顶栏、音频）：nice -10，OOM 保护 -700
cz-crystals
cz-shelf
cz-firmament
cz-desk
cz-launchpad
cz-gazette
pipewire
wireplumber
pipewire-pulse
''')
    write_chroot('/etc/cuarzo-qos/foreground.list', '''# 前台用户交互应用（普通交互优先级，不受后台降级影响）；可自行添加游戏名
cz-voyager
WPEWebProcess
WPENetworkProcess
WebKitWebProcess
WebKitNetworkProcess
foot
mousepad
xfce4-taskmanager
''')
    write_chroot('/etc/cuarzo-qos/background_idle.list', '''# 纯后台批处理：切到 SCHED_IDLE，仅在前台空闲时使用 CPU
updatedb
mandb
fstrim
mlocate
''')
    write_chroot('/etc/cuarzo-qos/background_batch.list', '''# 非交互后台包维护任务：仅当不是从终端手动运行时切到 SCHED_BATCH
apt
apt-get
dpkg
dpkg-deb
unattended-upgrade
packagekitd
''')

    write_chroot('/etc/systemd/system/cuarzo-qosd.service', '''[Unit]
Description=Cuarzo Automatic Priority QoS Engine (pure automatic, no CPU pinning)
After=basic.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/cuarzo-qosd
Restart=on-failure
RestartSec=5
Nice=-5
LimitNICE=-20
MemoryMax=32M
CPUWeight=500

[Install]
WantedBy=multi-user.target
''')
    qlnk = f'{CHROOT}/etc/systemd/system/multi-user.target.wants/cuarzo-qosd.service'
    run(f'sudo mkdir -p {os.path.dirname(qlnk)}')
    if os.path.lexists(qlnk): os.remove(qlnk)
    run(f'sudo ln -s ../cuarzo-qosd.service {qlnk}')

    for munit in ('apt-daily.service', 'apt-daily-upgrade.service', 'fstrim.service',
                  'systemd-tmpfiles-clean.service', 'logrotate.service'):
        write_chroot(f'/etc/systemd/system/{munit}.d/50-cuarzo-qos.conf', '''[Service]
CPUSchedulingPolicy=idle
CPUWeight=20
IOWeight=20
''')

    write_chroot('/usr/local/bin/cuarzo-qos-status', r'''#!/bin/sh
echo "=== Cuarzo 全自动 QoS 调度状态 ==="
echo "调度策略：全自动自适应优先级（无模式开关、无强制绑核，核心分配完全交给内核自动调度）"
echo -n "内核抢占模式："
if [ -r /sys/kernel/debug/sched/preempt ]; then
    cat /sys/kernel/debug/sched/preempt
else
    echo "（debugfs 未挂载，如需查看内核抢占详情可执行 sudo mount -t debugfs debugfs /sys/kernel/debug）"
fi
echo -n "调度服务状态："
systemctl is-active cuarzo-qosd.service 2>/dev/null || true
echo "--- 调度服务自身内存占用（RSS 单位 KB） ---"
ps -o pid,ni,cls,rss,comm -C cuarzo-qosd 2>/dev/null || true
echo "--- 当前主要进程调度状态（NI 越小越优先；CLS：TS=普通、IDL=纯后台空闲、BT=批处理） ---"
ps -eo pid,ni,cls,rss,comm --sort=ni | head -n 25
echo "--- 自定义应用名单（可选，不是模式开关） ---"
echo "改 /etc/cuarzo-qos/ 下的 ui.list、foreground.list、background_idle.list 后执行 sudo systemctl restart cuarzo-qosd 生效。"
''', mode='0755')

"""
rep("    write_chroot('/usr/local/libexec/cuarzo-memprobe.sh', r'''#!/bin/sh", qos_block + "    write_chroot('/usr/local/libexec/cuarzo-memprobe.sh', r'''#!/bin/sh")

# 6. Add QoS verification into QEMU serial memory report
rep('''  echo "=== CUARZO_MEM_REPORT_END ==="''',
r'''  echo "--- Cuarzo Automatic QoS kernel & config checks ---"
  mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null || true
  echo -n "Preempt dynamic policy: "
  cat /sys/kernel/debug/sched/preempt 2>/dev/null || echo "unavailable"
  dmesg 2>/dev/null | grep -i "preempt" | head -n 5 || true
  head -n 1 /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io 2>&1
  if [ -e /usr/local/bin/cuarzo-qos-mode ]; then echo "FAIL: legacy cuarzo-qos-mode still exists"; else echo "Legacy mode-switch command cuarzo-qos-mode: ABSENT (PASS)"; fi
  grep -E "^(mode|ui_cpus|bg_cpus)=" /etc/cuarzo-qos/qos.conf && echo "FAIL: mode/pinning keys present" || echo "qos.conf has no mode or cpu-pinning entries (PASS)"
  echo "--- Cuarzo QoS daemon & unit test ---"
  systemctl is-active cuarzo-qosd.service
  journalctl -u cuarzo-qosd.service -n 5 --no-pager 2>/dev/null || true
  /usr/local/sbin/cuarzo-qosd --selftest
  /usr/local/bin/cuarzo-qos-status | head -n 8
  echo "--- QoS live scheduling & NO-PINNING verification ---"
  cp /bin/sleep /tmp/updatedb
  /tmp/updatedb 20 &
  QTEST=$!
  sleep 4
  ps -o pid,ni,cls,rss,comm -C cuarzo-qosd
  echo "Dummy background job (updatedb) policy (expect CLS IDL):"
  ps -o pid,ni,cls,rss,comm -p $QTEST
  echo -n "Dummy updatedb Cpus_allowed_list (must be all cores e.g. 0-3): "
  grep Cpus_allowed_list /proc/$QTEST/status
  kill -9 $QTEST 2>/dev/null || true
  rm -f /tmp/updatedb
  echo "UI compositor & UI components policy (expect NI -10):"
  ps -o pid,ni,cls,rss,comm -p $(pgrep -x cz-crystals),$(pgrep -x cz-shelf),$(pgrep -x cz-firmament) 2>/dev/null || true
  echo "UI Cpus_allowed_list (must be all cores e.g. 0-3, never pinned to 0,2):"
  for uname in cz-crystals cz-shelf cz-firmament; do
    for upid in $(pgrep -x $uname); do echo -n "$uname: "; grep Cpus_allowed_list /proc/$upid/status; done
  done
  echo "OOM protection scores:"
  for cpid in $(pgrep -x cz-crystals); do echo -n "cz-crystals oom_score_adj="; cat /proc/$cpid/oom_score_adj; done
  echo "=== CUARZO_MEM_REPORT_END ==="''')

# Audit summary lines are written together by gpu_patch.py inside the FINAL_AUDIT with-block.

open(p, 'w').write(s)
py_compile.compile(p, doraise=True)
print("build_all.py patched & py_compile OK")


# Verify pristine C source hash matches locally unit-tested source (newline-normalized)
c_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cuarzo-qosd.c')
c_sha = hashlib.sha256(open(c_path, 'rb').read().rstrip(b'\n') + b'\n').hexdigest()
assert c_sha == "33090866b201fb06dda03a1511692701a4002f14f66376d5f497e24d8a26a781", f"cuarzo-qosd.c sha mismatch: {c_sha}"
c_src_txt = open(c_path, "r").read()
assert "sched_setaffinity" not in c_src_txt, "CPU pinning syscall found in daemon C source!"
assert "ui-core" not in c_src_txt and "parse_cpu_list" not in c_src_txt, "Removed mode/cpu-list code still present!"

# Shell syntax self-check (sh -n) on all embedded shell scripts after patching
import subprocess
for script_rel in ['/usr/local/libexec/cuarzo-memprobe.sh', '/usr/local/bin/cuarzo-qos-status', '/usr/local/bin/cuarzo-session']:
    for m in re.finditer("write_chroot\\('" + re.escape(script_rel) + "', [fr]?'''(.*?)'''", s, re.S):
        r = subprocess.run(['sh', '-n'], input=m.group(1).encode(), capture_output=True)
        assert r.returncode == 0, f"sh -n failed for {script_rel}: {r.stderr.decode()}"
print("qos_patch.py: cuarzo-qosd.c SHA256 verified, build_all.py py_compile & all sh -n OK")
