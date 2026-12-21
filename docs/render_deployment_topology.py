"""Generate the Bug Finder Orchestrator runtime & container topology diagram (1600x980 PNG).

Uses Pillow at 2x supersampling (3200x1960 -> LANCZOS downsample to 1600x980)
for razor-sharp typography, rounded orthogonal arrows, and subtle depth.
Run: python3 docs/render_deployment_topology.py
"""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_PNG = REPO_ROOT / "docs" / "deployment_topology.png"

# Render at 2x resolution then LANCZOS-downsample for razor-sharp anti-aliasing
S = 2
W, H = 1600, 980

# macOS native studio typography (Helvetica Neue + Menlo) with Linux Liberation fallback
FONT_SANS_PATH = "/System/Library/Fonts/HelveticaNeue.ttc"
FONT_MONO_PATH = "/System/Library/Fonts/Menlo.ttc"
IDX_REG = 0
IDX_BOLD = 1
IDX_MED = 10

LINUX_SANS_REG = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
LINUX_SANS_BOLD = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
LINUX_MONO_REG = "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"
LINUX_MONO_BOLD = "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"

# Palette — clean dark slate theme matching docs/architecture_v2.png
BG = "#0b1120"
PANEL_BG = "#0f172a"
PANEL_STROKE = "#23324a"
TITLE_COLOR = "#f8fafc"
SUBTITLE_COLOR = "#94a3b8"
MUTED_TEXT = "#cbd5e1"

# Node styles: (fill, header_tint, stroke, title_color, body_color, badge_bg)
C_CLIENT = ("#082534", "#0c3547", "#06b6d4", "#ecfeff", "#a5f3fc", "#22d3ee")
C_ORCH = ("#132042", "#172957", "#3b82f6", "#eff6ff", "#bfdbfe", "#60a5fa")
C_ORCH_INNER = ("#192a54", "#1f3366", "#60a5fa", "#f8fafc", "#bfdbfe", "#93c5fd")
C_SANDBOX = ("#092618", "#0d3622", "#22c55e", "#f0fdf4", "#bbf7d0", "#4ade80")
C_CLOUD = ("#211145", "#2d165e", "#a855f7", "#faf5ff", "#e9d5ff", "#c084fc")

ARROW_CLIENT = "#22d3ee"
ARROW_ORCH = "#60a5fa"
ARROW_SANDBOX = "#4ade80"
ARROW_CLOUD = "#c084fc"


def f_sans(size: float, weight: str = "reg") -> ImageFont.FreeTypeFont:
    px = int(round(size * S))
    if Path(FONT_SANS_PATH).is_file():
        idx = {"reg": IDX_REG, "med": IDX_MED, "bold": IDX_BOLD}[weight]
        return ImageFont.truetype(FONT_SANS_PATH, px, index=idx)
    fallback = LINUX_SANS_BOLD if weight in ("med", "bold") else LINUX_SANS_REG
    return ImageFont.truetype(fallback, px)


