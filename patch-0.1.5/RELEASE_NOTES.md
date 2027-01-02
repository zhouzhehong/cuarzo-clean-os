## Cuarzo Clean OS 0.1.5 — Genie 窗口最小化 + Dock 悬停波浪放大（ABI 真机兼容修复版）

> ⚠️ **重要提醒：请勿安装旧 Release `v0.1.3` 中的 `cuarzo-animation-patch_0.1.3_amd64.run`！**
> `0.1.3` 版本的二进制多依赖了 12 月 31 日装机系统里没有的 `libcz-settings.so.0` 及一批新版 `CZConfig*` 符号，装上后桌面合成器启动即退出导致黑屏，且旧安装器还会自动重启。

### 本版本（0.1.5）修复内容

1. **动画效果完整保留**：保留 ChatGPT 编写的 Genie 双阶段条带最小化/恢复变形（`MinimizeAnimation` + `CanvasNode`）与 Dock 正弦波浪悬停放大（Peak 1.32、中心位移补偿、`m_magnificationAnim`）代码逻辑（源码差异见本 Release 附件源码包及分支 `fix/abi-safe-patch-0.1.5` 下的 `.patch` 文件）。
2. **换回与真机 12 月 31 日系统库匹配的源码基线编译（根治黑屏）**：
   - Crystals：`7b3e26e2ee8a5969c47ab9e81e37f8c1bcb6be78`（2026-12-30，原版本身就不依赖 `cz-settings`）。
   - Shelf：`00cf058cc9b18632e34d1d1bb31bd7eb063c3b62`（2026-12-30）。
   - 新二进制 `DT_NEEDED` 与原版完全一致（`cz-crystals` 14 项、`cz-shelf` 13 项），不含 `libcz-settings`。
3. **安装器内置防黑屏安全机制（`.run` 后缀，包版本 `0.1.5-1`）**：
   - **装前本机检查**：替换前先在本机运行环境对临时目录里的新文件执行 `ldd -r` 检查，缺库/缺符号立即退出（退出码 15/16），**不改动 `/usr/bin` 下任何文件**。
   - **自动清理旧补丁状态**：若系统还残留 `0.1.3` 旧包的 dpkg 登记记录（包括已手动用备份文件盖回 `/usr/bin` 但未 `dpkg -r` 的情况），自动先卸载旧包、清理重定向记录，再干净安装。
   - **装后复检自动回滚**：安装后再检查一次 `/usr/bin` 下的实际文件，不过自动回滚。
   - **绝不自动重启**：安装完成后由你手动重启电脑生效。

### 验证记录

- 65 + 19 共 84 个源文件全量编译通过。
- 在装有真机 12 月 31 日原版 `libcz` 库的测试系统中：本包两个新文件 `ldd -r` 与加载器 `LD_BIND_NOW=1` 全符号绑定均退出码 0；旧 `0.1.3` 二进制在同一环境精确复现 `libcz-settings.so.0: cannot open shared object file`（退出码 127）。
- 安装器四项流程测试全部通过：纯净安装、卸载恢复、模拟当前残留旧包状态直接覆盖安装、坏包拦截且原文件零改动。

### 安装方法（桌面终端复制一整行回车）

```bash
curl -fL "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.5/cuarzo-animation-patch_0.1.5_amd64.run" -o /tmp/cuarzo-anim-0.1.5.run && sudo bash /tmp/cuarzo-anim-0.1.5.run
```

- 中途如提示密码，输入开机密码回车即可（输入时屏幕不显示字符是正常的）。
- 看到 **`[5/5] 安装完成！`** 后，保存好手头工作，**手动重启电脑**即可看到动画效果。

### 卸载恢复原版

```bash
sudo dpkg -r cuarzo-animation-patch
```

### 文件校验（SHA-256）

- `cuarzo-animation-patch_0.1.5_amd64.run`：`3b02360cf4062fd8e01442737a0b188a7ccdeff018ff09f07432dfe4393afffe`
