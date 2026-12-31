import os
import re
import py_compile
import subprocess
import tempfile

p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build_all.py')
s = open(p).read()

def rep(old, new, count=1):
    global s
    assert s.count(old) == count, f"Expected {count} occurrence(s), found {s.count(old)} for: {old[:120]}"
    s = s.replace(old, new)

# 1. Verified Debian 13 packages for Intel VAAPI hardware video decode & Vulkan diagnostics
rep("'foot','mousepad','xfce4-taskmanager','btop'",
    "'foot','mousepad','xfce4-taskmanager','btop',\n            'intel-media-va-driver','libva2','vulkan-tools'")

# 2. Replace session wrapper with strict hardware-GPU rendering policy
old_wrapper_re = re.compile(r"    # Wrapper defaults GAPI to GL.*?\n    session_cmd = '/usr/local/bin/cuarzo-session'\n", re.S)
m = old_wrapper_re.search(s)
assert m is not None, "Could not find old session wrapper block"

session_script = r'''#!/bin/sh
# Cuarzo Clean OS - GPU Hardware Rendering First Policy
# Real hardware GPU present -> force OpenGL hardware rendering, forbid CPU software GL/Vulkan.
# Only virtual GPUs (QEMU cloud test VM) may use Raster fallback so automated screenshots work.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$XDG_RUNTIME_DIR" 2>/dev/null || true
chmod 700 "$XDG_RUNTIME_DIR" 2>/dev/null || true

SYS_DRM_ROOT="${CUARZO_SYS_DRM_ROOT:-/sys/class/drm}"
DRI_DEV_ROOT="${CUARZO_DRI_DEV_ROOT:-/dev/dri}"

# Virtual/software DRM drivers that must never be treated as hardware GPU
is_virtual_drm_drv() {
    case "$1" in
        virtio-pci|virtio_gpu|bochs|bochs-drm|cirrus|simpledrm|vkms|qxl|udl|evdi|vgem) return 0 ;;
        *) return 1 ;;
    esac
}

scan_hw_drivers() {
    found=""
    for d in "$SYS_DRM_ROOT"/card*/device/driver; do
        [ -e "$d" ] || continue
        base=$(basename "$(readlink -f "$d")")
        if ! is_virtual_drm_drv "$base"; then
            found="$found $base"
        fi
    done
    echo "$found"
}

have_render_node() {
    ls "$DRI_DEV_ROOT"/renderD* >/dev/null 2>&1
}

HW_GPU=0
HW_DRVS=""
i=0
while [ "$i" -lt 30 ]; do
    HW_DRVS=$(scan_hw_drivers)
    if [ -n "$HW_DRVS" ] && have_render_node; then
        HW_GPU=1
        break
    fi
    # After 1s grace: if only virtual drivers exist (e.g. QEMU), do not block startup
    if [ "$i" -ge 5 ] && [ -z "$HW_DRVS" ]; then
        break
    fi
    i=$((i + 1))
    sleep 0.2
done

# Always forbid CPU software Vulkan (lavapipe/llvmpipe) regardless of mode
export CZ_REAM_VK_ALLOW_CPU=0

if [ "$HW_GPU" = "1" ]; then
    # User may explicitly override CZ_REAM_GAPI to VK, default is mature hardware OpenGL (GL)
    export CZ_REAM_GAPI="${CZ_REAM_GAPI:-GL}"
    if [ "$CZ_REAM_GAPI" = "RS" ]; then
        export CZ_REAM_GAPI=GL
    fi
    export LIBGL_ALWAYS_SOFTWARE=0
    export LIBGL_ALWAYS_INDIRECT=0
    # Hardware Vulkan only (never lavapipe CPU): whitelist non-CPU Vulkan ICDs
    VK_HW_ICDS=""
    for icd in /usr/share/vulkan/icd.d/*.json; do
        [ -e "$icd" ] || continue
        case "$(basename "$icd")" in
            *lvp_icd*|*swiftshader*) continue ;;
            *) VK_HW_ICDS="${VK_HW_ICDS:+$VK_HW_ICDS:}$icd" ;;
        esac
    done
    if [ -n "$VK_HW_ICDS" ]; then
        export VK_ICD_FILENAMES="$VK_HW_ICDS"
    fi
    # Triple buffering (smooth frame pacing, no vsync drop stutter) + Direct Scanout + HW cursor
    export CZ_SRM_BUFFERING=3
    export CZ_SRM_DISABLE_DIRECT_SCANOUT=0
    export CZ_SRM_DISABLE_CURSOR=0
    # Enable WebKit DMA-BUF zero-copy GPU path on real hardware
    unset WEBKIT_DISABLE_DMABUF_RENDERER
    # Intel VAAPI hardware video decode on i915 (HD 620 uses iHD driver)
    case "$HW_DRVS" in
        *i915*) export LIBVA_DRIVER_NAME="${LIBVA_DRIVER_NAME:-iHD}" ;;
    esac
else
    # Non-hardware-GPU environment (cloud QEMU automated smoke test only)
    export CZ_REAM_GAPI="${CZ_REAM_GAPI:-RS}"
    export WEBKIT_DISABLE_DMABUF_RENDERER="${WEBKIT_DISABLE_DMABUF_RENDERER:-1}"
fi

export CZ_ASSET_BROKER_MODE="${CZ_ASSET_BROKER_MODE:-local}"
export XDG_SESSION_TYPE=wayland
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-wayland;xcb}"

MODE_INFO="Cuarzo GPU mode: HW_GPU=$HW_GPU drivers='${HW_DRVS# }' GAPI=$CZ_REAM_GAPI VK_ALLOW_CPU=$CZ_REAM_VK_ALLOW_CPU BUFFERING=$CZ_SRM_BUFFERING"
echo "$MODE_INFO" > /tmp/cuarzo-gpu-mode.log 2>/dev/null || true
chmod 0644 /tmp/cuarzo-gpu-mode.log 2>/dev/null || true
echo "$MODE_INFO" >&2

if [ "${CUARZO_TEST_MODE:-0}" = "1" ]; then
    echo "$MODE_INFO"
    exit 0
fi
exec __REAL_BIN__ "$@"
'''

