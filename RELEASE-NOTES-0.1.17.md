# Cuarzo 动画与桌面补丁 0.1.17 更新日志

本 Release 提供可直接安装的完整补丁包、对应修改源码包、独立标准 patch 与 SHA256 校验文件，并对开源社区完整公开对应源码。

## 快速安装（一行命令，自动下载、校验指纹并安装）

在 Cuarzo Clean OS 终端执行（安装前自动在本机做 `ldd -r` 依赖符号检查，不通过绝不替换原文件）：

```bash
T=$(mktemp /tmp/cz-anim.XXXXXX.run) && curl -fL --retry 3 -o "$T" "https://github.com/zhouzhehong/cuarzo-clean-os/releases/download/v0.1.17-anim-patch/cuarzo-animation-patch_0.1.17_amd64.run" && echo "59f86aa922e01b5b56e5ae0c43b499c4468c6db811f13eeac5a5ea61ee617bf2  $T" | sha256sum -c - && sudo sh "$T"; rm -f "$T"
```

安装后请保存手头工作并重启一次电脑，使合成器、Dock 与桌面全部加载新版文件。

## 卸载恢复原版

```bash
sudo dpkg -r cuarzo-animation-patch
```

卸载会自动移除 `dpkg-divert` 重定向并恢复 `/usr/bin/` 下的三个原版二进制（`cz-crystals`、`cz-shelf`、`cz-desk`）。

## 本次更新内容

1. **桌面图标双击原生放大淡出闪光**（由桌面组件 `cz-desk` 自带的原厂 `animateOpening` 实现）：
   - 图标以自身中心为基准从 1 倍放大至 4.5 倍（`OutCubic` 缓动），在 200 ms 内按 `(1-t)^3` 曲线淡出。
   - 每次双击均生效（无论窗口是新打开还是已经开着）。
   - 闪光节点在动画结束后自动销毁，不常驻内存、不创建额外后台进程或子窗口。
2. **窗口在桌面原地直接打开**：桌面图标打开窗口时不再从图标位置飞行或缩放窗口，不触发最小化沙漏漏斗动画。
3. **保留已验证的底层与 Dock 组件**：
   - `cz-crystals`（构建 SHA256 `578f6845fe38b96f8344b9f1f1accdf32614a56a01f6f2fc0d112da05aa7ee1e`）：保留 Dock 沙漏最小化动画防「鬼畜」修复（固定漏斗起点与方向、快照烘焙完成前不隐藏窗口、同窗口 600 ms 内防重触发）。
   - `cz-shelf`（固定构建 SHA256 `ba66c2f5a65a157b6107eb7929b5e655bde964cc0a1c09c9d9ba2c901bfec047`）：保留 Dock 波浪与稳定性修复。
   - `cz-desk`（SHA256 `b3dcdf82a5eaf90a0897eb68bd4754711973d8e60b446ed6c1b3ba75c5a3b003`）：保留全部 152 条中文界面词条，使用全套统一的 9 模块头文件编译，消除此前混用头文件导致的 ABI 错位段错误。

## 关于 0.1.16 包故障的说明

- 旧版 `0.1.16` 包内重编的 `cz-desk` 因编译时混用了两套不同版本的 CZ 头文件，造成类成员偏移 ABI 不一致，在真机上出现启动即段错误（`status=11/SEGV`）循环重启，表现为壁纸变黑、桌面图标消失与 Dock 闪烁。
- 本版 `0.1.17` 已使用统一匹配的 `hdr_src` 头文件套件重编并通过本机真启动测试，**请勿再使用 0.1.16 安装包**。
- 图标闪光也不再将 GPU 纹理图标跨进程导出像素发送给合成器（避免 GPU 图像 `peekPixels`/`makeRasterImage` 兼容性问题），改由桌面原生组件直接绘制。

## 源码与版权索引（对开源社区负责）

- 合成器 `Crystals` 修改源码分支：https://github.com/zhouzhehong/Crystals/tree/cuarzo-anim-0.1.17
- 桌面 `Desk` 修改源码分支：https://github.com/zhouzhehong/Desk/tree/cuarzo-anim-0.1.17
- 本仓库发布分支：`release/anim-patch-0.1.17`
- Release 资产说明：
  - `cuarzo-animation-patch_0.1.17_amd64.run`：自解压完整安装包（含本机安装前符号自检与原版备份）。
  - `cuarzo-animation-patch-0.1.17-source.tar.gz`：完整修改后源文件快照、标准 patch、README 与更新日志。
  - `crystals-0.1.17.patch`、`desk-0.1.17.patch`：独立标准 unified diff 补丁，方便直接审阅或应用到对应源码树。
  - `SHA256SUMS.txt`：安装包与源码包的 SHA256 校验清单。

## 编译基线与合并提示

- 补丁对应 Cuarzo Clean OS 0.1.2 出厂预编译二进制所对应的源码基线。上游 `main` 分支中 `MinimizeAnimation.cpp/.h` 与 `Background.cpp` 后续已有演进，请用 `git apply --3way` 做三方合并，勿拿旧基线整文件硬覆盖上游最新代码。
- 编译 `Desk` 时必须使用与系统运行时 `libcz-*` ABI 匹配的统一头文件套件，严禁混用不同版本 `Core` 与其他模块头文件。

## 验证状态与已知边界

- 已通过本机真实合成器（嵌套 Wayland 后端 + CPU 光栅后端）连续运行测试，桌面、Dock、合成器 30~40 秒零崩溃。
- 安装/卸载回滚已在 Debian chroot 环境闭环验证，卸载后原版二进制 SHA256 与安装前完全一致。
- 保留全部 152 条中文界面翻译；图标闪光参数与上游原厂常量 `DESK_OPEN_ZOOM_MS=200`、`DESK_OPEN_ZOOM_SCALE=4.5` 一致。

## 版权与致谢

- 上游代码来自 CuarzoSoftware 开源项目（Crystals、Desk 等），遵循其原始开源许可证与版权声明。
- 动画行为对齐 macOS 图标打开反馈与 Cuarzo 原生参数设计，感谢上游作者与开源社区。