def f_mono(size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
    px = int(round(size * S))
    if Path(FONT_MONO_PATH).is_file():
        return ImageFont.truetype(FONT_MONO_PATH, px, index=1 if bold else 0)
    fallback = LINUX_MONO_BOLD if bold else LINUX_MONO_REG
    return ImageFont.truetype(fallback, px)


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

    if subtitle and not title_bottom:
        font_sub = f_sans(10.0, "med")
        draw.text(((dot_x + 14) * S, (ty + 17) * S), subtitle.upper(), fill="#94a3b8", font=font_sub)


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

    rrect(draw, x + 3, y + 5, w, h, 13, "#04070f")
    rrect(draw, x + 1, y + 2, w, h, 13, "#060b17")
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
    head_size: float = 9.5,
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
        _draw_arrowhead(draw, sampled[-2], sampled[-1], color, size=head_size)
    if both_ends:
        _draw_arrowhead(draw, sampled[1], sampled[0], color, size=head_size)


def draw_pill(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    lines: str | list[str],
    color: str,
    font_size: float = 10.0,
    pad_x: float = 7.0,
    pad_y: float = 4.0,
    halo_bg: str = BG,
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

    rrect(draw, x0 - 2.5, y0 - 2.5, bw + 5, bh + 5, 8, halo_bg)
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
    draw.text(
        (30 * S, 18 * S),
        "Bug Finder Orchestrator \u2014 Runtime & Container Topology",
        fill=TITLE_COLOR,
        font=f_sans(25.5, "bold"),
    )
    draw.text(
        (30 * S, 54 * S),
        "Physical Deployment Boundaries: Always-On Python App vs. Per-Run Disposable Sandboxes vs. Managed Cloud",
        fill=SUBTITLE_COLOR,
        font=f_sans(13.2, "reg"),
    )

    # =========================================================================
    # 1. LEFT COLUMN — CLIENT LAYER (x=30..314, w=284, y=96..896)
    # =========================================================================
    draw_panel(
        draw, 30, 96, 284, 800,
        "Client Layer",
        ARROW_CLIENT,
        subtitle="User & Browser",
    )

    draw_node(
        draw, 46, 160, 252, 232,
        "CLI / Webhook Caller",
        [
            ("Entrypoint trigger:", "med"),
            ("Submits POST /bugs with", "reg"),
            ("text + optional screenshot", "reg"),
            ("", "spacer"),
            ("Payload & return:", "med"),
            ("• bug report payload", "mono_dim"),
            ("• receives run_id & diff", "mono_dim"),
        ],
        C_CLIENT,
        badge="TRIGGER",
        body_size=11.8,
        line_gap=6.2,
    )

    draw_node(
        draw, 46, 540, 252, 332,
        "Live Timeline UI",
        [
            ("TypeScript web app", "med"),
            ("(Vercel / Cloudflare Pages)", "reg"),
            ("", "spacer"),
            ("Consumes SSE stream:", "med"),
            ("text/event-stream", "mono_dim"),
            ("", "spacer"),
            ("Renders in real time:", "med"),
            ("• active stage spinners", "reg"),
            ("• failing screenshots", "reg"),
            ("• live code diffs & traces", "reg"),
        ],
        C_CLIENT,
        badge="BROWSER",
        body_size=11.8,
        line_gap=6.5,
    )

    # =========================================================================
    # 2. CENTER-TOP PANEL — CONTAINER 1: ORCHESTRATOR APP (x=412..1148, w=736)
    # =========================================================================
    draw_panel(
        draw, 412, 96, 736, 422,
        "Container 1: Orchestrator App (Always On)",
        ARROW_ORCH,
        subtitle="One Python 3.11+ Linux Container (Modal / Railway / Fly.io)",
    )

    draw_node(
        draw, 430, 160, 338, 148,
        "HTTP API & SSE Server",
        [
            ("POST /bugs entrypoint", "mono_dim"),
            ("GET /events (text/event-stream)", "mono_dim"),
            ("Subscribes to Redis Streams", "reg"),
        ],
        C_ORCH,
        badge="FASTAPI",
        body_size=11.5,
        line_gap=5.8,
    )

    draw_node(
        draw, 792, 160, 338, 148,
        "Shared Control Modules",
        [
            ("Model Router (get_model)", "mono_dim"),
            ("Shared State Dict (in RAM)", "mono_dim"),
            ("Event Logger (JSONL / DB)", "mono_dim"),
        ],
        C_ORCH,
        badge="IN-PROCESS",
        body_size=11.5,
        line_gap=5.8,
    )

    # Bottom row inside Container 1: Pipeline Functions (x=430..1130, w=700, y=334..496, h=162)
    px, py, pw, ph = 430, 334, 700, 162
    rrect(draw, px + 3, py + 5, pw, ph, 13, "#04070f")
    rrect(draw, px + 1, py + 2, pw, ph, 13, "#060b17")
    rrect(draw, px, py, pw, ph, 13, C_ORCH[0], C_ORCH[2], width=1.6)

    ft_pipe = f_sans(13.8, "bold")
    draw.text(
        ((px + 14) * S, (py + 12) * S),
        "Pipeline Functions (Same Python Process \u2014 NOT Separate Containers)",
        fill=C_ORCH[3],
        font=ft_pipe,
    )

    # 4 inner mini-cards inside Pipeline Functions
    stages = [
        ("1. Extract Intent", "BugIntent JSON"),
        ("2. Repro & Classify", "Playwright + Tag"),
        ("3. Fix Planner", "Read-only FixPlan"),
        ("4. Fixer & Verify", "Patch + Re-test"),
    ]
    mx_start = px + 16
    mw = 150
    mgap = 22
    my = py + 44
    mh = 76
    for idx, (st_title, st_sub) in enumerate(stages):
        mx = mx_start + idx * (mw + mgap)
        rrect(draw, mx, my, mw, mh, 10, C_ORCH_INNER[0], C_ORCH_INNER[2], width=1.4)
        fb_m = f_mono(9.0, bold=True)
        stage_tag = f"FN {idx + 1}"
        bb = draw.textbbox((0, 0), stage_tag, font=fb_m)
        bw = (bb[2] - bb[0]) / S + 10
        bh = (bb[3] - bb[1]) / S + 5
        rrect(draw, mx + 10, my + 9, bw, bh, 5, C_ORCH_INNER[5])
        draw.text(((mx + 15) * S - bb[0], (my + 11.5) * S - bb[1]), stage_tag, fill="#08101e", font=fb_m)

        f_st = f_sans(12.2, "bold")
        tb_s = draw.textbbox((0, 0), st_title, font=f_st)
        draw.text(((mx + 10) * S - tb_s[0], (my + 31) * S - tb_s[1]), st_title, fill="#f8fafc", font=f_st)

        f_ss = f_sans(10.8, "reg")
        tb_sub = draw.textbbox((0, 0), st_sub, font=f_ss)
        draw.text(((mx + 10) * S - tb_sub[0], (my + 52) * S - tb_sub[1]), st_sub, fill="#bfdbfe", font=f_ss)

        if idx < len(stages) - 1:
            ax1 = mx + mw + 1
            ax2 = mx + mw + mgap - 1
            ay = my + mh / 2
            draw_arrow(draw, [(ax1, ay), (ax2, ay)], ARROW_ORCH, width=2.0, head_size=7.0)

    f_cap = f_sans(11.3, "med")
    draw.text(
        ((px + 16) * S, (py + 134) * S),
        "Passes state dict in memory (zero network hops between stages)",
        fill="#93c5fd",
        font=f_cap,
    )

    # =========================================================================
    # 3. CENTER-BOTTOM PANEL — CONTAINER 2: DISPOSABLE SANDBOX (y=598..896)
    # =========================================================================
    draw_panel(
        draw, 412, 598, 736, 298,
        "Container 2: Disposable Sandbox (Local -> Modal Sandboxes) \u2022 Destroyed on Exit",
        ARROW_SANDBOX,
        title_bottom=True,
    )

    draw_node(
        draw, 430, 620, 304, 230,
        "Target App Clone + Feature Map",
        [
            ("Clean git clone per bug run", "med"),
            ("Reads feature_map.md", "reg"),
            ("", "spacer"),
            ("deepagents FS backend:", "med"),
            ("• ls / glob / grep / read", "mono_dim"),
            ("• deny .env & node_modules", "reg"),
            ("• isolated from Container 1", "reg"),
        ],
        C_SANDBOX,
        badge="ISOLATED FS",
        body_size=11.7,
        line_gap=6.2,
    )

    draw_node(
        draw, 826, 620, 304, 230,
        "Playwright + Chromium Runner",
        [
            ("Runs declarative", "reg"),
            ("repro_plan.json + trace", "mono_dim"),
            ("", "spacer"),
            ("Captures failure & pass proof:", "med"),
            ("• console & 4xx/5xx logs", "reg"),
            ("• screenshots & trace.zip", "reg"),
        ],
        C_SANDBOX,
        badge="NODE.JS 18+",
        body_size=11.7,
        line_gap=6.2,
    )

    # Internal arrow inside Sandbox between Target App Clone <-> Playwright Runner
    draw_arrow(draw, [(736, 744), (824, 744)], ARROW_SANDBOX, width=2.4, both_ends=True, head_size=8.5)
    draw_pill(draw, 780, 718, "tests app", ARROW_SANDBOX, font_size=9.2, pad_x=5.5, halo_bg=PANEL_BG)

    # =========================================================================
    # 4. RIGHT COLUMN — MANAGED CLOUD SERVICES (x=1252..1570, w=318, y=96..896)
    # =========================================================================
    draw_panel(
        draw, 1252, 96, 318, 800,
        "Managed Cloud Services",
        ARROW_CLOUD,
        subtitle="External (Not Your Containers)",
    )

    draw_node(
        draw, 1268, 160, 286, 196,
        "OpenAI API",
        [
            ("Hosts vision, triage &", "med"),
            ("coding models (OpenAI cloud)", "reg"),
            ("", "spacer"),
            ("HTTPS via langchain-openai", "reg"),
            ("Auth: OPENAI_API_KEY", "mono_dim"),
        ],
        C_CLOUD,
        badge="MODEL HOST",
        body_size=11.8,
        line_gap=6.2,
    )

    draw_node(
        draw, 1268, 400, 286, 196,
        "LangSmith",
        [
            ("Nested LLM traces, deepagents", "med"),
            ("tool loops & Docker spans", "reg"),
            ("", "spacer"),
            ("Prompt evals & regression runs", "reg"),
            ("Auth: LANGSMITH_API_KEY", "mono_dim"),
        ],
        C_CLOUD,
        badge="TRACES & EVALS",
        body_size=11.8,
        line_gap=6.2,
    )

    draw_node(
        draw, 1268, 640, 286, 232,
        "Redis Streams",
        [
            ("Buffers stage transitions", "med"),
            ("without blocking pipeline", "med"),
            ("", "spacer"),
            ("Feeds SSE subscribers", "reg"),
            ("Ordered, durable event log", "reg"),
            ("Auth: REDIS_URL", "mono_dim"),
        ],
        C_CLOUD,
        badge="EVENT BUFFER",
        body_size=11.8,
        line_gap=6.2,
    )

    # =========================================================================
    # CROSS-ZONE ORTHOGONAL ARROWS (ZERO OVERLAPS)
    # =========================================================================
    # Left gutter (x=314..412, cards 298..430)
    draw_arrow(draw, [(298, 224), (428, 224)], ARROW_CLIENT, width=2.4)
    draw_pill(draw, 363, 224, "POST /bugs", ARROW_CLIENT, font_size=10.0)

    draw_arrow(draw, [(430, 278), (363, 278), (363, 690), (300, 690)], ARROW_CLIENT, width=2.4)
    draw_pill(draw, 363, 480, "SSE stream", ARROW_CLIENT, font_size=10.0)

    # Middle vertical channel (y=518..598) between Container 1 (y=496) & Container 2 (y=620)
    draw_arrow(draw, [(584, 496), (584, 618)], ARROW_SANDBOX, width=2.5, both_ends=True)
    draw_pill(draw, 584, 558, "boot + remote exec", ARROW_SANDBOX, font_size=10.0)

    draw_arrow(draw, [(976, 496), (976, 618)], ARROW_SANDBOX, width=2.5, both_ends=True)
    draw_pill(draw, 976, 558, "logs, trace.zip & diff", ARROW_SANDBOX, font_size=10.0)

    # Right gutter (x=1148..1252, cards 1130..1268)
    # 1. Shared Control Modules -> OpenAI API
    draw_arrow(draw, [(1130, 212), (1266, 212)], ARROW_CLOUD, width=2.4)
    draw_pill(draw, 1200, 212, "HTTPS calls", ARROW_CLOUD, font_size=10.0)

    # 2. Shared Control Modules -> LangSmith (dashed)
    draw_arrow(draw, [(1130, 254), (1200, 254), (1200, 498), (1266, 498)], ARROW_CLOUD, width=2.2, dashed=True)
    draw_pill(draw, 1200, 430, "async traces", ARROW_CLOUD, font_size=10.0)

    # 3. Shared Control Modules / SSE <-> Redis Streams (cyan pub/sub, non-crossing)
    draw_arrow(
        draw,
        [(1130, 290), (1170, 290), (1170, 756), (1266, 756)],
        ARROW_CLIENT,
        width=2.4,
        both_ends=True,
    )
    draw_pill(draw, 1218, 756, "pub / sub", ARROW_CLIENT, font_size=10.0)

    # =========================================================================
    # BOTTOM LEGEND BAR (y=928..960)
    # =========================================================================
    legend_y = 928
    legend_items = [
        ("#06b6d4", "Client Layer (CLI & Browser)"),
        ("#3b82f6", "Container 1: Always-On Orchestrator (Python 3.11+)"),
        ("#22c55e", "Container 2: Disposable Sandbox (Local / Modal)"),
        ("#a855f7", "Managed Cloud Services (External)"),
    ]
    lx = 32
    f_leg = f_sans(12.5, "med")
    for col, label in legend_items:
        rrect(draw, lx, legend_y, 15, 15, 4, col)
        lb = draw.textbbox((0, 0), label, font=f_leg)
        draw.text(((lx + 23) * S - lb[0], (legend_y + 1.5) * S - lb[1]), label, fill=MUTED_TEXT, font=f_leg)
        lx += int((lb[2] - lb[0]) / S) + 56

    final = img.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    final.save(OUT_PNG, "PNG", optimize=True)
    print(f"Saved {OUT_PNG} ({OUT_PNG.stat().st_size} bytes, {final.size[0]}x{final.size[1]})")


if __name__ == "__main__":
    render()
