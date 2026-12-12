"""Generate the Bug Finder Orchestrator architecture diagram (docs/architecture.png).

Uses Pillow at 2x supersampling so it works without Graphviz/dot installed.
Run: python3 docs/render_architecture.py
"""

from __future__ import annotations

import shutil
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_PNG = REPO_ROOT / "docs" / "architecture.png"
ARTIFACT_PNG = Path(
    "/Users/diegodias/.gemini/antigravity/brain/1725f104-e3fb-4c30-a9a5-2dead0ac1088/architecture.png"
)

# Render at 2x resolution then LANCZOS-downsample for razor-sharp anti-aliasing
S = 2
W, H = 1600, 960

FONT_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
FONT_REG = "/System/Library/Fonts/Supplemental/Arial.ttf"

# Palette (clean slate dark theme — readable on GitHub light & dark mode)
BG = "#0b1120"
PANEL_BG = "#111827"
PANEL_STROKE = "#243247"
TITLE_COLOR = "#f8fafc"
SUBTITLE_COLOR = "#94a3b8"

# Node styles
C_INPUT = ("#1e293b", "#64748b", "#f8fafc", "#cbd5e1")
C_STAGE = ("#172554", "#3b82f6", "#eff6ff", "#bfdbfe")
C_CTRL = ("#2e1065", "#a855f7", "#faf5ff", "#e9d5ff")
C_SANDBOX = ("#052e16", "#22c55e", "#f0fdf4", "#bbf7d0")
C_HUMAN = ("#451a03", "#f59e0b", "#fffbeb", "#fde68a")

ARROW_MAIN = "#60a5fa"
ARROW_CTRL = "#c084fc"
ARROW_SANDBOX = "#4ade80"
ARROW_HUMAN = "#fbbf24"
ARROW_MUTED = "#64748b"


def fnt(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REG, size * S)


def rrect(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, r: int, fill, outline, width: int = 2):
    draw.rounded_rectangle(
        [x * S, y * S, (x + w) * S, (y + h) * S],
        radius=r * S,
        fill=fill,
        outline=outline,
        width=width * S,
    )


def draw_panel(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, title: str, accent: str, title_bottom: bool = False):
    rrect(draw, x, y, w, h, 16, PANEL_BG, PANEL_STROKE, width=2)
    font_h = fnt(13, bold=True)
    ty = (y + h - 26) if title_bottom else (y + 12)
    draw.text(((x + 18) * S, ty * S), title.upper(), fill=accent, font=font_h)


def draw_node(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    title: str,
    lines: list[str],
    style: tuple[str, str, str, str],
    badge: str | None = None,
):
    fill, stroke, t_col, s_col = style
    # Subtle shadow
    rrect(draw, x + 3, y + 4, w, h, 14, "#060a14", "#060a14", width=1)
    rrect(draw, x, y, w, h, 14, fill, stroke, width=2)

    pad_x = 16
    cur_y = y + 14
    if badge:
        fb = fnt(11, bold=True)
        bb = draw.textbbox((0, 0), badge, font=fb)
        bw = (bb[2] - bb[0]) // S + 14
        bh = (bb[3] - bb[1]) // S + 8
        rrect(draw, x + pad_x, cur_y, bw, bh, 8, stroke, stroke, width=1)
        draw.text(((x + pad_x + 7) * S, (cur_y + 3) * S), badge, fill="#0b1120", font=fb)
        cur_y += bh + 8

    ft = fnt(16, bold=True)
    draw.text(((x + pad_x) * S, cur_y * S), title, fill=t_col, font=ft)
    tb = draw.textbbox((0, 0), title, font=ft)
    cur_y += (tb[3] - tb[1]) // S + 10

    fl = fnt(13, bold=False)
    for line in lines:
        draw.text(((x + pad_x) * S, cur_y * S), line, fill=s_col, font=fl)
        lb = draw.textbbox((0, 0), line, font=fl)
        cur_y += (lb[3] - lb[1]) // S + 6


