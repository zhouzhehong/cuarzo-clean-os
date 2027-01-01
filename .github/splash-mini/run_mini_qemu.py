#!/usr/bin/env python3
import os, stat, subprocess, time, socket, shutil, gzip, tarfile, io
from pathlib import Path
from PIL import Image, ImageDraw

work = Path(os.getcwd()) / "mini_work"
work.mkdir(parents=True, exist_ok=True)
os.chdir(work)

R1_CDN = "https://p9-flow-sign.byteimg.com/tos-cn-i-ik7evvg4ik/rc/pc/super_tool/da2d156b22ba4133a31a1ee1df023161.run?lk3s=8e244e95&rcl=202701011349587E561646CC8ABF7FDF50&rrcfp=f512b60b&x-expires=1800079723&x-signature=nMKCleLNp4l5P7BJkrE%2F3EMLTQo%3D"

def run(cmd, check=True):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.stdout:
        print(r.stdout[-2000:], flush=True)
    if r.stderr:
        print(r.stderr[-2000:], flush=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed rc={r.returncode}: {cmd}")
    return r

def extract_self_extract_run(path, dest):
    data = Path(path).read_bytes()
    pos = data.find(b"\x1f\x8b\x08")
    assert pos >= 0, "gzip header not found"
    raw = gzip.decompress(data[pos:])
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
        tf.extractall(dest)

# 1. Download our r1 splash patch and extract binary + assets
run(["curl", "-L", "--retry", "3", "-o", "r1.run", R1_CDN])
extract_self_extract_run("r1.run", "r1x")
print("r1x files:", [str(p) for p in Path("r1x").iterdir()])

# 2. Compile ply_client (static C)
src_dir = Path("../src")
shutil.copy(src_dir / "ply_client.c", "ply_client.c")
run(["gcc", "-static", "-O2", "ply_client.c", "-o", "ply_client"])

# 3. Download r8.run for kernel vmlinuz + modules
run(["curl", "-L", "--retry", "3", "-o", "r8.run",
     "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.1/Cuarzo-0.1.1-boot-patch-r8.run"])
extract_self_extract_run("r8.run", "r8x")
kdeb = next(Path("r8x").rglob("linux-image-7.4.0-cuarzo2*.deb"))
print("found kernel deb:", kdeb)
os.makedirs("kx", exist_ok=True)
run(["dpkg-deb", "-x", str(kdeb), "kx"])
vmlinuz = next(Path("kx/boot").glob("vmlinuz-*"))
print("kernel image:", vmlinuz)

# 4. busybox-static
run(["sudo", "apt-get", "update"], check=False)
run(["sudo", "apt-get", "install", "-y", "busybox-static"], check=False)
busybox_src = Path("/bin/busybox")
assert busybox_src.exists(), "busybox-static missing"

# 5. Build initramfs tree
root = Path("initrd_root")
if root.exists():
    shutil.rmtree(root)
for sub in ["bin", "dev", "proc", "sys", "run", "etc/plymouth", "usr/local/libexec", "usr/share/plymouth/themes/cuarzo"]:
    (root / sub).mkdir(parents=True, exist_ok=True)

shutil.copy2(busybox_src, root / "bin/busybox")
for app in ["sh", "mount", "umount", "insmod", "find", "cat", "ls", "sleep", "kill", "poweroff", "uname", "head", "mkdir", "ln"]:
    dst = root / "bin" / app
    if dst.exists():
        dst.unlink()
    os.symlink("/bin/busybox", dst)

shutil.copy2("ply_client", root / "bin/ply_client")
shutil.copy2("r1x/bin/cuarzo-plymouthd", root / "usr/local/libexec/cuarzo-plymouthd")
os.chmod(root / "usr/local/libexec/cuarzo-plymouthd", 0o755)

for fn in ["logo.png", "logo.rgba", "track.png", "track.rgba", "fill.png", "fill.rgba"]:
    shutil.copy2(Path("r1x") / fn, root / "usr/share/plymouth/themes/cuarzo" / fn)

(root / "etc/plymouth/plymouthd.conf").write_text("[Daemon]\nTheme=cuarzo\nShowDelay=0\n")
(root / "usr/share/plymouth/themes/cuarzo/cuarzo.plymouth").write_text(
"""[Plymouth Theme]
Name=Cuarzo
Description=Cuarzo Clean OS black boot screen with white logo and thin progress bar
ModuleName=script

[script]
ImageDir=/usr/share/plymouth/themes/cuarzo
ScriptFile=/usr/share/plymouth/themes/cuarzo/cuarzo.script
"""
)
r = subprocess.run(["curl", "-sL", "https://raw.githubusercontent.com/zhouzhehong/cuarzo-clean-os/patch/qemu-verify/patches/boot-0.1.1/patcher/cuarzo.script"], capture_output=True, text=True)
script_txt = r.stdout if "logo_s.SetPosition" in r.stdout else (
    'Window.SetBackgroundTopColor(0, 0, 0);\nWindow.SetBackgroundBottomColor(0, 0, 0);\n'
    'logo = Image("logo.png");\ntrack = Image("track.png");\nfill = Image("fill.png");\n'
    'cx = Window.GetX() + Window.GetWidth() / 2;\ncy = Window.GetY() + Window.GetHeight() / 2;\n'
    'logo_s = Sprite(logo);\nlogo_s.SetPosition(cx - logo.GetWidth() / 2, cy - logo.GetHeight() / 2 - 40, 1);\n'
    'track_s = Sprite(track);\nbx = cx - track.GetWidth() / 2;\nby = cy + logo.GetHeight() / 2 + 20;\n'
    'track_s.SetPosition(bx, by, 0);\nfill_s = Sprite(fill);\nfill_s.SetPosition(bx, by, 1);\n'
    'fill_s.SetImage(fill.Scale(6, fill.GetHeight()));\n'
    'fun progress_cb(duration, progress) { w = Math.Int(fill.GetWidth() * progress); if (w < 3) w = 3; fill_s.SetImage(fill.Scale(w, fill.GetHeight())); }\n'
    'Plymouth.SetBootProgressFunction(progress_cb);\n'
)
(root / "usr/share/plymouth/themes/cuarzo/cuarzo.script").write_text(script_txt)

kmod_src = Path("kx/lib/modules")
for p in kmod_src.rglob("*"):
    if p.is_file() and p.name.endswith(".ko"):
        rel = p.relative_to(kmod_src)
        dst = root / "lib/modules" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)

