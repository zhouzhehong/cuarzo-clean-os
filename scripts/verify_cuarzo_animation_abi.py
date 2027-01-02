#!/usr/bin/env python3
"""Fail closed unless animation binaries match a target Cuarzo rootfs ABI."""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

EXPECTED_CRYSTALS_NEEDED = {
    "libcz-louvre", "libcz-ream", "libcz-core", "libcz-kay",
    "libcz-asset-broker", "libcz-heaven-compositor", "libcz-skia",
    "libcz-yoga", "libinput", "libsystemd", "libstdc++", "libm",
    "libgcc_s", "libc",
}


def read_needed(path: Path) -> list[str]:
    result = subprocess.run(
        ["readelf", "-d", str(path)],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    values = re.findall(r"\(NEEDED\).*Shared library: \[(.+?)\]", result.stdout)
    if not values:
        raise RuntimeError(f"{path}: no DT_NEEDED entries found")
    return values


def library_stem(soname: str) -> str:
    return soname.split(".so", 1)[0]


def check_symbols(rootfs: Path, binary: Path, name: str) -> None:
    root_copy = rootfs / "tmp" / "cuarzo-abi-check"
    root_copy.mkdir(parents=True, exist_ok=True)
    target_binary = root_copy / name
    shutil.copy2(binary, target_binary)
    target_binary.chmod(0o755)

    command = [
        "chroot", str(rootfs), "/usr/bin/ldd", "-r",
        f"/tmp/cuarzo-abi-check/{name}",
    ]
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT)
    output = result.stdout or ""
    print(f"--- ldd -r: {name} ---")
    print(output.rstrip())

    failures: list[str] = []
    for line in output.splitlines():
        if "not found" in line:
            failures.append(line.strip())
            continue
        match = re.search(r"undefined symbol:\s*([^,\s]+)", line)
        if match and match.group(1) != "__gmon_start__":
            failures.append(line.strip())

    if result.returncode != 0:
        failures.append(f"ldd exited with status {result.returncode}")
    if failures:
        raise RuntimeError(f"{name}: ABI resolution failed:\n  " + "\n  ".join(failures))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rootfs", required=True, type=Path)
    parser.add_argument("--built-dir", required=True, type=Path)
    args = parser.parse_args()

    rootfs = args.rootfs.resolve()
    built_dir = args.built_dir.resolve()
    if not (rootfs / "usr/bin/ldd").is_file():
        raise RuntimeError(f"target rootfs lacks /usr/bin/ldd: {rootfs}")
    if not (rootfs / "bin/sh").exists():
        raise RuntimeError(f"target rootfs lacks /bin/sh: {rootfs}")

    for name in ("cz-crystals", "cz-shelf"):
        original = rootfs / "usr/bin" / name
        built = built_dir / name
        if not original.is_file() or not built.is_file():
            raise RuntimeError(f"missing original or built binary: {original}, {built}")

        old_needed = sorted(read_needed(original))
        new_needed = sorted(read_needed(built))
        if old_needed != new_needed:
            old_only = sorted(set(old_needed) - set(new_needed))
            new_only = sorted(set(new_needed) - set(old_needed))
            raise RuntimeError(
                f"{name}: DT_NEEDED differs from the target binary.\n"
                f"  removed: {old_only}\n  added: {new_only}\n"
                f"  target: {old_needed}\n  built:  {new_needed}"
            )

        if name == "cz-crystals":
            stems = {library_stem(x) for x in new_needed}
            if stems != EXPECTED_CRYSTALS_NEEDED:
                raise RuntimeError(
                    "cz-crystals DT_NEEDED is outside the approved target ABI.\n"
                    f"  unexpected/missing stems: "
                    f"{sorted(stems ^ EXPECTED_CRYSTALS_NEEDED)}\n"
                    f"  actual: {new_needed}"
                )
            forbidden = [x for x in new_needed
                         if x.startswith(("libcz-settings.so", "libcz-xdgkit.so"))]
            if forbidden:
                raise RuntimeError(f"forbidden Cuarzo libraries linked: {forbidden}")

        print(f"PASS: {name} DT_NEEDED matches target: {new_needed}")
        check_symbols(rootfs, built, name)

    shutil.rmtree(rootfs / "tmp" / "cuarzo-abi-check", ignore_errors=True)
    print("ABI_GATE=PASS (0 unresolved symbols; __gmon_start__ ignored)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ABI_GATE=FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