new_wrapper_block = (
    "    # Cuarzo GPU Hardware-First session wrapper (verified by gpu_patch.py)\n"
    "    write_chroot('/usr/local/bin/cuarzo-session', r'''" + session_script + "'''.replace('__REAL_BIN__', real_bin), mode='0755')\n"
    "    session_cmd = '/usr/local/bin/cuarzo-session'\n"
)

s = s[:m.start()] + new_wrapper_block + s[m.end():]

# 3. Provide a user-facing diagnostic command: cuarzo-gpu-check
gpu_check_block = r"""    write_chroot('/usr/local/bin/cuarzo-gpu-check', r'''#!/bin/sh
echo "=== Cuarzo Clean OS 显卡硬件渲染体检 ==="
echo -n "1. 显卡内核驱动: "
for d in /sys/class/drm/card*/device/driver; do
    [ -e "$d" ] || continue
    echo "$(basename "$(dirname "$(readlink -f "$d")")") -> $(basename "$(readlink -f "$d")")"
done
echo "2. 会话渲染模式记录:"
cat /tmp/cuarzo-gpu-mode.log 2>/dev/null || echo "(尚未记录会话启动日志)"
echo "3. 合成器 cz-crystals 打开的 GPU 渲染节点:"
CPID=$(pgrep -x cz-crystals | head -n 1)
if [ -n "$CPID" ]; then
    ls -l /proc/$CPID/fd 2>/dev/null | grep -E "dri/renderD|dri/card" || echo "(未发现直接打开的 DRM fd，请结合上面 GAPI 判断)"
else
    echo "(cz-crystals 未在运行)"
fi
echo "4. Vulkan 物理设备（不含 CPU lavapipe）:"
vulkaninfo --summary 2>/dev/null | sed -n '/Devices:/,/Device[0-9]*:/p' | head -n 30 || true
echo "判读标准：真机看到 drivers 为 i915（或独显驱动名）、GAPI=GL、VK_ALLOW_CPU=0 即为显卡硬件渲染；只有云端无显卡虚拟机才会显示 GAPI=RS。"
''', mode='0755')
"""
rep("    write_chroot('/etc/greetd/config.toml', f'''", gpu_check_block + "\n    write_chroot('/etc/greetd/config.toml', f'''")

# 4. GPU diagnostics into QEMU serial memprobe report (anchor after QoS patch)
rep('''  echo "=== CUARZO_MEM_REPORT_END ==="''',
'''  echo "--- Cuarzo GPU Rendering Diagnostics ---"
  cat /tmp/cuarzo-gpu-mode.log 2>/dev/null || echo "no session gpu log"
  for gd in /sys/class/drm/card*/device/driver; do [ -e "$gd" ] && echo "DRM card driver: $(basename $(readlink -f $gd))"; done
  ls -la /dev/dri 2>/dev/null || true
  grep -E "CZ_REAM_GAPI|CZ_REAM_VK_ALLOW_CPU" /usr/local/bin/cuarzo-session
  echo "=== CUARZO_MEM_REPORT_END ==="''')

# 5. Audit lines (anchor full line including leading newline and exact 8-space body indent)
rep("\n    with open(f'{OUT}/FINAL_AUDIT.txt', 'a') as fa:\n        fa.write(f'\\nISO size:",
    "\n    with open(f'{OUT}/FINAL_AUDIT.txt', 'a') as fa:\n        fa.write('\\nCuarzo QoS Engine: enabled (automatic 4-tier priority QoS, NO CPU pinning, NO mode switch, PSI adaptive, cgroup v2, CONFIG_PREEMPT=y full preemption)\\n')\n        fa.write('\\nGPU Rendering Policy: hardware GPU first (CZ_REAM_GAPI=GL on real DRM GPU, CZ_REAM_VK_ALLOW_CPU=0, LIBGL_ALWAYS_SOFTWARE=0, CZ_SRM_BUFFERING=3, Direct Scanout on, HW cursor on, Intel VAAPI iHD; RS only in non-hardware VM)\\n')\n        fa.write(f'\\nISO size:")

