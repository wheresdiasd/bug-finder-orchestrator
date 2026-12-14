"""Generate a studio-grade Bug Finder Orchestrator architecture diagram (1600x1050 PNG).

Uses Pillow at 2x supersampling (3200x2100 -> LANCZOS downsample to 1600x1050)
for razor-sharp typography, rounded orthogonal arrows, and subtle depth.
Run: python3 docs/render_architecture_v2.py
"""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_PNG = REPO_ROOT / "docs" / "architecture_v2.png"

# Render at 2x resolution then LANCZOS-downsample for razor-sharp anti-aliasing
S = 2
W, H = 1600, 1050

# macOS native studio typography (Helvetica Neue + Menlo)
FONT_SANS_PATH = "/System/Library/Fonts/HelveticaNeue.ttc"
FONT_MONO_PATH = "/System/Library/Fonts/Menlo.ttc"
IDX_REG = 0
IDX_BOLD = 1
IDX_MED = 10

# Palette — clean dark slate theme
BG = "#0b1120"
PANEL_BG = "#0f172a"
PANEL_STROKE = "#23324a"
TITLE_COLOR = "#f8fafc"
SUBTITLE_COLOR = "#94a3b8"
MUTED_TEXT = "#cbd5e1"

# Node styles: (fill, header_tint, stroke, title_color, body_color, badge_bg)
C_INPUT = ("#162033", "#1e293b", "#64748b", "#f8fafc", "#cbd5e1", "#94a3b8")
C_STAGE = ("#132042", "#172957", "#3b82f6", "#eff6ff", "#bfdbfe", "#60a5fa")
C_CTRL = ("#211145", "#2d165e", "#a855f7", "#faf5ff", "#e9d5ff", "#c084fc")
C_SANDBOX = ("#092618", "#0d3622", "#22c55e", "#f0fdf4", "#bbf7d0", "#4ade80")
C_HUMAN = ("#2e1606", "#422006", "#f59e0b", "#fffbeb", "#fde68a", "#fbbf24")
C_STREAM = ("#082534", "#0c3547", "#06b6d4", "#ecfeff", "#a5f3fc", "#22d3ee")

ARROW_MAIN = "#60a5fa"
ARROW_CTRL = "#c084fc"
ARROW_SANDBOX = "#4ade80"
ARROW_HUMAN = "#fbbf24"
ARROW_STREAM = "#22d3ee"


def f_sans(size: float, weight: str = "reg") -> ImageFont.FreeTypeFont:
    idx = {"reg": IDX_REG, "med": IDX_MED, "bold": IDX_BOLD}[weight]
    return ImageFont.truetype(FONT_SANS_PATH, int(round(size * S)), index=idx)


def f_mono(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_MONO_PATH, int(round(size * S)), index=1 if bold else 0)