(root / "init").write_text("""#!/bin/sh
export PATH=/bin:/sbin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /run/plymouth
exec >/dev/console 2>&1
echo "=== MINI QEMU SPLASH TEST BOOT ==="
uname -a
cat /proc/cmdline
for name in virtio_dma_buf.ko virtio-gpu.ko; do
    f=$(find /lib/modules -name "$name" | head -n 1)
    echo "found $name -> $f"
    if [ -n "$f" ]; then
        insmod "$f" && echo "insmod OK: $f" || echo "insmod FAIL: $f"
    fi
done
sleep 1
ls -la /dev/dri
/usr/local/libexec/cuarzo-plymouthd --mode=boot --pid-file=/run/plymouth/pid --debug --debug-file=/run/ply.log
echo "plymouthd forking parent returned rc=$?"
sleep 0.5
if [ -f /run/plymouth/pid ]; then
    CPID=$(cat /run/plymouth/pid)
    kill -0 $CPID 2>/dev/null && echo "daemon pid=$CPID alive=yes" || echo "daemon pid=$CPID alive=no"
fi
cat /run/ply.log
ply_client ping; echo "ping rc=$?"
ply_client show; echo "show rc=$?"
ply_client wait &
WPID=$!
sleep 3
ply_client prog 35
sleep 1.5
ply_client prog 70
sleep 2
echo "=== Sending QUIT ==="
ply_client quit; echo "quit rc=$?"
wait $WPID; echo "wait client exit code=$?"
sleep 0.5
echo "=== final /run/ply.log ==="
cat /run/ply.log
[ -f /run/plymouth/pid ] && echo "pidfile STILL EXISTS" || echo "pidfile removed OK"
echo "=== TEST SCRIPT FINISHED ==="
poweroff -f
""")
os.chmod(root / "init", 0o755)

def write_cpio(entries, out_path):
    buf = bytearray()
    ino = 1
    def pad4():
        while len(buf) % 4 != 0:
            buf.append(0)
    def add(name, mode, data=b""):
        nonlocal ino
        name_b = name.encode("utf-8") + b"\x00"
        hdr = ("070701" + f"{ino:08x}" + f"{mode:08x}" + f"{0:08x}" + f"{0:08x}" +
               f"{1:08x}" + f"{0:08x}" + f"{len(data):08x}" + f"{0:08x}" + f"{0:08x}" +
               f"{0:08x}" + f"{0:08x}" + f"{len(name_b):08x}" + f"{0:08x}").encode("ascii")
        buf.extend(hdr); buf.extend(name_b); pad4(); buf.extend(data); pad4()
        ino += 1
    for arc, mode, kind, data in entries:
        if kind == "dir":
            add(arc, mode | stat.S_IFDIR)
        elif kind == "file":
            add(arc, mode | stat.S_IFREG, data)
        elif kind == "link":
            add(arc, mode | stat.S_IFLNK, data.encode("utf-8"))
    add("TRAILER!!!", 0)
    while len(buf) % 512 != 0:
        buf.append(0)
    Path(out_path).write_bytes(buf)

entries = []
for p in sorted(root.rglob("*")):
    rel = str(p.relative_to(root))
    st = p.lstat()
    if stat.S_ISDIR(st.st_mode):
        entries.append((rel, 0o755, "dir", None))
    elif stat.S_ISLNK(st.st_mode):
        entries.append((rel, 0o777, "link", os.readlink(p)))
    elif stat.S_ISREG(st.st_mode):
        mode = 0o755 if (st.st_mode & 0o111) else 0o644
        entries.append((rel, mode, "file", p.read_bytes()))
