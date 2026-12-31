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
        if not all(x in kcfg_cached for x in ('CONFIG_MEMCG=y', 'CONFIG_PSI=y', 'CONFIG_CFS_BANDWIDTH=y')):
            log('Cached kernel lacks QoS configs (MEMCG/PSI/CFS_BANDWIDTH) -> treating as cache MISS')
            cached = False
    if cached:
        log('KERNEL CACHE HIT - reusing prebuilt kernel artifacts!')""")

# 3. Enable QoS kernel configs & assert them
rep("  -e ZRAM -e ZSMALLOC''')",
    "  -e ZRAM -e ZSMALLOC \\\n  -e MEMCG -e PSI -e CFS_BANDWIDTH''')")
rep("""                     'CONFIG_USER_NS=y', 'CONFIG_FUSE_FS=y', 'CONFIG_ZRAM=y'):""",
    """                     'CONFIG_USER_NS=y', 'CONFIG_FUSE_FS=y', 'CONFIG_ZRAM=y',
                     'CONFIG_MEMCG=y', 'CONFIG_PSI=y', 'CONFIG_CFS_BANDWIDTH=y'):""")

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

    write_chroot('/etc/cuarzo-qos/qos.conf', '''# Cuarzo QoS 配置
# mode=elastic  : 苹果式弹性 QoS（推荐，所有核都可用，靠优先级/空闲让路调度）
# mode=ui-core  : 单核专属桌面模式（桌面组件只跑在 ui_cpus，后台批处理只跑在 bg_cpus）
mode=elastic
ui_cpus=0,2
bg_cpus=1,3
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
Description=Cuarzo QoS Interactive Scheduling Engine (Apple-style QoS)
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

    write_chroot('/usr/local/bin/cuarzo-qos-mode', r'''#!/bin/sh
SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi
case "$1" in
  elastic|ui-core)
    $SUDO sed -i "s/^mode=.*/mode=$1/" /etc/cuarzo-qos/qos.conf
    $SUDO systemctl restart cuarzo-qosd.service
    echo "Cuarzo QoS 已切换到模式：$1"
    ;;
  "")
    echo "当前模式：$(grep '^mode=' /etc/cuarzo-qos/qos.conf)"
    echo "使用方法：cuarzo-qos-mode elastic   （苹果式弹性 QoS）"
    echo "          cuarzo-qos-mode ui-core   （核 0 专属桌面模式）"
    echo "--- 当前主要进程调度状态（NI=nice值，CLS=调度策略，RSS=内存KB） ---"
    ps -eo pid,ni,cls,rss,comm --sort=ni | head -n 25
    ;;
  *)
    echo "未知参数：$1（可选 elastic / ui-core）"
    exit 1
    ;;
esac
''', mode='0755')

"""
rep("    write_chroot('/usr/local/libexec/cuarzo-memprobe.sh', r'''#!/bin/sh", qos_block + "    write_chroot('/usr/local/libexec/cuarzo-memprobe.sh', r'''#!/bin/sh")

# 6. Add QoS verification into QEMU serial memory report
rep('''  echo "=== CUARZO_MEM_REPORT_END ==="''',
r'''  echo "--- Cuarzo QoS kernel features ---"
  mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null || true
  echo -n "Preempt dynamic policy: "
  cat /sys/kernel/debug/sched/preempt 2>/dev/null || echo "unavailable"
  dmesg 2>/dev/null | grep -i "preempt" | head -n 5 || true
  head -n 1 /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io 2>&1
  echo "--- Cuarzo QoS daemon & unit test ---"
  systemctl is-active cuarzo-qosd.service
  /usr/local/sbin/cuarzo-qosd --selftest
  echo "--- QoS live scheduling policy verification ---"
  cp /bin/sleep /tmp/updatedb
  /tmp/updatedb 20 &
  QTEST=$!
  sleep 4
  ps -o pid,ni,cls,rss,comm -C cuarzo-qosd
  echo "Dummy background job (updatedb) policy (expect CLS IDL):"
  ps -o pid,ni,cls,rss,comm -p $QTEST
  kill -9 $QTEST 2>/dev/null || true
  rm -f /tmp/updatedb
  echo "UI compositor & UI components policy (expect NI -10):"
  ps -o pid,ni,cls,rss,comm -p $(pgrep -x cz-crystals),$(pgrep -x cz-shelf),$(pgrep -x cz-firmament) 2>/dev/null || true
  echo "OOM protection scores:"
  for cpid in $(pgrep -x cz-crystals); do echo -n "cz-crystals oom_score_adj="; cat /proc/$cpid/oom_score_adj; done
  echo "=== CUARZO_MEM_REPORT_END ==="''')

rep("    fa.write(f'\\nISO size: {iso_sz} bytes",
    "    fa.write('\\nCuarzo QoS Engine: enabled (4-tier QoS, PSI adaptive, cgroup v2, preempt=full, default mode elastic)\\n')\n    fa.write(f'\\nISO size: {iso_sz} bytes")

open(p, 'w').write(s)
py_compile.compile(p, doraise=True)
print("build_all.py patched & py_compile OK")


# Verify pristine C source hash matches locally unit-tested source (newline-normalized)
c_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cuarzo-qosd.c')
c_sha = hashlib.sha256(open(c_path, 'rb').read().rstrip(b'\n') + b'\n').hexdigest()
assert c_sha == "f8609166d1ae0ed4cb542a2d3d1014ae77271bb5af430b445e1f2107c3fdd744", f"cuarzo-qosd.c sha mismatch: {c_sha}"

# Shell syntax self-check (sh -n) on all embedded shell scripts after patching
import subprocess
for script_rel in ['/usr/local/libexec/cuarzo-memprobe.sh', '/usr/local/bin/cuarzo-qos-mode', '/usr/local/bin/cuarzo-session']:
    for m in re.finditer("write_chroot\\('" + re.escape(script_rel) + "', [fr]?'''(.*?)'''", s, re.S):
        r = subprocess.run(['sh', '-n'], input=m.group(1).encode(), capture_output=True)
        assert r.returncode == 0, f"sh -n failed for {script_rel}: {r.stderr.decode()}"
print("qos_patch.py: cuarzo-qosd.c SHA256 verified, build_all.py py_compile & all sh -n OK")