def draw_arrow(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[int, int]],
    color: str,
    width: int = 3,
    dashed: bool = False,
    both_ends: bool = False,
):
    scaled = [(px * S, py * S) for px, py in points]
    for i in range(len(scaled) - 1):
        x1, y1 = scaled[i]
        x2, y2 = scaled[i + 1]
        if not dashed:
            draw.line([(x1, y1), (x2, y2)], fill=color, width=width * S)
        else:
            dx, dy = x2 - x1, y2 - y1
            dist = max((dx * dx + dy * dy) ** 0.5, 1.0)
            step = 14 * S
            n = int(dist // step)
            for k in range(0, n + 1, 2):
                t0 = min((k * step) / dist, 1.0)
                t1 = min(((k + 1) * step) / dist, 1.0)
                draw.line(
                    [(x1 + dx * t0, y1 + dy * t0), (x1 + dx * t1, y1 + dy * t1)],
                    fill=color,
                    width=width * S,
                )

    def head(p_from, p_to):
        dx, dy = p_to[0] - p_from[0], p_to[1] - p_from[1]
        length = max((dx * dx + dy * dy) ** 0.5, 1.0)
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        hs = 11 * S
        p1 = (p_to[0] - ux * hs + px * hs * 0.55, p_to[1] - uy * hs + py * hs * 0.55)
        p2 = (p_to[0] - ux * hs - px * hs * 0.55, p_to[1] - uy * hs - py * hs * 0.55)
        draw.polygon([p_to, p1, p2], fill=color)

    head(scaled[-2], scaled[-1])
    if both_ends:
        head(scaled[1], scaled[0])


def draw_edge_tag(draw: ImageDraw.ImageDraw, cx: int, cy: int, text: str, color: str):
    f = fnt(12, bold=True)
    b = draw.textbbox((0, 0), text, font=f)
    tw = (b[2] - b[0]) // S
    th = (b[3] - b[1]) // S
    px, py = 8, 4
    x0, y0 = cx - tw // 2 - px, cy - th // 2 - py
    rrect(draw, x0, y0, tw + px * 2, th + py * 2, 7, "#0b1120", color, width=1)
    draw.text(((cx - tw // 2) * S - b[0], (cy - th // 2) * S - b[1]), text, fill=color, font=f)


def render():
    img = Image.new("RGB", (W * S, H * S), BG)
    draw = ImageDraw.Draw(img)

    # Subtle background dot grid
    for gx in range(32, W, 40):
        for gy in range(32, H, 40):
            draw.ellipse([gx * S - 1, gy * S - 1, gx * S + 1, gy * S + 1], fill="#172033")

    # Header
    draw.text((44 * S, 24 * S), "Bug Finder Orchestrator", fill=TITLE_COLOR, font=fnt(28, bold=True))
    draw.text(
        (44 * S, 62 * S),
        "Python + LangChain (OpenAI) + Playwright + Disposable Sandboxes (Local -> Modal)",
        fill=SUBTITLE_COLOR,
        font=fnt(15, bold=False),
    )

    # --- TOP PANEL: Shared Control Plane ---
    draw_panel(draw, 44, 106, 1512, 168, "Shared Control Services (Outside Sandboxes)", "#c084fc")
    draw_node(
        draw, 72, 146, 440, 108,
        "Model Router (get_model)",
        ["Selects OpenAI model per stage:", "Vision for screenshots, fast for triage, coding for fix"],
        C_CTRL,
    )
    draw_node(
        draw, 580, 146, 440, 108,
        "Shared State Dict (Clipboard)",
        ["Passed explicitly between stages (no chat bloat):", "intent, diagnosis, fix_plan, scratchpad"],
        C_CTRL,
    )
    draw_node(
        draw, 1088, 146, 440, 108,
        "Event Log & Telemetry",
        ["Durable external JSONL / DB audit trail:", "tool calls, errors, artifacts, token costs"],
        C_CTRL,
    )

    # --- MIDDLE PANEL: Deterministic Orchestrator Pipeline ---
    draw_panel(draw, 44, 314, 1512, 274, "Deterministic Orchestrator Pipeline (Python + LangChain)", "#60a5fa")

    # Stage 0: Entrypoint
    draw_node(
        draw, 68, 372, 198, 164,
        "Bug Report",
        ["Text + optional", "screenshot input", "via endpoint / CLI"],
        C_INPUT,
        badge="INPUT",
    )

    # Stage 1: Extract Intent
    draw_node(
        draw, 318, 372, 232, 164,
        "Extract Intent",
        ["with_structured_output", "(Pydantic BugIntent):", "page, expected, actual,", "missing_info"],
        C_STAGE,
        badge="STAGE 1",
    )

    # Stage 2: Repro & Classify
    draw_node(
        draw, 636, 372, 276, 164,
        "Repro & Classify",
        ["Feature Map + grep/read", "+ scratch Playwright test", "-> DiagnosticReport tag", "(evidence-based)"],
        C_STAGE,
        badge="STAGE 2",
    )

    # Stage 3: Fix Planner
    draw_node(
        draw, 1000, 372, 232, 164,
        "Fix Planner",
        ["Read-only file tools", "-> structured FixPlan:", "target files, root cause,", "exact edit steps"],
        C_STAGE,
        badge="STAGE 3",
    )

    # Stage 4: Fixer & Verify
    draw_node(
        draw, 1304, 372, 228, 164,
        "Fixer & Verify",
        ["Applies patch in sandbox", "Re-runs repro.spec.ts", "until FAIL -> PASS", "(max retries)"],
        C_STAGE,
        badge="STAGE 4",
    )

    # Main horizontal pipeline arrows
    draw_arrow(draw, [(266, 454), (316, 454)], ARROW_MAIN)
    draw_arrow(draw, [(550, 454), (634, 454)], ARROW_MAIN)
    draw_edge_tag(draw, 592, 424, "complete", ARROW_MAIN)

    draw_arrow(draw, [(912, 454), (998, 454)], ARROW_MAIN)
    draw_edge_tag(draw, 955, 424, "code bug", ARROW_MAIN)

    draw_arrow(draw, [(1232, 454), (1302, 454)], ARROW_MAIN)
    draw_edge_tag(draw, 1267, 424, "FixPlan", ARROW_MAIN)

    # Control Plane connections (dashed purple down into pipeline)
    draw_arrow(draw, [(292, 254), (292, 312)], ARROW_CTRL, width=2, dashed=True, both_ends=True)
    draw_arrow(draw, [(800, 254), (800, 312)], ARROW_CTRL, width=2, dashed=True, both_ends=True)
    draw_arrow(draw, [(1308, 254), (1308, 312)], ARROW_CTRL, width=2, dashed=True, both_ends=True)

    # --- BOTTOM LEFT: Human-in-the-Loop Escalation Panel ---
    draw_panel(draw, 44, 648, 614, 212, "Human-in-the-Loop & Early Exits", "#fbbf24", title_bottom=True)
    draw_node(
        draw, 72, 672, 240, 142,
        "Ask User / Clarify",
        ["Halts early when", "missing_info is non-empty", "(e.g. auth role, steps)"],
        C_HUMAN,
        badge="GATE 1",
    )
    draw_node(
        draw, 358, 672, 272, 142,
        "Human / Ops Review",
        ["Handles infra_dependency", "or unreproducible bugs", "(includes screenshot + trace)"],
        C_HUMAN,
        badge="GATE 2",
    )

    # Arrows down to Human gates
    draw_arrow(draw, [(434, 536), (434, 612), (192, 612), (192, 670)], ARROW_HUMAN, width=3)
    draw_edge_tag(draw, 312, 612, "missing_info", ARROW_HUMAN)

    draw_arrow(draw, [(700, 536), (700, 612), (494, 612), (494, 670)], ARROW_HUMAN, width=3)
    draw_edge_tag(draw, 588, 612, "infra / unreproducible", ARROW_HUMAN)

    # --- BOTTOM RIGHT: Disposable Sandbox Panel (Local -> Modal) ---
    draw_panel(draw, 694, 648, 862, 212, "Disposable Execution Sandbox (Local Prototype -> Modal Sandboxes)", "#4ade80", title_bottom=True)
    draw_node(
        draw, 722, 672, 260, 142,
        "Monorepo + Feature Map",
        ["Clean golden copy cloned", "Direct grep / read / edit", "Destroyed on session exit"],
        C_SANDBOX,
        badge="ISOLATED",
    )
    draw_node(
        draw, 1018, 672, 260, 142,
        "Playwright Runner",
        ["Runs .scratch/repro.spec.ts", "Captures console, 4xx/5xx,", "screenshots & trace.zip"],
        C_SANDBOX,
        badge="PROOF",
    )
    draw_node(
        draw, 1314, 672, 214, 142,
        "Verified Output",
        ["Green Playwright test", "+ git diff / PR +", "before/after proof"],
        C_SANDBOX,
        badge="DONE",
    )

    # Connections between Pipeline & Sandbox (clean non-overlapping channels)
    draw_arrow(draw, [(820, 536), (820, 670)], ARROW_SANDBOX, width=3, both_ends=True)
    draw_edge_tag(draw, 820, 612, "tools + repro", ARROW_SANDBOX)

    draw_arrow(draw, [(1116, 536), (1116, 612), (944, 612), (944, 670)], ARROW_SANDBOX, width=2, dashed=True, both_ends=True)
    draw_edge_tag(draw, 1030, 612, "read-only", ARROW_SANDBOX)

    draw_arrow(draw, [(1418, 536), (1418, 612), (1180, 612), (1180, 670)], ARROW_SANDBOX, width=3, both_ends=True)
    draw_edge_tag(draw, 1298, 612, "patch & re-test", ARROW_SANDBOX)

    draw_arrow(draw, [(1278, 743), (1312, 743)], ARROW_SANDBOX, width=3)

    # Legend bar along bottom
    legend_y = 898
    items = [
        ("#3b82f6", "Pipeline Stage"),
        ("#a855f7", "Shared Control Plane"),
        ("#22c55e", "Disposable Sandbox (Local / Modal)"),
        ("#f59e0b", "Human Escalation Gate"),
    ]
    lx = 44
    for col, label in items:
        rrect(draw, lx, legend_y, 16, 16, 4, col, col, width=1)
        draw.text(((lx + 24) * S, (legend_y - 1) * S), label, fill=SUBTITLE_COLOR, font=fnt(13, bold=False))
        lb = draw.textbbox((0, 0), label, font=fnt(13, bold=False))
        lx += (lb[2] - lb[0]) // S + 56

    final = img.resize((W, H), Image.Resampling.LANCZOS)
    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    final.save(OUT_PNG, "PNG", optimize=True)
    shutil.copy2(OUT_PNG, ARTIFACT_PNG)
    print(f"Saved {OUT_PNG} ({OUT_PNG.stat().st_size} bytes)")
    print(f"Copied to {ARTIFACT_PNG}")


if __name__ == "__main__":
    render()
