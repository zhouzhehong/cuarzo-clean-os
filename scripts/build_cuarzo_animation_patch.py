#!/usr/bin/env python3
"""Build the native Cuarzo Genie + Dock wave overlay against pinned upstream sources."""
from __future__ import annotations
import argparse
import hashlib
import os
import shutil
import subprocess
import tempfile
import tarfile
from pathlib import Path

SHELF_SHA = "6b19324109a903814b3ea68212cba8882f21b2b7"
CRYSTALS_SHA = "9e1b37959689f2d14102bb45ea931f033eb1d92a"
PATCH_VERSION = "0.1.4-1"
PATCH_DEB = f"cuarzo-animation-patch_{PATCH_VERSION}_amd64.deb"
PATCH_RUN = "cuarzo-animation-patch_0.1.4_amd64.run"
REPO = "zhouzhehong/cuarzo-clean-os"
RELEASE_TAG = "v0.1.4"


def run(args: list[str], *, cwd: Path | None = None) -> str:
    print("[animation-patch] RUN:", " ".join(map(str, args)), flush=True)
    p = subprocess.run(args, cwd=cwd, check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.stdout:
        print(p.stdout[-16000:], flush=True)
    if p.returncode:
        raise RuntimeError(f"Command failed with exit code {p.returncode}: {' '.join(map(str, args))}")
    return p.stdout


def chroot(root: Path, command: str) -> str:
    return run(["sudo", "chroot", str(root), "/bin/bash", "-lc", command])


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def clone_at(repo: str, sha: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    run(["git", "init", str(dest)])
    run(["git", "-C", str(dest), "remote", "add", "origin", f"https://github.com/CuarzoSoftware/{repo}.git"])
    run(["git", "-C", str(dest), "fetch", "--depth=1", "origin", sha])
    run(["git", "-C", str(dest), "checkout", "--detach", "FETCH_HEAD"])
    actual = run(["git", "-C", str(dest), "rev-parse", "HEAD"]).strip()
    if actual != sha:
        raise RuntimeError(f"Pinned source mismatch for {repo}: expected {sha}, got {actual}")


def replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected exactly one source anchor for {label}; found {count}")
    return text.replace(old, new, 1)


def patch_shelf(shelf: Path) -> None:
    h = shelf / "src/Nodes/DockItem.h"
    s = h.read_text(encoding="utf-8")
    s = replace_once(
        s,
        "    void setMetrics(const DockMetrics &metrics) noexcept;\n",
        "    void setMetrics(const DockMetrics &metrics) noexcept;\n\n    /// Independent hover magnification and the additional gap following this tile.\n    void setMagnification(SkScalar scale, SkScalar extraGap) noexcept;\n",
        "DockItem magnification API",
    )
    s = replace_once(
        s,
        "    DockMetrics m_metrics { DockMetrics::Make(DOCK_TILE_SIZE_DEFAULT) };\n",
        "    DockMetrics m_metrics { DockMetrics::Make(DOCK_TILE_SIZE_DEFAULT) };\n    SkScalar m_magnification { 1.f }, m_magnifiedGap { 0.f };\n",
        "DockItem magnification state",
    )
    h.write_text(s, encoding="utf-8")

    cpp = shelf / "src/Nodes/DockItem.cpp"
    s = cpp.read_text(encoding="utf-8")
    s = replace_once(
        s,
        "void DockItem::setItemScale(SkScalar scale) noexcept\n{\n",
        "void DockItem::setMagnification(SkScalar scale, SkScalar extraGap) noexcept\n{\n    scale = std::clamp(scale, 1.f, 2.f);\n    if (std::fabs(scale - m_magnification) < 0.0001f && std::fabs(extraGap - m_magnifiedGap) < 0.0001f)\n        return;\n    m_magnification = scale;\n    m_magnifiedGap = extraGap;\n    applySize();\n}\n\nvoid DockItem::setItemScale(SkScalar scale) noexcept\n{\n",
        "DockItem magnification implementation",
    )
    s = replace_once(
        s,
        "    const SkScalar tile { m.tile * m_scale };\n",
        "    const SkScalar tile { m.tile * m_scale * m_magnification };\n",
        "DockItem effective tile size",
    )
    s = replace_once(
        s,
        "    layout().setMargin(YGEdgeRight, -(1.f - m_scale) * m.spacing);\n",
        "    layout().setMargin(YGEdgeRight, -(1.f - m_scale) * m.spacing + m_magnifiedGap);\n",
        "DockItem magnified spacing",
    )
    cpp.write_text(s, encoding="utf-8")

    h = shelf / "src/Surfaces/Dock.h"
    s = h.read_text(encoding="utf-8")
    s = replace_once(
        s,
        "    void itemHoverChanged(DockItem &item, bool hovered) noexcept;\n",
        "    void itemHoverChanged(DockItem &item, bool hovered) noexcept;\n    void setMagnificationTarget(bool enabled) noexcept;\n    void updateMagnification() noexcept;\n    void resetMagnification() noexcept;\n    void captureMagnificationItems() noexcept;\n",
        "Dock magnification methods",
    )
    s = replace_once(
        s,
        "    // Launch feedback, by app id.\n",
        "    struct MagnificationItem { DockItem *item { nullptr }; SkScalar left { 0.f }, right { 0.f }; };\n    std::vector<MagnificationItem> m_magnificationItems;\n    SkScalar m_magnificationAmount { 0.f }, m_magnificationFrom { 0.f }, m_magnificationTo { 0.f };\n    SkScalar m_magnificationPointer { 0.f };\n    CZLinearAnimation m_magnificationAnim;\n\n    // Launch feedback, by app id.\n",
        "Dock magnification state",
    )
    h.write_text(s, encoding="utf-8")

    cpp = shelf / "src/Surfaces/Dock.cpp"
    s = cpp.read_text(encoding="utf-8")
    s = replace_once(
        s,
        "    setBlurMaterial(MBlurMaterial::Dock);\n",
        "    setBlurMaterial(MBlurMaterial::Dock);\n\n    // Hover magnification is independent of DockItem's add/remove scale animation.\n    m_magnificationAnim.setDuration(136);\n    m_magnificationAnim.onUpdate.subscribe(this, [this](CZAnimation *a){\n        const SkScalar t { SkScalar(a->value()) };\n        const SkScalar eased { 0.5f - 0.5f * std::cos(SK_ScalarPI * t) };\n        m_magnificationAmount = m_magnificationFrom + (m_magnificationTo - m_magnificationFrom) * eased;\n        updateMagnification();\n    });\n    m_magnificationAnim.onFinish.subscribe(this, [this](CZAnimation*){\n        m_magnificationAmount = m_magnificationTo;\n        updateMagnification();\n        if (m_magnificationTo <= 0.f)\n            resetMagnification();\n    });\n",
        "Dock magnification animation initialization",
    )
    s = replace_once(
        s,
        "void Dock::hide() noexcept\n{\n    // Kept while Exposé shows (see setExposeShown())\n",
        "void Dock::hide() noexcept\n{\n    setMagnificationTarget(false);\n    // Kept while Exposé shows (see setExposeShown())\n",
        "Dock hide resets magnification",
    )
    s = replace_once(
        s,
        "    for (auto &item : m_appItems)\n        item->setMetrics(m);\n",
        "    resetMagnification();\n\n    for (auto &item : m_appItems)\n        item->setMetrics(m);\n",
        "Dock metrics reset",
    )
    s = replace_once(
        s,
        "void Dock::rebuildItems() noexcept\n{\n    // Not while an app is being dragged (its item must survive): rebuilt when the drag ends.\n",
        "void Dock::rebuildItems() noexcept\n{\n    resetMagnification();\n    // Not while an app is being dragged (its item must survive): rebuilt when the drag ends.\n",
        "Dock rebuild resets magnification",
    )
    s = replace_once(
        s,
        "        if (m_pointerInside && m_progress == 0.0 && !m_slide.isRunning())\n            m_showTimer.start(DOCK_SHOW_DELAY_MS);\n        break;\n",
        "        if (m_pointerInside && m_progress == 0.0 && !m_slide.isRunning())\n            m_showTimer.start(DOCK_SHOW_DELAY_MS);\n        if (m_pointerInside && m_progress >= 1.0 && !m_slide.isRunning())\n        {\n            const SkIRect row { apps.worldRect() };\n            if (pos.x() >= row.left() - 12 && pos.x() <= row.right() + 12 &&\n                pos.y() >= row.top() - 24 && pos.y() <= row.bottom() + 24)\n            {\n                if (m_magnificationItems.empty())\n                    captureMagnificationItems();\n                m_magnificationPointer = pos.x();\n                setMagnificationTarget(true);\n                updateMagnification();\n            }\n            else\n                setMagnificationTarget(false);\n        }\n        else\n            setMagnificationTarget(false);\n        break;\n",
        "Dock pointer move magnification trigger",
    )
    s = replace_once(
        s,
        "        m_pointerInside = false;\n        m_showTimer.stop();\n        hideLabels();\n",
        "        m_pointerInside = false;\n        setMagnificationTarget(false);\n        m_showTimer.stop();\n        hideLabels();\n",
        "Dock pointer leave magnification reset",
    )
    s = replace_once(
        s,
        "void Dock::startDrag(DockItem &item, const CZPointerButtonEvent &press) noexcept\n{\n",
        "void Dock::startDrag(DockItem &item, const CZPointerButtonEvent &press) noexcept\n{\n    resetMagnification();\n",
        "Dock drag resets magnification",
    )

    anchor = "void Dock::itemHoverChanged(DockItem &item, bool hovered) noexcept\n{\n"
    methods = r'''void Dock::captureMagnificationItems() noexcept
{
    resetMagnification();
    // AKScene calculates Yoga layout during render(); use the latest worldRect() from that pass.

    const auto add = [this](DockItem *item) {
        if (!item || item->itemScale() <= 0.01f)
            return;
        const SkIRect r { item->worldRect() };
        if (r.width() <= 0 || r.height() <= 0)
            return;
        m_magnificationItems.push_back({ item, SkScalar(r.left()), SkScalar(r.right()) });
    };

    add(m_deskItem.get());
    add(m_launchpadItem.get());
    for (auto &item : m_appItems)
        add(item.get());

    std::stable_sort(m_magnificationItems.begin(), m_magnificationItems.end(),
        [](const MagnificationItem &a, const MagnificationItem &b){ return a.left < b.left; });
}

void Dock::resetMagnification() noexcept
{
    m_magnificationAnim.pause();
    m_magnificationAmount = m_magnificationFrom = m_magnificationTo = 0.f;
    m_magnificationPointer = 0.f;
    for (auto &entry : m_magnificationItems)
        if (entry.item)
            entry.item->setMagnification(1.f, 0.f);
    m_magnificationItems.clear();
    apps.layout().setPosition(YGEdgeLeft, 0.f);
}

void Dock::setMagnificationTarget(bool enabled) noexcept
{
    if (enabled && (menuOpen() || reordering() || divider.dragging() || m_progress < 1.0 || m_slide.isRunning()))
        enabled = false;

    const SkScalar target { enabled ? 1.f : 0.f };
    if (std::fabs(target - m_magnificationTo) < 0.0001f && m_magnificationAnim.isRunning())
        return;
    if (std::fabs(target - m_magnificationAmount) < 0.0001f && !m_magnificationAnim.isRunning())
    {
        if (!enabled)
            resetMagnification();
        return;
    }

    if (enabled && m_magnificationItems.empty())
        captureMagnificationItems();
    if (m_magnificationItems.empty())
        return;

    m_magnificationAnim.pause();
    m_magnificationFrom = m_magnificationAmount;
    m_magnificationTo = target;
    const SkScalar change { std::fabs(m_magnificationTo - m_magnificationFrom) * m_metrics.tile };
    const UInt32 duration { UInt32(std::floor(1.f + 42.f * std::log(1.f + change / 2.f))) };
    m_magnificationAnim.setDuration(std::max<UInt32>(1, duration));
    m_magnificationAnim.reset();
}

void Dock::updateMagnification() noexcept
{
    if (m_magnificationItems.empty())
        return;

    constexpr SkScalar Peak { 1.32f };
    const SkScalar tile { m_metrics.tile };
    const SkScalar radius { 3.f * tile };
    const SkScalar amplitude { (Peak - 1.f) * tile * m_magnificationAmount / (2.f * std::sin(SK_ScalarPI / 12.f)) };
    const auto displacement = [this, radius, amplitude](SkScalar x) {
        const SkScalar t { std::clamp((x - m_magnificationPointer) / radius, -1.f, 1.f) };
        return amplitude * std::sin(t * SK_ScalarPI * 0.5f);
    };
    const auto warp = [&displacement](SkScalar x){ return x + displacement(x); };

    for (size_t i = 0; i < m_magnificationItems.size(); i++)
    {
        auto &entry { m_magnificationItems[i] };
        if (!entry.item)
            continue;
        const SkScalar width { std::max(1.f, entry.right - entry.left) };
        const SkScalar newLeft { warp(entry.left) };
        const SkScalar newRight { warp(entry.right) };
        const SkScalar scale { std::clamp((newRight - newLeft) / width, 1.f, Peak) };
        SkScalar extraGap { 0.f };
        if (i + 1 < m_magnificationItems.size())
        {
            const auto &next { m_magnificationItems[i + 1] };
            const SkScalar oldGap { std::max(0.f, next.left - entry.right) };
            const SkScalar newGap { std::max(0.f, warp(next.left) - newRight) };
            extraGap = newGap - oldGap;
        }
        entry.item->setMagnification(scale, extraGap);
    }

    // Keep the app group visually centred while the two ends expand by different amounts.
    const auto &first { m_magnificationItems.front() };
    const auto &last { m_magnificationItems.back() };
    apps.layout().setPosition(YGEdgeLeft, (displacement(first.left) + displacement(last.right)) * 0.5f);
}

'''
    s = replace_once(s, anchor, methods + anchor, "Dock magnification methods")
    cpp.write_text(s, encoding="utf-8")


def patch_crystals(crystals: Path) -> None:
    h = crystals / "src/Effects/MinimizeAnimation.h"
    s = h.read_text(encoding="utf-8")
    s = replace_once(s, "#include <AK/Nodes/AKImage.h>\n", "#include <Capture/CanvasNode.h>\n#include <Ream/RImage.h>\n#include <CZ/skia/core/SkCanvas.h>\n#include <vector>\n", "Genie CanvasNode includes")
    s = replace_once(
        s,
        "    SkRect dockRect() const noexcept;\n",
        "    SkRect dockRect() const noexcept;\n    void drawGenie(SkCanvas &canvas, SkISize size) noexcept;\n\n    struct GenieStrip { SkPoint source[4]; SkPoint target[4]; };\n",
        "Genie renderer declarations",
    )
    s = replace_once(
        s,
        "    SkIRect m_margins {};   // The decorations' shadow around the window in the image (LTRB)\n    AKImage m_node;\n",
        "    SkIRect m_margins {};   // The decorations' shadow around the window in the image (LTRB)\n    std::shared_ptr<RImage> m_image;\n    Int32 m_imageScale { 1 };\n    SkRect m_imageRect {};\n    SkRect m_drawBounds {};\n    std::vector<GenieStrip> m_strips;\n    Float64 m_progress { 0.0 };\n    CanvasNode m_node;\n",
        "Genie renderer state",
    )
    h.write_text(s, encoding="utf-8")

    cpp = crystals / "src/Effects/MinimizeAnimation.cpp"
    s = cpp.read_text(encoding="utf-8")
    s = replace_once(s, "    m_node.enableAutoDamage(true);\n", "", "remove AKImage-only damage API")
    s = replace_once(
        s,
        "#include <Core/CZEase.h>\n",
        "#include <Core/CZEase.h>\n#include <CZ/skia/core/SkMatrix.h>\n#include <CZ/skia/core/SkPath.h>\n#include <CZ/skia/core/SkImage.h>\n#include <algorithm>\n#include <cmath>\n#include <utility>\n",
        "Genie Skia includes",
    )
    s = replace_once(
        s,
        "// Timing modeled after the macOS \"Scale\" minimize effect.\nstatic constexpr UInt32 DurationMs { 420 };\n",
        "// Two-stage Genie timing: the leading edge arrives before the trailing edge.\nstatic constexpr UInt32 MinimizeDurationMs { 560 };\nstatic constexpr UInt32 RestoreDurationMs { 480 };\nstatic constexpr Int32 GenieStrips { 128 };\n",
        "Genie timing constants",
    )
    s = replace_once(s, "    m_anim(DurationMs,\n", "    m_anim(minimizing ? MinimizeDurationMs : RestoreDurationMs,\n", "Genie animation duration")
    s = replace_once(
        s,
        "    m_node.setVisible(false);\n    m_node.layout().setPositionType(YGPositionTypeAbsolute);\n",
        "    m_node.setVisible(false);\n    m_node.onDraw = [this](SkCanvas &canvas, SkISize size){ drawGenie(canvas, size); };\n    m_node.layout().setPositionType(YGPositionTypeAbsolute);\n",
        "Genie CanvasNode draw callback",
    )
    s = replace_once(
        s,
        "    m_node.setImage(image);\n    m_node.setVisible(true);\n",
        "    m_image = std::move(image);\n    m_imageRect = SkRect::MakeLTRB(m_window.left() - m_margins.left(),\n                                    m_window.top() - m_margins.top(),\n                                    m_window.right() + m_margins.right(),\n                                    m_window.bottom() + m_margins.bottom());\n    m_node.setVisible(true);\n",
        "Genie snapshot storage",
    )
    s = replace_once(
        s,
        "    const Int32 scale { std::max(1, Int32(std::ceil(output.scale()))) };\n    Snapshot::Blur backdrop;\n",
        "    const Int32 scale { std::max(1, Int32(std::ceil(output.scale()))) };\n    m_imageScale = scale; // Snapshot pixels are output-scale pixels; animation geometry is logical.\n    Snapshot::Blur backdrop;\n",
        "Genie snapshot pixel scale",
    )

    old_update = '''void MinimizeAnimation::update(Float64 t) noexcept
{
    const SkRect dock { dockRect() };
    m_lastDock = dock;

    // Minimizing goes window -> dock, unminimizing dock -> window.
    const Float64 p { m_minimizing ? t : 1.0 - t };
    const SkScalar e { SkScalar(CZEase::InOutCubic(p)) };

    // Keep the window's aspect ratio, fitting it inside the dock rect at the end.
    const SkRect &from { m_window };
    const SkScalar fit { std::min(dock.width() / std::max(1.f, from.width()), dock.height() / std::max(1.f, from.height())) };
    const SkRect to { SkRect::MakeXYWH(
        dock.centerX() - from.width() * fit * 0.5f,
        dock.centerY() - from.height() * fit * 0.5f,
        from.width() * fit,
        from.height() * fit) };

    const SkRect r { SkRect::MakeLTRB(
        from.left() + (to.left() - from.left()) * e,
        from.top() + (to.top() - from.top()) * e,
        from.right() + (to.right() - from.right()) * e,
        from.bottom() + (to.bottom() - from.bottom()) * e) };

    // The shadow around it, scaled with it (the image is scaled uniformly)
    const SkScalar s { r.width() / std::max(1.f, from.width()) };
    m_node.layout().setPosition(YGEdgeLeft, r.x() - m_margins.left() * s);
    m_node.layout().setPosition(YGEdgeTop, r.y() - m_margins.top() * s);
    m_node.layout().setWidth(std::max(1.f, r.width() + (m_margins.left() + m_margins.right()) * s));
    m_node.layout().setHeight(std::max(1.f, r.height() + (m_margins.top() + m_margins.bottom()) * s));

    // Fades out over the second half, as it lands on the dock item.
    m_node.setOpacity(std::clamp(SkScalar(2.0 - 2.0 * p), 0.f, 1.f));
}
'''
    new_update = r'''void MinimizeAnimation::update(Float64 t) noexcept
{
    const SkRect dock { dockRect() };
    m_lastDock = dock;
    m_progress = std::clamp(m_minimizing ? t : 1.0 - t, 0.0, 1.0);

    if (!m_image || m_imageRect.isEmpty())
        return;

    // Shelf reports the real dock-icon rectangle through foreign-toplevel-management.
    const SkRect icon { dock.makeOffset(-m_imageRect.x(), -m_imageRect.y()) };
    const SkScalar w { m_imageRect.width() }, h { m_imageRect.height() };
    const SkScalar dx { icon.centerX() - w * 0.5f };
    const SkScalar dy { icon.centerY() - h * 0.5f };
    enum class Side { Bottom, Top, Right, Left };
    const Side side { std::fabs(dy) >= std::fabs(dx) ? (dy >= 0.f ? Side::Bottom : Side::Top)
                                                       : (dx >= 0.f ? Side::Right : Side::Left) };
    struct FunnelRect { SkScalar a0, a1, b0, b1; };
    const auto toFunnel = [side](const SkRect &r) -> FunnelRect {
        switch (side)
        {
        case Side::Bottom: return { r.left(), r.right(), r.top(), r.bottom() };
        case Side::Top:    return { r.left(), r.right(), -r.bottom(), -r.top() };
        case Side::Right:  return { r.top(), r.bottom(), r.left(), r.right() };
        case Side::Left:   return { r.top(), r.bottom(), -r.right(), -r.left() };
        }
        return {};
    };
    const auto fromFunnel = [side](SkScalar a, SkScalar b) -> SkPoint {
        switch (side)
        {
        case Side::Bottom: return SkPoint::Make(a, b);
        case Side::Top:    return SkPoint::Make(a, -b);
        case Side::Right:  return SkPoint::Make(b, a);
        case Side::Left:   return SkPoint::Make(-b, a);
        }
        return SkPoint::Make(a, b);
    };

    const FunnelRect win { toFunnel(SkRect::MakeWH(w, h)) };
    const FunnelRect dst { toFunnel(icon) };
    const SkScalar depth { std::max(1.f, dst.b0 - win.b0) };
    constexpr SkScalar Curvature { 0.85f }, Absorb { 0.60f }, LeadingArrival { 0.58f }, TrailingDeparture { 0.38f };
    const SkScalar c1 { 0.04f + 0.10f * (1.f - Curvature) };
    const SkScalar c2 { 0.55f + (0.24f - 0.55f) * Curvature };
    const auto clamp01 = [](SkScalar x){ return std::clamp(x, 0.f, 1.f); };
    const auto smooth = [&clamp01](SkScalar x){ const SkScalar q { clamp01(x) }; return q * q * (3.f - 2.f * q); };
    const auto bezier = [](SkScalar q, SkScalar p1, SkScalar p2) {
        const SkScalar u { 1.f - q };
        return 3.f * u * u * q * p1 + 3.f * u * q * q * p2 + q * q * q;
    };
    const SkScalar lead { smooth(SkScalar(m_progress) / LeadingArrival) };
    const SkScalar trail { smooth((SkScalar(m_progress) - TrailingDeparture) / (1.f - TrailingDeparture)) };
    const SkScalar bEnd { dst.b0 + Absorb * std::max(0.f, dst.b1 - dst.b0) };
    const SkScalar bLead { win.b1 + (bEnd - win.b1) * lead };
    const SkScalar bTrail { win.b0 + (bEnd - win.b0) * trail };
    const auto widthAt = [&](SkScalar b) {
        const SkScalar tau { clamp01((b - win.b0) / depth) };
        const SkScalar amount { bezier(tau, c1, c2) * lead };
        return std::pair<SkScalar, SkScalar> {
            win.a0 + (dst.a0 - win.a0) * amount,
            win.a1 + (dst.a1 - win.a1) * amount
        };
    };

    m_strips.clear();
    m_strips.reserve(GenieStrips);
    SkScalar left { SK_ScalarInfinity }, top { SK_ScalarInfinity };
    SkScalar right { -SK_ScalarInfinity }, bottom { -SK_ScalarInfinity };
    for (Int32 i = 0; i < GenieStrips; i++)
    {
        const SkScalar v0 { SkScalar(i) / GenieStrips }, v1 { SkScalar(i + 1) / GenieStrips };
        const SkScalar srcB0 { win.b0 + (win.b1 - win.b0) * v0 };
        const SkScalar srcB1 { win.b0 + (win.b1 - win.b0) * v1 };
        const SkScalar b0 { bTrail + (bLead - bTrail) * v0 };
        const SkScalar b1 { bTrail + (bLead - bTrail) * v1 };
        const auto [aL0, aR0] { widthAt(b0) };
        const auto [aL1, aR1] { widthAt(b1) };
        if (std::fabs(b1 - b0) < 0.0005f || std::min(aR0 - aL0, aR1 - aL1) < 0.0005f)
            continue;

        GenieStrip strip;
        strip.source[0] = fromFunnel(win.a0, srcB0);
        strip.source[1] = fromFunnel(win.a1, srcB0);
        strip.source[2] = fromFunnel(win.a1, srcB1);
        strip.source[3] = fromFunnel(win.a0, srcB1);
        strip.target[0] = fromFunnel(aL0, b0);
        strip.target[1] = fromFunnel(aR0, b0);
        strip.target[2] = fromFunnel(aR1, b1);
        strip.target[3] = fromFunnel(aL1, b1);
        for (const SkPoint &point : strip.target)
        {
            left = std::min(left, point.x()); top = std::min(top, point.y());
            right = std::max(right, point.x()); bottom = std::max(bottom, point.y());
        }
        m_strips.emplace_back(strip);
    }

    if (m_strips.empty() || !std::isfinite(left) || !std::isfinite(top))
    {
        m_node.setVisible(false);
        return;
    }

    m_drawBounds = SkRect::MakeLTRB(left, top, std::max(left + 1.f, right), std::max(top + 1.f, bottom));
    m_node.layout().setPosition(YGEdgeLeft, m_imageRect.x() + m_drawBounds.left());
    m_node.layout().setPosition(YGEdgeTop, m_imageRect.y() + m_drawBounds.top());
    m_node.layout().setWidth(std::max(1.f, m_drawBounds.width()));
    m_node.layout().setHeight(std::max(1.f, m_drawBounds.height()));

    const SkScalar fade { 1.f - smooth((SkScalar(m_progress) - 0.84f) / 0.16f) };
    m_node.setOpacity(fade);
    m_node.setVisible(true);
    m_node.redraw();
}

void MinimizeAnimation::drawGenie(SkCanvas &canvas, SkISize size) noexcept
{
    if (!m_image || m_strips.empty() || size.isEmpty())
        return;
    const auto image { m_image->skImage() };
    if (!image)
        return;

    const SkRect pixelRect { SkRect::MakeWH(SkScalar(image->width()), SkScalar(image->height())) };
    for (const GenieStrip &strip : m_strips)
    {
        SkPoint src[4], dst[4];
        SkPath clip;
        for (Int32 i = 0; i < 4; i++)
        {
            // Source coordinates must use the snapshot's backing pixel scale; targets stay logical.
            src[i] = SkPoint::Make(strip.source[i].x() * m_imageScale, strip.source[i].y() * m_imageScale);
            dst[i] = SkPoint::Make(strip.target[i].x() - m_drawBounds.left(), strip.target[i].y() - m_drawBounds.top());
        }
        clip.moveTo(dst[0]);
        clip.lineTo(dst[1]);
        clip.lineTo(dst[2]);
        clip.lineTo(dst[3]);
        clip.close();

        SkMatrix transform;
        if (!transform.setPolyToPoly(src, dst, 4))
            continue;

        canvas.save();
        canvas.clipPath(clip, SkClipOp::kIntersect, true);
        canvas.concat(transform);
        canvas.drawImageRect(image.get(), pixelRect, SkSamplingOptions(SkFilterMode::kLinear));
        canvas.restore();
    }
}
'''
    if old_update not in s:
        raise RuntimeError("Could not locate original MinimizeAnimation::update body exactly")
    s = s.replace(old_update, new_update, 1)
    cpp.write_text(s, encoding="utf-8")


def build_patch(chroot_root: Path, output: Path) -> Path:
    workspace = Path(tempfile.mkdtemp(prefix="cuarzo-animation-src-"))
    shelf = workspace / "Shelf"
    crystals = workspace / "Crystals"
    clone_at("Shelf", SHELF_SHA, shelf)
    clone_at("Crystals", CRYSTALS_SHA, crystals)
    patch_shelf(shelf)
    patch_crystals(crystals)

    remote = Path("/opt/cuarzo-animation-patch")
    chroot(chroot_root, "apt-get update -o Acquire::Retries=4")
    build_deps = (
        "build-essential meson ninja-build pkgconf git libwayland-dev wayland-protocols "
        "libinput-dev libsystemd-dev libboost-dev libboost-container-dev libegl-dev libgl-dev "
        "libgles-dev libgbm-dev libdrm-dev libvulkan-dev libseat-dev libudev-dev libxkbcommon-dev "
        "libxcursor-dev libdisplay-info-dev libharfbuzz-dev libicu-dev libfontconfig-dev "
        "libfreetype-dev zlib1g-dev libpng-dev libwebp-dev libjpeg-dev libepoxy-dev spirv-tools "
        "libexpat1-dev libpipewire-0.3-dev "
        "libcz-core-dev libcz-skia-dev libcz-ream-dev libcz-kay-dev libcz-marco-dev "
        "libcz-asset-broker-dev libcz-louvre-dev libcz-heaven-dev libcz-yoga-dev"
    )
    chroot(chroot_root, f"DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends {build_deps}")

    stage = chroot_root / str(remote).lstrip("/")
    run(["sudo", "mkdir", "-p", str(stage)])
    run(["sudo", "cp", "-a", str(shelf), str(stage / "Shelf")])
    run(["sudo", "cp", "-a", str(crystals), str(stage / "Crystals")])

    chroot(chroot_root, "meson setup /opt/cuarzo-animation-patch/Shelf/build --prefix=/usr --buildtype=release --wrap-mode=nofallback /opt/cuarzo-animation-patch/Shelf")
    chroot(chroot_root, "meson compile -C /opt/cuarzo-animation-patch/Shelf/build -j$(nproc)")
    chroot(chroot_root, "meson setup /opt/cuarzo-animation-patch/Crystals/build --prefix=/usr --buildtype=release --wrap-mode=nofallback /opt/cuarzo-animation-patch/Crystals")
    chroot(chroot_root, "meson compile -C /opt/cuarzo-animation-patch/Crystals/build -j$(nproc)")

    pkgroot = Path(tempfile.mkdtemp(prefix="cuarzo-animation-deb-"))
    bindir = pkgroot / "usr/lib/cuarzo-animation-patch"
    bindir.mkdir(parents=True)
    for binary, component in (("cz-shelf", "Shelf"), ("cz-crystals", "Crystals")):
        built = chroot_root / "opt/cuarzo-animation-patch" / component / "build" / binary
        run(["sudo", "cp", str(built), str(bindir / binary)])
        run(["sudo", "chmod", "0755", str(bindir / binary)])

    # Keep the exact payload binaries for an independent ABI gate before Release upload.
    abi_dir = output / "abi"
    abi_dir.mkdir(parents=True, exist_ok=True)
    for binary in ("cz-crystals", "cz-shelf"):
        shutil.copy2(bindir / binary, abi_dir / binary)

    debian = pkgroot / "DEBIAN"
    debian.mkdir()
    write(debian / "control", f"""Package: cuarzo-animation-patch
Version: {PATCH_VERSION}
Section: graphics
Priority: optional
Architecture: amd64
Maintainer: Cuarzo Clean OS maintainers
Depends: cuarzo-desktop
Description: Native Cuarzo Genie minimize effect and Dock wave magnification
 Replaces the stock Cuarzo compositor and Dock executables with native builds
 retaining the upstream Cuarzo framework and adding two smooth animations.
""")
    write(debian / "postinst", """#!/bin/sh
set -e
for binary in cz-crystals cz-shelf; do
    dpkg-divert --quiet --package cuarzo-animation-patch --add --rename --divert /usr/bin/$binary.cuarzo-original /usr/bin/$binary
    install -o root -g root -m 0755 /usr/lib/cuarzo-animation-patch/$binary /usr/bin/$binary
done
exit 0
""")
    write(debian / "prerm", """#!/bin/sh
set -e
case "$1" in
  remove|deconfigure)
    rm -f /usr/bin/cz-crystals /usr/bin/cz-shelf
    ;;
esac
exit 0
""")
    write(debian / "postrm", """#!/bin/sh
set -e
case "$1" in
  remove|purge)
    dpkg-divert --quiet --package cuarzo-animation-patch --remove --rename --divert /usr/bin/cz-crystals.cuarzo-original /usr/bin/cz-crystals
    dpkg-divert --quiet --package cuarzo-animation-patch --remove --rename --divert /usr/bin/cz-shelf.cuarzo-original /usr/bin/cz-shelf
    ;;
esac
exit 0
""")
    for script in (debian / "postinst", debian / "prerm", debian / "postrm"):
        os.chmod(script, 0o755)

    # The .deb is only an internal payload. Users receive one self-extracting .run file.
    output.mkdir(parents=True, exist_ok=True)
    payload_dir = output / ".run-payload"
    payload_dir.mkdir(parents=True, exist_ok=True)
    deb_path = payload_dir / PATCH_DEB
    run(["dpkg-deb", "--root-owner-group", "--build", str(pkgroot), str(deb_path)])
    digest = hashlib.sha256(deb_path.read_bytes()).hexdigest()
    deb_sha_path = payload_dir / f"{PATCH_DEB}.sha256"
    deb_sha_path.write_text(f"{digest}  {PATCH_DEB}\n", encoding="utf-8")

    run_header = """#!/usr/bin/env bash
set -euo pipefail

ASSET="__PATCH_DEB__"
SELF="$(readlink -f -- "$0")"
PAYLOAD_LINE="$(awk '/^__CUARZO_PAYLOAD_BELOW__$/ { print NR + 1; exit }' "$SELF")"
if [[ -z "$PAYLOAD_LINE" ]]; then
  echo "安装包数据区损坏。" >&2
  exit 10
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用 sudo 运行：sudo ./cuarzo-animation-patch_0.1.3_amd64.run" >&2
  exit 11
fi
if ! dpkg -s cuarzo-desktop >/dev/null 2>&1; then
  echo "此补丁仅适用于已安装 Cuarzo Clean OS（cuarzo-desktop）的系统。" >&2
  exit 12
fi
if [[ "$#" -ne 0 ]]; then
  echo "用法：sudo ./cuarzo-animation-patch_0.1.4_amd64.run" >&2
  exit 13
fi

TMP="$(mktemp -d /tmp/cuarzo-animation-patch.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
tail -n +"$PAYLOAD_LINE" "$SELF" | tar -xz -C "$TMP"
(
  cd "$TMP"
  sha256sum -c "$ASSET.sha256"
)
# Check both replacements against the libraries on THIS machine before dpkg-divert
# can replace either desktop executable. A failed check leaves the session untouched.
if ! command -v ldd >/dev/null 2>&1; then
  echo "缺少 ldd，无法安全检查系统 ABI；已中止安装，未替换桌面程序。" >&2
  exit 14
fi
for binary in cz-crystals cz-shelf; do
  if ! ldd -r "$TMP/usr/lib/cuarzo-animation-patch/$binary" >"$TMP/$binary.ldd" 2>&1; then
    cat "$TMP/$binary.ldd" >&2
    echo "$binary 动态链接检查失败；已中止安装，未替换桌面程序。" >&2
    exit 15
  fi
  BAD="$(grep -E 'not found|undefined symbol:' "$TMP/$binary.ldd" | grep -v 'undefined symbol: __gmon_start__' || true)"
  if [[ -n "$BAD" ]]; then
    printf '%s\\n' "$BAD" >&2
    echo "$binary 存在缺失库或未解析符号；已中止安装，未替换桌面程序。" >&2
    exit 16
  fi
done

# Refuse the two known-incompatible newer libraries even if they happen to exist locally.
if grep -E 'libcz-settings\\.so|libcz-xdgkit\\.so' "$TMP/cz-crystals.ldd" >/dev/null; then
  echo "cz-crystals 引入了不兼容的 libcz-settings/libcz-xdgkit；已中止安装。" >&2
  exit 17
fi

dpkg -i "$TMP/$ASSET"
dpkg -s cuarzo-animation-patch >/dev/null
sync

echo "Genie + Dock Wave 补丁安装成功。请手动注销当前桌面会话或重启系统后生效。"
# Never let the shell interpret the appended binary archive as commands.
exit 0

__CUARZO_PAYLOAD_BELOW__
""".replace("__PATCH_DEB__", PATCH_DEB)

    # Validate the shell header before appending the binary payload.
    header_path = output / ".run-header-check.sh"
    header_path.write_text(run_header, encoding="utf-8")
    run(["bash", "-n", str(header_path)])
    header_path.unlink()

    archive_path = output / ".run-payload.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(deb_path, arcname=PATCH_DEB)
        archive.add(deb_sha_path, arcname=f"{PATCH_DEB}.sha256")

    run_path = output / PATCH_RUN
    with run_path.open("wb") as target, archive_path.open("rb") as payload:
        target.write(run_header.encode("utf-8"))
        shutil.copyfileobj(payload, target)
    run_path.chmod(0o755)
    archive_path.unlink()
    run_digest = hashlib.sha256(run_path.read_bytes()).hexdigest()
    (output / f"{PATCH_RUN}.sha256").write_text(
        f"{run_digest}  {PATCH_RUN}\n", encoding="utf-8"
    )


    chroot(chroot_root, "rm -rf /opt/cuarzo-animation-patch")
    chroot(chroot_root, "DEBIAN_FRONTEND=noninteractive apt-get purge -y build-essential meson ninja-build pkgconf git libwayland-dev wayland-protocols libinput-dev libsystemd-dev libboost-dev libboost-container-dev libegl-dev libgl-dev libgles-dev libgbm-dev libdrm-dev libvulkan-dev libseat-dev libudev-dev libxkbcommon-dev libxcursor-dev libdisplay-info-dev libharfbuzz-dev libicu-dev libfontconfig-dev libfreetype-dev zlib1g-dev libpng-dev libwebp-dev libjpeg-dev libepoxy-dev spirv-tools libexpat1-dev libpipewire-0.3-dev libcz-core-dev libcz-skia-dev libcz-ream-dev libcz-kay-dev libcz-marco-dev libcz-asset-broker-dev libcz-louvre-dev libcz-heaven-dev libcz-yoga-dev")
    chroot(chroot_root, "apt-get autoremove -y")
    chroot(chroot_root, "apt-get clean")

    staged_run = chroot_root / "tmp" / PATCH_RUN
    run(["sudo", "cp", str(run_path), str(staged_run)])
    chroot(chroot_root, f"bash /tmp/{PATCH_RUN}")
    chroot(chroot_root, "test -x /usr/bin/cz-crystals && test -x /usr/bin/cz-shelf && "
                         "test -f /usr/bin/cz-crystals.cuarzo-original && "
                         "test -f /usr/bin/cz-shelf.cuarzo-original")
    # Prove removal restores both original upstream binaries, then reinstall for the live image.
    chroot(chroot_root, "dpkg -r cuarzo-animation-patch")
    chroot(chroot_root, "test -x /usr/bin/cz-crystals && test -x /usr/bin/cz-shelf && "
                         "! test -e /usr/bin/cz-crystals.cuarzo-original && "
                         "! test -e /usr/bin/cz-shelf.cuarzo-original")
    chroot(chroot_root, f"bash /tmp/{PATCH_RUN}")
    chroot(chroot_root, f"rm -f /tmp/{PATCH_RUN}")
    shutil.rmtree(payload_dir, ignore_errors=True)
    print(f"[animation-patch] Ready: {run_path}", flush=True)
    return run_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chroot", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    run_path = build_patch(args.chroot.resolve(), args.out.resolve())
    print(f"[animation-patch] Ready: {run_path}", flush=True)


if __name__ == "__main__":
    main()
