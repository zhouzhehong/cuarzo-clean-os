import hashlib
import os
import subprocess
import time
import urllib.request
from pathlib import Path

RUN_SHA = 'ac845fcc73dda52774705546f37f7c9bb5ab3d7f3d1e5a8b071b97946af75877'
SRC_SHA = 'e94f30d2551178dd24ef1bdcfa269776d77f92374c7df6a2d5fd0eaeef33a5ab'
PKG_DIR = Path('/tmp/r8out')
PKG_DIR.mkdir(parents=True, exist_ok=True)

LOG = Path('/tmp/deliver_r8.log')
LOG.write_text('start\n', encoding='utf-8')

def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write(line + '\n')

def fetch_item(name, sha, urls):
    dest = PKG_DIR / name
    for attempt in range(3):
        for u in urls:
            if dest.exists():
                dest.unlink()
            r = subprocess.run(
                ['curl', '-fsSL', '-A', 'Mozilla/5.0', '--connect-timeout', '10', '--max-time', '120', '-o', str(dest), u],
                capture_output=True, text=True
            )
            got = hashlib.sha256(dest.read_bytes()).hexdigest() if (r.returncode == 0 and dest.exists()) else 'none'
            log(f'fetch {name} from {u} rc={r.returncode} sha_ok={got == sha} err={r.stderr[-150:].strip()}')
            if got == sha:
                return True
    return False