def hex_to_rgba(h: str, alpha: int = 255) -> tuple[int, int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def rrect(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    w: float,
    h: float,
    r: float,
    fill,
    outline=None,
    width: float = 1.5,
):
    draw.rounded_rectangle(
        [x * S, y * S, (x + w) * S, (y + h) * S],
        radius=r * S,
        fill=fill,
        outline=outline,
        width=max(1, int(round(width * S))) if outline else 0,
    )


def draw_panel(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    title: str,
    accent: str,
    subtitle: str | None = None,
    title_bottom: bool = False,
):
    rrect(draw, x + 2, y + 3, w, h, 16, "#060a14")
    rrect(draw, x, y, w, h, 16, PANEL_BG, PANEL_STROKE, width=1.6)

    font_h = f_sans(11.5, "bold")
    ty = (y + h - 25) if title_bottom else (y + 13)
    dot_x = x + 18
    dot_y = ty + 4
    draw.ellipse(
        [dot_x * S, dot_y * S, (dot_x + 7) * S, (dot_y + 7) * S],
        fill=accent,
    )
    draw.text(((dot_x + 14) * S, ty * S), title.upper(), fill=accent, font=font_h)

    if subtitle:
        font_sub = f_sans(10.2, "med")
        draw.text(((dot_x + 14) * S, (ty + 17) * S), subtitle.upper(), fill="#67e8f9", font=font_sub)


def draw_node(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    title: str,
    lines: list[tuple[str, str]],
    style: tuple[str, str, str, str, str, str],
    badge: str | None = None,
    title_size: float = 14.5,
    body_size: float = 11.8,
    line_gap: float = 6.0,
):
    fill, _tint, stroke, t_col, b_col, badge_bg = style

    # Soft two-layer shadow
    rrect(draw, x + 3, y + 5, w, h, 13, "#04070f")
    rrect(draw, x + 1, y + 2, w, h, 13, "#060b17")
    # Card surface
    rrect(draw, x, y, w, h, 13, fill, stroke, width=1.6)

    pad_x = 14
    cur_y = y + 13

    if badge:
        fb = f_mono(9.5, bold=True)
        bb = draw.textbbox((0, 0), badge, font=fb)
        bw = (bb[2] - bb[0]) / S + 12
        bh = (bb[3] - bb[1]) / S + 7
        rrect(draw, x + pad_x, cur_y, bw, bh, 6, badge_bg)
        tx = (x + pad_x + 6) * S - bb[0]
        ty = (cur_y + 3.5) * S - bb[1]
        draw.text((tx, ty), badge, fill="#08101e", font=fb)
        cur_y += bh + 9

    ft = f_sans(title_size, "bold")
    tb = draw.textbbox((0, 0), title, font=ft)
    draw.text(((x + pad_x) * S - tb[0], cur_y * S - tb[1]), title, fill=t_col, font=ft)
    cur_y += (tb[3] - tb[1]) / S + 9

    # Subtle divider hairline under title
    draw.line(
        [((x + pad_x) * S, (cur_y - 3) * S), ((x + w - pad_x) * S, (cur_y - 3) * S)],
        fill=hex_to_rgba(stroke, 70),
        width=max(1, S // 2),
    )
    cur_y += 5

    for text, kind in lines:
        if kind == "spacer":
            cur_y += 6
            continue
        if kind == "mono":
            fl = f_mono(body_size - 1.3, bold=False)
            color = t_col
            gap = line_gap - 0.5
        elif kind == "mono_dim":
            fl = f_mono(body_size - 1.6, bold=False)
            color = b_col
            gap = line_gap - 0.8
        elif kind == "med":
            fl = f_sans(body_size + 0.2, "med")
            color = t_col
            gap = line_gap
        else:
            fl = f_sans(body_size, "reg")
            color = b_col
            gap = line_gap

        lb = draw.textbbox((0, 0), text, font=fl)
        draw.text(((x + pad_x) * S - lb[0], cur_y * S - lb[1]), text, fill=color, font=fl)
        cur_y += (lb[3] - lb[1]) / S + gap


def _sample_rounded_polyline(points: list[tuple[float, float]], radius: float = 8.0) -> list[tuple[float, float]]:
    if len(points) <= 2:
        return points
    out: list[tuple[float, float]] = [points[0]]
    for i in range(1, len(points) - 1):
        p0, p1, p2 = points[i - 1], points[i], points[i + 1]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 < 1e-3 or l2 < 1e-3:
            out.append(p1)
            continue
        r = min(radius, l1 * 0.45, l2 * 0.45)
        u1 = (v1[0] / l1, v1[1] / l1)
        u2 = (v2[0] / l2, v2[1] / l2)
        start = (p1[0] + u1[0] * r, p1[1] + u1[1] * r)
        end = (p1[0] + u2[0] * r, p1[1] + u2[1] * r)
        steps = 10
        for s_i in range(steps + 1):
            t = s_i / steps
            mt = 1.0 - t
            bx = mt * mt * start[0] + 2 * mt * t * p1[0] + t * t * end[0]
            by = mt * mt * start[1] + 2 * mt * t * p1[1] + t * t * end[1]
            out.append((bx, by))
    out.append(points[-1])
    return out


def _draw_arrowhead(
    draw: ImageDraw.ImageDraw,
    p_from: tuple[float, float],
    p_to: tuple[float, float],
    color: str,
    size: float = 9.5,
):
    dx, dy = p_to[0] - p_from[0], p_to[1] - p_from[1]
    length = max(math.hypot(dx, dy), 1e-3)
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    hs = size * S
    tx, ty = p_to[0] * S, p_to[1] * S
    p1 = (tx - ux * hs + px * hs * 0.52, ty - uy * hs + py * hs * 0.52)
    p2 = (tx - ux * hs - px * hs * 0.52, ty - uy * hs - py * hs * 0.52)
    draw.polygon([(tx, ty), p1, p2], fill=color)


def draw_arrow(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    color: str,
    width: float = 2.4,
    dashed: bool = False,
    both_ends: bool = False,
    end_head: bool = True,
    radius: float = 8.0,
    halo_bg: str | None = None,
):
    sampled = _sample_rounded_polyline(points, radius=radius)
    w_px = max(1, int(round(width * S)))

    def trim_tip(a, b, dist):
        dx, dy = b[0] - a[0], b[1] - a[1]
        l = max(math.hypot(dx, dy), 1e-3)
        if l <= dist:
            return a
        return (b[0] - dx / l * dist, b[1] - dy / l * dist)

    line_pts = list(sampled)
    if end_head and len(line_pts) >= 2:
        line_pts[-1] = trim_tip(line_pts[-2], line_pts[-1], 5.0)
    if both_ends and len(line_pts) >= 2:
        line_pts[0] = trim_tip(line_pts[1], line_pts[0], 5.0)

    scaled = [(px * S, py * S) for px, py in line_pts]

    if halo_bg and not dashed:
        draw.line(scaled, fill=halo_bg, width=w_px + 6 * S, joint="curve")

    if not dashed:
        draw.line(scaled, fill=color, width=w_px, joint="curve")
    else:
        dash_len = 8.0 * S
        gap_len = 6.0 * S
        cycle = dash_len + gap_len
        acc = 0.0
        for i in range(len(scaled) - 1):
            x1, y1 = scaled[i]
            x2, y2 = scaled[i + 1]
            seg = math.hypot(x2 - x1, y2 - y1)
            if seg < 1e-3:
                continue
            pos = 0.0
            while pos < seg:
                phase = acc % cycle
                if phase < dash_len:
                    take = min(dash_len - phase, seg - pos)
                    t0 = pos / seg
                    t1 = (pos + take) / seg
                    draw.line(
                        [
                            (x1 + (x2 - x1) * t0, y1 + (y2 - y1) * t0),
                            (x1 + (x2 - x1) * t1, y1 + (y2 - y1) * t1),
                        ],
                        fill=color,
                        width=w_px,
                    )
                else:
                    take = min(cycle - phase, seg - pos)
                pos += take
                acc += take

    if end_head:
        _draw_arrowhead(draw, sampled[-2], sampled[-1], color)
    if both_ends:
        _draw_arrowhead(draw, sampled[1], sampled[0], color)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    lines: str | list[str],
    color: str,
    font_size: float = 10.0,
    pad_x: float = 7.0,
    pad_y: float = 4.0,
):
    if isinstance(lines, str):
        lines = [lines]
    f = f_sans(font_size, "bold")
    boxes = [draw.textbbox((0, 0), ln, font=f) for ln in lines]
    widths = [(b[2] - b[0]) / S for b in boxes]
    heights = [(b[3] - b[1]) / S for b in boxes]
    line_gap = 3.0
    tw = max(widths)
    th = sum(heights) + line_gap * (len(lines) - 1)
    bw, bh = tw + pad_x * 2, th + pad_y * 2
    x0, y0 = cx - bw / 2, cy - bh / 2

    # Crisp dark backing halo to mask underlying lines cleanly
    rrect(draw, x0 - 2.5, y0 - 2.5, bw + 5, bh + 5, 8, BG)
    rrect(draw, x0, y0, bw, bh, 7, "#0b1324", color, width=1.2)

    cur_y = y0 + pad_y
    for ln, b, w_ln, h_ln in zip(lines, boxes, widths, heights):
        tx = (cx - w_ln / 2) * S - b[0]
        ty = cur_y * S - b[1]
        draw.text((tx, ty), ln, fill=color, font=f)
        cur_y += h_ln + line_gap


def render():
    img = Image.new("RGBA", (W * S, H * S), hex_to_rgba(BG))
    draw = ImageDraw.Draw(img, "RGBA")

    # Subtle dot matrix background
    for gx in range(28, W, 36):
        for gy in range(28, H, 36):
            draw.ellipse([gx * S - 1, gy * S - 1, gx * S + 1, gy * S + 1], fill=(24, 35, 56, 255))

    # --- HEADER ---
    draw.text((30 * S, 18 * S), "Bug Finder Orchestrator", fill=TITLE_COLOR, font=f_sans(26, "bold"))
    draw.text(
        (30 * S, 54 * S),
        "Python 3.11+ + LangChain Deep Agents (OpenAI) + Playwright + Disposable Sandboxes (Local -> Modal)",
        fill=SUBTITLE_COLOR,
        font=f_sans(13.5, "reg"),
    )

    # =========================================================================
    # 1. TOP PANEL — SHARED CONTROL SERVICES (Purple, outside sandboxes)
    # Left column: x=30..1202 (w=1172), Gutter: 1202..1294 (92px), Right: 1294..1570 (w=276)
    # =========================================================================
    draw_panel(draw, 30, 94, 1172, 158, "Shared Control Services (Outside Sandboxes)", "#c084fc")

    draw_node(
        draw, 46, 130, 368, 106,
        "Model Router (get_model)",
        [
            ("Picks the OpenAI model per stage:", "med"),
            ("Vision for screenshots, fast for triage,", "reg"),
            ("coding model for planning & fixing", "reg"),
        ],
        C_CTRL,
        body_size=11.5,
        line_gap=5.5,
    )
    draw_node(
        draw, 432, 130, 368, 106,
        "Shared State Dict (Clipboard)",
        [
            ("Passed explicitly between stages:", "med"),
            ("No growing chat history across nodes", "reg"),
            ("intent, diagnosis, fix_plan, scratchpad", "mono"),
        ],
        C_CTRL,
        body_size=11.5,
        line_gap=5.5,
    )
    draw_node(
        draw, 818, 130, 368, 106,
        "Event Log & Telemetry",
        [
            ("Durable external audit trail (JSONL / DB):", "med"),
            ("Tool calls, errors, artifacts, token costs", "reg"),
            ("Emits async stage updates to streaming UI", "reg"),
        ],
        C_CTRL,
        body_size=11.5,
        line_gap=5.5,
    )

    # =========================================================================
    # 2. MIDDLE PANEL — DETERMINISTIC ORCHESTRATOR PIPELINE (Blue)
    # =========================================================================
    draw_panel(draw, 30, 304, 1172, 266, "Deterministic Orchestrator Pipeline (Python + LangChain)", "#60a5fa")

    # Input: Bug Report (x=46..170, w=124)
    draw_node(
        draw, 46, 340, 124, 212,
        "Bug Report",
        [
            ("Text + optional", "reg"),
            ("screenshot", "reg"),
            ("via endpoint", "reg"),
            ("or CLI runner", "reg"),
        ],
        C_INPUT,
        badge="INPUT",
        body_size=11.5,
        line_gap=6.5,
    )

    # Stage 1: Extract Intent (x=192..374, w=182)
    draw_node(
        draw, 192, 340, 182, 212,
        "Extract Intent",
        [
            ("with_structured_output", "mono"),
            ("Pydantic BugIntent:", "med"),
            ("• is_bug_report, page", "mono_dim"),
            ("• expected, actual", "mono_dim"),
            ("• possible_failure", "mono_dim"),
        ],
        C_STAGE,
        badge="STAGE 1",
        body_size=11.3,
        line_gap=6.0,
    )

    # Stage 2: Repro & Classify (x=446..706, w=260)
    draw_node(
        draw, 446, 340, 260, 212,
        "Repro & Classify",
        [
            ("Single combined repro + triage:", "med"),
            ("feature_map.md + deepagents FS", "mono_dim"),
            ("(no vector DB) + ReproPlan JSON", "reg"),
            ("-> DiagnosticReport tag:", "med"),
            ("ui_functional | data_state", "mono_dim"),
            ("config_env | infra_dependency", "mono_dim"),
            ("unreproducible | other", "mono_dim"),
        ],
        C_STAGE,
        badge="STAGE 2",
        body_size=11.2,
        line_gap=5.2,
    )

    # Stage 3: Fix Planner (x=780..948, w=168)
    draw_node(
        draw, 780, 340, 168, 212,
        "Fix Planner",
        [
            ("Read-only file tools", "reg"),
            ("-> structured FixPlan:", "med"),
            ("• target files", "reg"),
            ("• root cause", "reg"),
            ("• exact edit steps", "reg"),
        ],
        C_STAGE,
        badge="STAGE 3",
        body_size=11.4,
        line_gap=6.2,
    )

    # Stage 4: Fixer & Verify (x=1016..1186, w=170)
    draw_node(
        draw, 1016, 340, 170, 212,
        "Fixer & Verify",
        [
            ("Applies patch in sandbox", "reg"),
            ("Replays saved plan:", "reg"),
            ("repro_plan.json", "mono_dim"),
            ("until FAIL -> PASS", "med"),
            ("(within max retries)", "reg"),
        ],
        C_STAGE,
        badge="STAGE 4",
        body_size=11.3,
        line_gap=6.0,
    )

    # Horizontal pipeline arrows + cleanly separated pills (72px, 74px, 68px gaps!)
    mid_y = 448
    draw_arrow(draw, [(170, mid_y), (190, mid_y)], ARROW_MAIN, width=2.4)

    draw_arrow(draw, [(374, mid_y), (444, mid_y)], ARROW_MAIN, width=2.4)
    draw_pill(draw, 409, 416, "bug report", ARROW_MAIN, font_size=9.8, pad_x=6.0)

    draw_arrow(draw, [(706, mid_y), (778, mid_y)], ARROW_MAIN, width=2.4)
    draw_pill(draw, 742, 416, "code bug", ARROW_MAIN, font_size=9.8, pad_x=6.0)

    draw_arrow(draw, [(948, mid_y), (1014, mid_y)], ARROW_MAIN, width=2.4)
    draw_pill(draw, 981, 416, "FixPlan", ARROW_MAIN, font_size=9.8, pad_x=6.0)

    # Dashed bidirectional arrows from Control Plane -> Pipeline
    draw_arrow(draw, [(230, 238), (230, 302)], ARROW_CTRL, width=2.2, dashed=True, both_ends=True)
    draw_arrow(draw, [(616, 238), (616, 302)], ARROW_CTRL, width=2.2, dashed=True, both_ends=True)
    draw_arrow(draw, [(1002, 238), (1002, 302)], ARROW_CTRL, width=2.2, dashed=True, both_ends=True)

    # =========================================================================
    # 3. BOTTOM-LEFT PANEL — HUMAN-IN-THE-LOOP & EARLY EXITS (Amber)
    # =========================================================================
    draw_panel(draw, 30, 676, 430, 290, "Human-in-the-Loop & Early Exits", "#fbbf24", title_bottom=True)

    draw_node(
        draw, 46, 696, 192, 224,
        "Halt (Not a Bug)",
        [
            ("Stops pipeline early", "med"),
            ("when is_bug_report", "reg"),
            ("is False (not_a_bug)", "reg"),
            ("", "spacer"),
            ("Vague bug reports", "reg"),
            ("proceed as", "reg"),
            ("exploratory_fallback", "mono_dim"),
        ],
        C_HUMAN,
        badge="GATE 1",
        body_size=12.0,
        line_gap=6.8,
    )

    draw_node(
        draw, 252, 696, 192, 224,
        "Human / Ops Review",
        [
            ("Escalates outages or", "med"),
            ("unreproducible bugs", "med"),
            ("", "spacer"),
            ("Attaches failure proof:", "reg"),
            ("• screenshot", "mono_dim"),
            ("• trace.zip", "mono_dim"),
            ("• console & net logs", "mono_dim"),
        ],
        C_HUMAN,
        badge="GATE 2",
        body_size=12.0,
        line_gap=6.8,
    )

    # =========================================================================
    # 4. BOTTOM-CENTER PANEL — DISPOSABLE EXECUTION SANDBOX (Green)
    # =========================================================================
    draw_panel(
        draw, 478, 676, 724, 290,
        "Disposable Execution Sandbox (Local Prototype -> Modal Sandboxes)",
        "#4ade80",
        title_bottom=True,
    )

    draw_node(
        draw, 494, 696, 222, 224,
        "Monorepo + Feature Map",
        [
            ("deepagents Filesystem", "med"),
            ("(virtual_mode / Modal)", "med"),
            ("", "spacer"),
            ("ls / glob / grep / read", "mono_dim"),
            ("Deny .env & node_modules", "reg"),
            ("", "spacer"),
            ("Destroyed on session exit", "reg"),
        ],
        C_SANDBOX,
        badge="ISOLATED",
        body_size=12.0,
        line_gap=7.2,
    )

    draw_node(
        draw, 736, 696, 240, 224,
        "Playwright Runner",
        [
            ("Runs declarative", "reg"),
            ("repro_plan.json + trace", "mono_dim"),
            ("", "spacer"),
            ("Captures runtime proof:", "med"),
            ("• console errors", "reg"),
            ("• 4xx / 5xx responses", "reg"),
            ("• screenshots & trace.zip", "reg"),
        ],
        C_SANDBOX,
        badge="PROOF",
        body_size=11.9,
        line_gap=6.8,
    )

    draw_node(
        draw, 1004, 696, 182, 224,
        "Verified Output",
        [
            ("Green Playwright test", "med"),
            ("(FAIL -> PASS)", "mono_dim"),
            ("", "spacer"),
            ("Deliverables:", "med"),
            ("• git diff / PR", "reg"),
            ("• before/after proof", "reg"),
        ],
        C_SANDBOX,
        badge="DONE",
        body_size=12.0,
        line_gap=7.2,
    )

    # Internal Sandbox arrow: Playwright Runner -> Verified Output
    draw_arrow(draw, [(976, 808), (1002, 808)], ARROW_SANDBOX, width=2.6)

    # =========================================================================
    # ROUTING CHANNEL: PIPELINE (y=552) <-> BOTTOM ROW (y=696)
    # Clean two-tier horizontal rails: y=608 (upper), y=622 (amber + stage 4), y=652 (stage 2 branch)
    # =========================================================================
    # Amber Gate 1: Stage 1 -> Ask User / Clarify
    draw_arrow(draw, [(282, 552), (282, 622), (142, 622), (142, 694)], ARROW_HUMAN, width=2.4)
    draw_pill(draw, 212, 622, "not_a_bug", ARROW_HUMAN, font_size=10.2)

    # Amber Gate 2: Stage 2 (left) -> Human / Ops Review
    draw_arrow(draw, [(486, 552), (486, 622), (348, 622), (348, 694)], ARROW_HUMAN, width=2.4)
    draw_pill(draw, 417, 622, "infra / unreproducible", ARROW_HUMAN, font_size=9.8)

    # Green Stage 3 <-> Monorepo (read-only, dashed)
    draw_arrow(
        draw,
        [(864, 552), (864, 608), (686, 608), (686, 694)],
        ARROW_SANDBOX,
        width=2.1,
        dashed=True,
        both_ends=True,
    )
    draw_pill(draw, 775, 608, "read-only", ARROW_SANDBOX, font_size=10.0)

    # Green Stage 2 <-> Monorepo + Playwright (tools + repro)
    draw_arrow(draw, [(596, 552), (596, 694)], ARROW_SANDBOX, width=2.5, both_ends=True)
    # Horizontal branch to Playwright Runner (clean dark halo bridge over dashed line at x=686)
    draw_arrow(
        draw,
        [(596, 652), (786, 652), (786, 694)],
        ARROW_SANDBOX,
        width=2.5,
        both_ends=False,
        end_head=True,
        halo_bg=BG,
    )
    draw.ellipse([(596 - 4) * S, (652 - 4) * S, (596 + 4) * S, (652 + 4) * S], fill=ARROW_SANDBOX)
    draw_pill(draw, 596, 608, "tools + repro", ARROW_SANDBOX, font_size=10.0)

    # Green Stage 4 <-> Playwright Runner (patch & re-test)
    draw_arrow(
        draw,
        [(1100, 552), (1100, 622), (918, 622), (918, 694)],
        ARROW_SANDBOX,
        width=2.5,
        both_ends=True,
    )
    draw_pill(draw, 1009, 622, "patch & re-test", ARROW_SANDBOX, font_size=10.0)

    # =========================================================================
    # 5. RIGHT-SIDE PANEL — REAL-TIME STREAMING UI LAYER (Cyan / Teal)
    # =========================================================================
    draw_panel(
        draw, 1294, 94, 276, 872,
        "Real-Time Streaming UI",
        "#22d3ee",
        subtitle="Decoupled from execution",
    )

    draw_node(
        draw, 1310, 156, 244, 198,
        "Redis Streams",
        [
            ("Buffers step transitions", "med"),
            ("without blocking execution", "med"),
            ("", "spacer"),
            ("Decouples agent runtime", "reg"),
            ("from frontend fan-out", "reg"),
            ("Ordered, durable event log", "reg"),
        ],
        C_STREAM,
        badge="BUFFER",
        body_size=12.0,
        line_gap=6.8,
    )

    draw_node(
        draw, 1310, 434, 244, 198,
        "SSE Server",
        [
            ("Subscribes to Redis stream", "med"),
            ("Broadcasts Server-Sent", "reg"),
            ("Events to active clients", "reg"),
            ("", "spacer"),
            ("text/event-stream", "mono_dim"),
            ("Lightweight, one-way push", "reg"),
        ],
        C_STREAM,
        badge="BROADCAST",
        body_size=12.0,
        line_gap=6.8,
    )

    draw_node(
        draw, 1310, 712, 244, 234,
        "Live Timeline UI (Frontend)",
        [
            ("Real-time dashboard view:", "med"),
            ("• Active spinners per stage", "reg"),
            ("• Step-by-step progress", "reg"),
            ("• Failing screenshots", "reg"),
            ("• Live code diffs & traces", "reg"),
            ("", "spacer"),
            ("Zero polling overhead", "mono_dim"),
        ],
        C_STREAM,
        badge="FRONTEND",
        title_size=13.4,
        body_size=12.0,
        line_gap=6.8,
    )

    # Vertical streaming arrows inside Cyan panel
    draw_arrow(draw, [(1432, 354), (1432, 432)], ARROW_STREAM, width=2.5)
    draw_pill(draw, 1432, 393, "stream subscribe", ARROW_STREAM, font_size=10.0)

    draw_arrow(draw, [(1432, 632), (1432, 710)], ARROW_STREAM, width=2.5)
    draw_pill(draw, 1432, 671, "SSE push", ARROW_STREAM, font_size=10.0)

    # Async state events bus: Event Log + Orchestrator Pipeline -> Redis Streams
    # Cleanly centered in the 92px gutter (x=1202..1294, center=1248)
    draw_arrow(
        draw,
        [(1186, 182), (1248, 182), (1248, 255), (1308, 255)],
        ARROW_STREAM,
        width=2.4,
        end_head=True,
    )
    draw_arrow(
        draw,
        [(1202, 352), (1248, 352), (1248, 255)],
        ARROW_STREAM,
        width=2.1,
        dashed=True,
        end_head=False,
    )
    draw.ellipse([(1248 - 4) * S, (255 - 4) * S, (1248 + 4) * S, (255 + 4) * S], fill=ARROW_STREAM)
    draw_pill(draw, 1248, 294, ["async state", "events"], ARROW_STREAM, font_size=9.5, pad_x=6.5)

    # =========================================================================
    # BOTTOM LEGEND BAR (All 5 Layers)
    # =========================================================================
    legend_y = 998
    legend_items = [
        ("#a855f7", "Shared Control Services"),
        ("#3b82f6", "Orchestrator Pipeline"),
        ("#f59e0b", "Human Escalation Gates"),
        ("#22c55e", "Disposable Sandbox (Local / Modal)"),
        ("#06b6d4", "Real-Time Streaming UI"),
    ]
    lx = 32
    f_leg = f_sans(12.5, "med")
    for col, label in legend_items:
        rrect(draw, lx, legend_y, 15, 15, 4, col)
        lb = draw.textbbox((0, 0), label, font=f_leg)
        draw.text(((lx + 23) * S - lb[0], (legend_y + 1.5) * S - lb[1]), label, fill=MUTED_TEXT, font=f_leg)
        lx += int((lb[2] - lb[0]) / S) + 60

    final = img.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    final.save(OUT_PNG, "PNG", optimize=True)
    print(f"Saved {OUT_PNG} ({OUT_PNG.stat().st_size} bytes, {final.size[0]}x{final.size[1]})")


if __name__ == "__main__":
    render()
