#!/usr/bin/env python3
"""把补丁负载目录打包成单文件 POSIX 自解压脚本 (.run)。
外层使用 gzip + tar（真机系统已自带 /usr/bin/gzip 与 tar，无 zstd 依赖）。
"""
import argparse
import io
import os
import tarfile
from pathlib import Path

SHELL_HEADER = r"""#!/bin/sh
# Cuarzo Clean OS v0.1.1 自解压增量补丁包
# 用法: sudo sh Cuarzo-0.1.1-boot-patch.run
#       如需改用终端文字登录框（tuigreet）: sudo sh Cuarzo-0.1.1-boot-patch.run --mode prompt
set -e

SELF="$0"
if [ ! -f "$SELF" ]; then
    echo "错误：找不到补丁文件自身 ($SELF)。请使用 'sudo sh ./Cuarzo-0.1.1-boot-patch.run' 方式运行。" >&2
    exit 1
fi

TMP_DIR="$(mktemp -d /tmp/cuarzo-patch.XXXXXX)" || { echo "无法创建临时解压目录"; exit 1; }
cleanup() {
    rm -rf "$TMP_DIR"
}
trap cleanup EXIT INT TERM

PAYLOAD_LINE=__PAYLOAD_LINE__

echo "正在解压 Cuarzo Clean OS v0.1.1 补丁包到临时目录..."
# 使用 tail 按行精确截断到二进制负载起始行，字节级原样透传给 gzip（避免文本工具破坏二进制）
tail -n +"$PAYLOAD_LINE" "$SELF" | gzip -dc | tar -xf - -C "$TMP_DIR"

if [ "${CUARZO_EXTRACT_ONLY:-0}" = "1" ]; then
    echo "仅解包模式完成，解包目录内容如下："
    ls -la "$TMP_DIR"
    ls -la "$TMP_DIR/debs" | head -n 15
    exit 0
fi

chmod 0755 "$TMP_DIR/cuarzo-patcher"
exec "$TMP_DIR/cuarzo-patcher" "$TMP_DIR" "$@"
__CUARZO_PAYLOAD_BELOW__
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--payload", required=True, help="负载目录（包含 debs/ kernel/ theme/ scripts_payload/ cuarzo-patcher）")
    ap.add_argument("--out", required=True, help="输出 .run 文件路径")
    args = ap.parse_args()

    payload = Path(args.payload)
    must_exist = [
        "debs",
        "kernel/linux-image-7.4.0-cuarzo2_0.1.1-1_amd64.deb",
        "theme/logo.png",
        "theme/track.png",
        "theme/fill.png",
        "theme/cuarzo.plymouth",
        "theme/cuarzo.script",
        "scripts_payload/cuarzo-autologin-session",
        "scripts_payload/cuarzo-login-mode",
        "cuarzo-patcher",
    ]
    for rel in must_exist:
        if not (payload / rel).exists():
            raise SystemExit(f"[FATAL] 负载目录缺少文件: {rel}")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for item in sorted(payload.iterdir(), key=lambda p: p.name):
            tf.add(str(item), arcname=item.name, recursive=True)
    tar_gz = buf.getvalue()

    prefix = SHELL_HEADER
    assert prefix.count("__PAYLOAD_LINE__") == 1
    line_no = prefix.count("\n") + 1
    prefix = prefix.replace("__PAYLOAD_LINE__", str(line_no))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(prefix.encode("utf-8"))
        f.write(tar_gz)
    os.chmod(out_path, 0o755)
    print(f"自解压补丁包已生成: {out_path} ({out_path.stat().st_size / 1024 / 1024:.2f} MB)")


if __name__ == "__main__":
    main()