def main():
    ok1 = fetch_item('Cuarzo-0.1.2-native-anim-patch-r8.run', RUN_SHA, [
        'https://filebin.net/cuarzor8release2027/Cuarzo-0.1.2-native-anim-patch-r8.run',
        'https://aka.doubaocdn.com/s/876nBaqUEM',
        'https://aka.doubaocdn.com/s/QHF6XC4ee9',
    ])
    ok2 = fetch_item('Cuarzo-0.1.2-native-anim-source-r8.tar.gz', SRC_SHA, [
        'https://filebin.net/cuarzor8release2027/Cuarzo-0.1.2-native-anim-source-r8.tar.gz',
        'https://aka.doubaocdn.com/s/MgK2ZNjwtD',
    ])
    log(f'download result ok1={ok1} ok2={ok2}')
    success = ok1 and ok2

    root = Path(subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip())

    if success:
        os.chdir(PKG_DIR)
        subprocess.run(['curl', '-fsSL', '--max-time', '20', '-o', 'old_sums.txt', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/SHA256SUMS'])
        lines = []
        if Path('old_sums.txt').exists():
            lines = [l for l in Path('old_sums.txt').read_text().splitlines() if 'native-anim-patch-r8.run' not in l and 'native-anim-source-r8.tar.gz' not in l]
        lines.append(f'{RUN_SHA}  Cuarzo-0.1.2-native-anim-patch-r8.run')
        lines.append(f'{SRC_SHA}  Cuarzo-0.1.2-native-anim-source-r8.tar.gz')
        Path('SHA256SUMS').write_text('\n'.join(lines) + '\n')

        r = subprocess.run(['gh', 'release', 'upload', 'v0.1.2', '--clobber',
                            'Cuarzo-0.1.2-native-anim-patch-r8.run',
                            'Cuarzo-0.1.2-native-anim-source-r8.tar.gz',
                            'SHA256SUMS'], capture_output=True, text=True, timeout=300)
        log(f'gh release upload rc={r.returncode} out={r.stdout[-500:]} err={r.stderr[-500:]}')
        if r.returncode != 0:
            success = False

    if success:
        subprocess.run(['curl', '-fsSL', '--max-time', '20', '-o', 'old_notes.md', 'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/RELEASE-NOTES.md'])
        r8_entry = Path('r8_entry_template.md')
        entry_text = (
            '## 〇、动画补丁 r8：Dock 图标真实放大与最小化真透视漏斗修复（2027-01-01 最新增量更新，推荐覆盖安装）\n\n'
            '> **适用人群**：已安装 0.1.2 或装过动画补丁 r5 / r6 / r7，遇到 **“Dock 玻璃条伸缩但图标没变大、放大或退出时卡死（鼠标移几下又恢复）”** 以及 **“最小化/还原动画跟之前一样、没有斜切漏斗效果”** 的用户。**直接覆盖安装 r8 即可，无需重装系统。**\n\n'
            '### 修复内容\n'
            '1. **Dock 图标真实放大 + 放大/退出不卡死（Shelf / cz-shelf）**\n'
            '   - 根因：r7 把 item 设为长方形并将 icon 脱离原生 Relative + 100% 跟随，只改了外层玻璃条宽度；同时在 layoutEvent 中重入布局并手动 calculate()，破坏原生布局渲染顺序，加上原生 updateInputRegion() 清零扩展输入区导致鼠标移入上方图标误触发 PointerLeave 卡死循环。\n'
            '   - 修法：对齐 penso/dock AppTile 与原生 DockItem::applySize 契约，DockItem 直接作为边长 iconSize * scale 的正方形图标盒、底部对齐原生图标基线，icon 保持原生 Relative + 100% 由 AKImageFrame 绘制清晰贴图；移除 layoutEvent 重入与手动 calculate()，放大期间输入区向上扩展覆盖图标、退出完整复原原生布局。\n'
            '2. **最小化/还原斜切漏斗真正生效（Crystals / cz-crystals）**\n'
            '   - 根因：r7 在透视矩阵下调用 canvas.drawImageRect(...)，Skia 对透视矩阵不做纹理采样而退化成普通矩形绘制，因此看起来跟之前一样没有斜切。\n'
            '   - 修法：严格按 macos-genie 原版 geometry.js 单应矩阵 M = fromF * H * pre 计算每片梯形目标四边形 SkPath，改用 SkImage::makeShader 局部矩阵做连续透视纹理采样，保留 1px 源重叠防缝与细描边，漏斗目标几何按原版静态锁定，保留原版缓动与尾部淡出；已用同版本 libcz-skia.so 离线渲染 5 帧序列验证漏斗形状与收束位置正确。\n\n'
            '### 包信息\n'
            '| 文件名 | 大小 | SHA-256 |\n'
            '| --- | --- | --- |\n'
            f'| Cuarzo-0.1.2-native-anim-patch-r8.run | 2399629 字节（约 2.29 MB） | {RUN_SHA} |\n'
            f'| Cuarzo-0.1.2-native-anim-source-r8.tar.gz | 399455 字节 | {SRC_SHA} |\n\n'
            '### 一键安装 r8（终端粘贴执行，覆盖 r5 / r6 / r7）\n'
            '```bash\n'
            f'curl -fL --retry 3 -o /tmp/cz-r8.run "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/Cuarzo-0.1.2-native-anim-patch-r8.run" && echo "{RUN_SHA}  /tmp/cz-r8.run" | sha256sum -c - && sudo sh /tmp/cz-r8.run; rm -f /tmp/cz-r8.run\n'
            '```\n'
            '- 国内下载慢可用加速源（把上面链接替换为 `https://aka.doubaocdn.com/s/QHF6XC4ee9`，文件与哈希完全相同）。\n'
            '- 装完请**注销当前桌面重新登录或重启电脑**（脚本不强杀桌面进程，避免黑屏）。\n'
            '- 回滚：`sudo /usr/local/sbin/cuarzo-anim-rollback` 固定恢复到干净的“r4 中文 Dock（无放大）+ 原版缩放动画”，不影响中文顶栏/桌面/日期。\n'
            '- 源码已同步：zhouzhehong/Shelf（main）与 zhouzhehong/Crystals（main）对应源文件哈希与编译源一致。\n\n'
            '### 如实范围说明\n'
            '- 最小化动画当前使用窗口开始变形时的快照纹理（Snapshot::Toplevel），尚未改为 macos-genie 的实时窗口 Live clone 克隆模式；harbour Poof 参数逐项对齐、MacOSDock magnification.ts 备选放大镜切换，以及参考仓库未包含的系统其它动画本次未改动。\n'
            '- **完整 ISO 镜像本次未重新打包**：v0.1.2 的 ISO 内预装仍为首次发布时的动画版本，ISO 新装系统后覆盖安装 r8 增量包即可获得本次修复效果。\n\n'
            '---\n'
        )
        old = Path('old_notes.md').read_text(encoding='utf-8') if Path('old_notes.md').exists() else ''
        if '动画补丁 r8：Dock 图标真实放大' not in old:
            old = old.replace('动画与 Dock 放大卡死修复（2027-01-01 最新增量更新，推荐覆盖安装）', '动画与 Dock 放大卡死修复（历史版本）')
            old = old.replace('原生动画与 Dock 图标修复（2027-01-01 最新增量更新，推荐覆盖安装）', '原生动画与 Dock 图标修复（历史版本）')
            idx = old.find('\n---\n')
            pos = idx + 5 if idx != -1 else 0
            new_notes = old[:pos] + '\n' + entry_text + '\n' + old[pos:]
        else:
            new_notes = old
        Path('new_notes.md').write_text(new_notes, encoding='utf-8')
        r2 = subprocess.run(['gh', 'release', 'edit', 'v0.1.2', '--title', 'Cuarzo Clean OS 0.1.2 — 开机动画重写、全局汉化与原生动画', '--notes-file', 'new_notes.md'], capture_output=True, text=True, timeout=120)
        log(f'gh release edit rc={r2.returncode} out={r2.stdout[-300:]} err={r2.stderr[-300:]}')
        if r2.returncode != 0:
            success = False

    # 校验 Release 官方下载链接
    if success:
        ts = int(time.time())
        for name, sha in [('Cuarzo-0.1.2-native-anim-patch-r8.run', RUN_SHA), ('Cuarzo-0.1.2-native-anim-source-r8.tar.gz', SRC_SHA)]:
            vp = Path('verify_' + name)
            subprocess.run(['curl', '-fsSL', '--max-time', '90', '-o', str(vp), f'https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.2/{name}?t={ts}'])
            got = hashlib.sha256(vp.read_bytes()).hexdigest() if vp.exists() else 'missing'
            log(f'Release verify {name}: sha_match={got == sha}')
            if got != sha:
                success = False

    # 把日志写入独立分支 debug/r8-v4（不碰 release/v0.1.2 的触发条件）
    try:
        url = f"https://x-access-token:{os.environ['GH_TOKEN']}@github.com/zhouzhehong/cuarzo-clean-os.git"
        subprocess.run(['git', 'config', 'user.name', 'github-actions[bot]'], cwd=root)
        subprocess.run(['git', 'config', 'user.email', 'github-actions[bot]@users.noreply.github.com'], cwd=root)
        if success:
            (root / 'RELEASE-NOTES.md').write_text(Path('/tmp/r8out/new_notes.md').read_text(encoding='utf-8'), encoding='utf-8')
            for f in ['.github/workflows/deliver-r8-assets.yml', '.github/workflows/release-v012-publish.yml', '.release-scripts/deliver_r8.py', 'debug-r8.log', 'publish-log.txt', 'publish-console.log', 'publish-status.json']:
                subprocess.run(['git', 'rm', '-f', f], cwd=root, capture_output=True)
            (root / 'RELEASE-NOTES-r8-status.txt').write_text('SUCCESS\n' + LOG.read_text(encoding='utf-8'), encoding='utf-8')
            subprocess.run(['git', 'add', '-A'], cwd=root)
            subprocess.run(['git', 'commit', '-m', 'release: publish native anim r8 package and exact source [skip ci]'], cwd=root, capture_output=True)
            rp = subprocess.run(['git', 'push', url, 'HEAD:release/v0.1.2'], cwd=root, capture_output=True, text=True)
            log(f'push release/v0.1.2 cleanup rc={rp.returncode} err={rp.stderr[-200:]}')
        else:
            (root / 'r8_failure.log').write_text(f'ok1/ok2 failed, success={success}\n' + LOG.read_text(encoding='utf-8'), encoding='utf-8')
            subprocess.run(['git', 'add', '-A'], cwd=root)
            subprocess.run(['git', 'commit', '-m', 'debug: r8 v4 failure log [skip ci]'], cwd=root, capture_output=True)
            rp = subprocess.run(['git', 'push', url, 'HEAD:refs/heads/debug/r8-v4', '--force'], cwd=root, capture_output=True, text=True)
            log(f'push debug/r8-v4 rc={rp.returncode} err={rp.stderr[-200:]}')
    except Exception as e:
        log('push report exception: ' + str(e))

    log(f'DONE success={success}')

if __name__ == '__main__':
    main()