write_cpio(entries, "test_initrd.cpio")
print("initrd written:", Path("test_initrd.cpio").stat().st_size)

shots_dir = Path("shots")
shots_dir.mkdir(exist_ok=True)
for f in Path(".").glob("mon.sock"):
    f.unlink()

qemu_cmd = [
    "qemu-system-x86_64", "-m", "1024", "-smp", "2",
    "-kernel", str(vmlinuz), "-initrd", "test_initrd.cpio",
    "-append", "console=ttyS0 panic=-1",
    "-vga", "none", "-device", "virtio-vga",
    "-display", "none", "-serial", "file:serial.log",
    "-monitor", "unix:mon.sock,server,nowait", "-no-reboot",
]
print("QEMU cmd:", " ".join(qemu_cmd), flush=True)
proc = subprocess.Popen(qemu_cmd)
t0 = time.time()
idx = 0
mon = None
while time.time() - t0 < 60:
    if not Path("mon.sock").exists():
        time.sleep(0.2)
        continue
    if mon is None:
        try:
            mon = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            mon.settimeout(2)
            mon.connect("mon.sock")
            time.sleep(0.2)
            try: mon.recv(4096)
            except Exception: pass
        except Exception:
            mon = None
            time.sleep(0.3)
            continue
    shot_file = shots_dir / f"f_{idx:03d}.ppm"
    try:
        mon.sendall(f"screendump {shot_file.resolve()}\n".encode())
        time.sleep(0.12)
    except Exception:
        mon = None
    idx += 1
    time.sleep(0.3)
    if proc.poll() is not None:
        break

if proc.poll() is None:
    proc.terminate()
    try: proc.wait(timeout=5)
    except Exception: proc.kill()

frames = sorted(shots_dir.glob("f_*.ppm"))
uniq = []
seen = set()
for f in frames:
    try:
        im = Image.open(f).convert("RGB")
    except Exception:
        continue
    h = hash(im.resize((64, 36)).tobytes())
    if h not in seen:
        seen.add(h)
        pixels = list(im.getdata())
        total = len(pixels)
        nonblack = sum(1 for r, g, b in pixels if r + g + b > 30)
        w, h2 = im.size
        cx, cy = w // 2, h2 // 2
        cc = im.crop((max(0, cx - 60), max(0, cy - 120), min(w, cx + 60), max(0, cy + 20)))
        cpixels = list(cc.getdata())
        cw = sum(1 for r, g, b in cpixels if r > 200 and g > 200 and b > 200)
        uniq.append((f.name, im, nonblack / total, cw))

print("unique frames:", len(uniq))
for name, im, br, cw in uniq:
    print(f"  {name}: {im.size} nonblack={br:.4f} center_white={cw}")

best = max(uniq, key=lambda x: x[3]) if uniq else None
if best:
    best[1].save("mini_01_splash.png")

sel = uniq[:18]
if best and best not in sel:
    sel = sel[:17] + [best]
cols = 3
rows = max(1, (len(sel) + cols - 1) // cols)
tw, th = 480, 270
montage = Image.new("RGB", (cols * tw, rows * th), (30, 30, 30))
draw = ImageDraw.Draw(montage)
for i, (name, im, br, cw) in enumerate(sel):
    t = im.copy(); t.thumbnail((tw, th - 24))
    x, y = (i % cols) * tw, (i // cols) * th
    montage.paste(t, (x, y + 24))
    draw.text((x + 6, y + 5), f"{name} nb={br:.3f} w={cw}", fill=(255, 220, 0))
montage.save("mini_montage.png")

serial_txt = Path("serial.log").read_text(errors="replace") if Path("serial.log").exists() else "(no serial)"
max_cw = max([x[3] for x in uniq], default=0)
max_br = max([x[2] for x in uniq], default=0.0)
proto_ok = ("ping rc=0" in serial_txt and "show rc=0" in serial_txt and "quit rc=0" in serial_txt and "wait client exit code=0" in serial_txt)
has_drm_log = ("renderer initialized: DRM KMS" in serial_txt)
lines = [
    "MINI_QEMU_SPLASH_TEST",
    f"MAX_CENTER_WHITE_PX: {max_cw} (threshold >= 1500)",
    f"MAX_NONBLACK_RATIO: {max_br:.4f}",
    f"HAS_DRM_RENDERER_LOG: {has_drm_log}",
    f"PROTOCOL_ALL_OK: {proto_ok}",
    f"SPLASH_RENDER_VERIFIED: {str(max_cw >= 1500 and has_drm_log and proto_ok).upper()}",
    "==================== SERIAL LOG ====================",
    serial_txt,
]
Path("mini_report.txt").write_text("\n".join(lines))
print("\n".join(lines[:6]))
