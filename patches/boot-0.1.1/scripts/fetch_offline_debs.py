#!/usr/bin/env python3
"""下载补丁所需的 Debian 13 离线依赖闭包（不含推荐包），严格校验 SHA256。
只拉 plymouth、dosfstools、e2fsprogs、cracklib-runtime、wamerican 所需依赖，不拉 GTK/GNOME。
"""
import argparse
import gzip
import hashlib
import io
import lzma
import os
import re
import sys
import urllib.request
from pathlib import Path

DEBIAN_URL = "https://deb.debian.org/debian"
SUITE = "trixie"
ARCH = "amd64"

# 目标安装包
SEEDS = [
    "plymouth",
    "dosfstools",
    "e2fsprogs",
    "cracklib-runtime",
    "wamerican",
]


def fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Cuarzo-Patch-Builder/0.1.1"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def parse_packages(data: bytes):
    txt = data.decode("utf-8", errors="replace")
    pkgs = {}
    for block in txt.split("\n\n"):
        if not block.strip():
            continue
        entry = {}
        cur_key = None
        for line in block.splitlines():
            if line.startswith(" ") and cur_key:
                entry[cur_key] += " " + line.strip()
            elif ": " in line:
                cur_key, val = line.split(": ", 1)
                entry[cur_key] = val
        name = entry.get("Package")
        if not name:
            continue
        # 同名包可能存在多个版本，保留版本较高者（简单取后面覆盖前面在 Packages 排序中通常是新版本在前，稳妥用 Version 比较）
        if name not in pkgs:
            pkgs[name] = entry
        else:
            # Debian 仓库 Packages 默认新版在前；保留先出现的版本（即候选版本）
            pass
    return pkgs


def split_dep_group(dep_field: str):
    """把 Depends 字段拆成 OR 组，每组是 [(name, alt_constraint), ...]"""
    out = []
    if not dep_field:
        return out
    for group in dep_field.split(","):
        group = group.strip()
        if not group:
            continue
        alts = []
        for alt in group.split("|"):
            alt = alt.strip()
            m = re.match(r"^([a-z0-9][a-z0-9+.-]*(?::[a-z0-9]+)?)\s*(?:\([^)]*\))?", alt)
            if m:
                pkg = m.group(1).split(":")[0]
                alts.append(pkg)
        if alts:
            out.append(alts)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="输出 .deb 存放目录")
    ap.add_argument("--base-packages", required=True, help="当前 ISO 已安装包列表文件")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    base_set = set(Path(args.base_packages).read_text().split())
    # 注意：e2fsprogs / cracklib-runtime 等即使基线里部分同名库已装，多架构虚拟包名也精确匹配
    pkgs = parse_packages(lzma.decompress(fetch_bytes(f"{DEBIAN_URL}/dists/{SUITE}/main/binary-{ARCH}/Packages.xz")))

    needed = set()
    queue = list(SEEDS)

    def already_satisfied(pkg_name: str) -> bool:
        if pkg_name in base_set:
            return True
        # 虚拟包（Provides）满足检查
        return False

    # 预构建 Provides 映射
    provides = {}
    for name, entry in pkgs.items():
        for grp in split_dep_group(entry.get("Provides", "")):
            for alt in grp:
                provides.setdefault(alt, set()).add(name)

    while queue:
        pkg = queue.pop(0)
        if pkg in needed or pkg.startswith("<") or pkg.endswith(":any"):
            continue
        pkg_clean = pkg.split(":")[0]
        if already_satisfied(pkg_clean):
            continue
        if pkg_clean in provides and pkg_clean not in pkgs:
            # 是虚拟包，交给真实提供者解析
            for real in sorted(provides[pkg_clean]):
                queue.append(real)
            continue
        if pkg_clean not in pkgs:
            print(f"[FATAL] 包在 Debian {SUITE} 索引里找不到: {pkg_clean}", file=sys.stderr)
            sys.exit(2)
        needed.add(pkg_clean)
        entry = pkgs[pkg_clean]
        deps = entry.get("Pre-Depends", "") + "," + entry.get("Depends", "")
        deps = deps.strip(",")
        for grp in split_dep_group(deps):
            # 选择一个可满足的候选：若组里有包已在基线，则这组已被基线满足，不用下载任何包
            if any(already_satisfied(a) for a in grp):
                continue
            # 若组里已有在 needed 中的，也不用下
            if any(a in needed for a in grp):
                continue
            # 否则挑第一个真实存在的包加入队列
            chosen = None
            for cand in grp:
                if cand in pkgs:
                    chosen = cand
                    break
                if cand in provides:
                    chosen = sorted(provides[cand])[0]
                    break
            if chosen:
                queue.append(chosen)
            else:
                print(f"[WARN] 依赖组 {grp} 没有找到候选包", file=sys.stderr)

    print(f"闭包计算完成：共需额外下载 {len(needed)} 个包：{sorted(needed)}")

    total_bytes = 0
    manifest_lines = []
    for name in sorted(needed):
        entry = pkgs[name]
        filename = entry["Filename"]
        sha256 = entry["SHA256"]
        size = int(entry["Size"])
        url = f"{DEBIAN_URL}/{filename}"
        dest = out_dir / os.path.basename(filename)
        print(f"  下载 {name} ({size/1024:.1f} KB) ...")
        blob = fetch_bytes(url)
        digest = hashlib.sha256(blob).hexdigest()
        if digest != sha256:
            print(f"[FATAL] SHA256 不匹配: {name} 期望 {sha256} 实际 {digest}", file=sys.stderr)
            sys.exit(3)
        dest.write_bytes(blob)
        total_bytes += size
        manifest_lines.append(f"{sha256}  {dest.name}")

    (out_dir / "SHA256SUMS").write_text("\n".join(manifest_lines) + "\n")
    print(f"全部下载并校验通过！总大小 {total_bytes / 1024 / 1024:.2f} MB")
    print("断言检查：本闭包不应包含 GTK 或 GNOME 桌面库")
    forbidden = [n for n in needed if n.startswith("libgtk-") or n.startswith("gnome-") or n == "lightdm"]
    if forbidden:
        print(f"[FATAL] 意外引入了重型依赖: {forbidden}", file=sys.stderr)
        sys.exit(4)


if __name__ == "__main__":
    main()