open(p, 'w').write(s)
py_compile.compile(p, doraise=True)
print("gpu_patch.py: build_all.py patched & py_compile OK")

# Self-test: extract session script and verify sh -n + real behavior against mock sysfs/DRI trees
m2 = re.search(r"write_chroot\('/usr/local/bin/cuarzo-session', r'''(.*?)'''\.replace\('__REAL_BIN__', real_bin\), mode='0755'\)", s, re.S)
assert m2 is not None
script = m2.group(1).replace("__REAL_BIN__", "/bin/true")
r = subprocess.run(['sh', '-n'], input=script.encode(), capture_output=True)
assert r.returncode == 0, f"session script sh -n failed: {r.stderr.decode()}"

def run_case(drvs, make_render, expected_hw, expected_gapi):
    with tempfile.TemporaryDirectory() as td:
        sysdrm = os.path.join(td, "drm")
        dridev = os.path.join(td, "dri")
        os.makedirs(sysdrm); os.makedirs(dridev)
        for idx, drv in enumerate(drvs):
            target = os.path.join(sysdrm, "drivers_dir", drv)
            os.makedirs(target, exist_ok=True)
            carddev = os.path.join(sysdrm, f"card{idx}", "device")
            os.makedirs(carddev, exist_ok=True)
            os.symlink(target, os.path.join(carddev, "driver"))
        if make_render:
            open(os.path.join(dridev, "renderD128"), "w").close()
        env = dict(os.environ, CUARZO_SYS_DRM_ROOT=sysdrm, CUARZO_DRI_DEV_ROOT=dridev, CUARZO_TEST_MODE="1")
        env.pop("CZ_REAM_GAPI", None)
        cp = subprocess.run(['sh'], input=script, env=env, capture_output=True, text=True, timeout=20)
        assert cp.returncode == 0, cp.stderr
        out = cp.stdout
        assert f"HW_GPU={expected_hw}" in out, f"case {drvs}: expected HW_GPU={expected_hw}, got: {out}"
        assert f"GAPI={expected_gapi}" in out, f"case {drvs}: expected GAPI={expected_gapi}, got: {out}"
        assert "VK_ALLOW_CPU=0" in out, f"VK_ALLOW_CPU must be 0: {out}"

run_case(["i915"], True, 1, "GL")                 # Real Intel HD 620 -> GPU OpenGL
run_case(["i915", "nouveau"], True, 1, "GL")      # Intel + NVIDIA nouveau -> GPU OpenGL
run_case(["amdgpu"], True, 1, "GL")               # AMD GPU -> GPU OpenGL
run_case(["nouveau"], True, 1, "GL")              # Pure NVIDIA GPU -> GPU OpenGL
run_case(["virtio-pci"], True, 0, "RS")           # QEMU virtio-vga (even with render node) -> VM fallback
run_case(["simpledrm"], False, 0, "RS")           # simpledrm firmware framebuffer -> VM fallback
run_case([], False, 0, "RS")                      # No DRM driver -> VM fallback
print("gpu_patch.py: all 7 mock GPU scenarios PASSED (real hardware never falls back to RS; virtual GPU never forced to GL)")

m3 = re.search(r"write_chroot\('/usr/local/bin/cuarzo-gpu-check', r'''(.*?)''', mode='0755'\)", s, re.S)
assert m3 is not None
r3 = subprocess.run(['sh', '-n'], input=m3.group(1).encode(), capture_output=True)
assert r3.returncode == 0, f"cuarzo-gpu-check sh -n failed: {r3.stderr.decode()}"
print("gpu_patch.py: cuarzo-gpu-check sh -n OK")

# Execute the patched FINAL_AUDIT with-block against a real temp file to prove file handle & writes work
import textwrap, hashlib
fa_m = re.search(r"    with open\(f'\{OUT\}/FINAL_AUDIT\.txt', 'a'\) as fa:\n(?:        [^\n]*\n)+", s)
assert fa_m is not None, "FINAL_AUDIT with-block not found"
with tempfile.TemporaryDirectory() as td:
    ns = {'OUT': td, 'iso_sz': 123456, 'h': hashlib.sha256()}
    exec(textwrap.dedent(fa_m.group(0)), ns)
    content = open(os.path.join(td, 'FINAL_AUDIT.txt')).read()
    assert 'Cuarzo QoS Engine: enabled' in content, content
    assert 'GPU Rendering Policy: hardware GPU first' in content, content
    assert 'ISO size: 123456 bytes' in content, content
assert "write_chroot('/usr/local/bin/cuarzo-qos-mode'" not in s, "legacy mode switch script still generated"
assert "mode=elastic" not in s and "ui-core" not in s, "mode config still present in build_all.py"
print("gpu_patch.py: FINAL_AUDIT with-block execution test PASSED")
