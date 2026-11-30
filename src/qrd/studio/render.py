"""Render a checked script into a video: Manim scenes drawn from real data, narration, ffmpeg.

Runs inside the studio image (Manim, LaTeX and ffmpeg installed). Charts are drawn from the study
result's stored curves, never from numbers a model wrote. Narration is cached by its exact text;
without an API key or in replay mode the scene uses silence of the estimated length, so offline
replays still produce a complete video at no cost.
"""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
from typing import Any

from qrd.ledger import Ledger
from qrd.settings import Settings
from qrd.studio.script import DISCLAIMER, Script

# Google palette, on a dark background
BG, FG, MUTED = "#202124", "#E8EAED", "#9AA0A6"
BLUE, RED, YELLOW, GREEN = "#4285F4", "#EA4335", "#FBBC05", "#34A853"
FORMATS = {"short": (1080, 1920), "explainer": (1280, 720)}
TTS_MODEL = os.environ.get("QRD_TTS_MODEL", "gpt-4o-mini-tts-2025-12-15")
TTS_VOICE = os.environ.get("QRD_TTS_VOICE", "alloy")
WORDS_PER_SECOND = 2.6
TTS_USD_PER_SECOND = 0.00025          # about 1.5 cents per minute of speech (list price, 2026-11)


def _run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                          "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


def narrate(settings: Settings, ledger: Ledger, text: str, run_id: str) -> tuple[Path, float]:
    """Speech for one scene: cached by text; silence when no key, in replay mode, or over budget."""
    cache = settings.data_dir / "studio" / "tts"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{TTS_MODEL}|{TTS_VOICE}|{text}".encode()).hexdigest()[:24]
    path = cache / f"{key}.mp3"
    if not path.exists():
        est = len(text.split()) / WORDS_PER_SECOND
        budget = float(settings.budget_usd or 25.0)
        can_call = (settings.model_mode != "replay" and os.environ.get("OPENAI_API_KEY")
                    and ledger.total_cost() + est * TTS_USD_PER_SECOND * 2 < budget)
        if can_call:
            from openai import OpenAI
            resp = OpenAI().audio.speech.create(model=TTS_MODEL, voice=TTS_VOICE, input=text,
                                                instructions="Calm, clear, friendly teacher. Moderate pace.",
                                                response_format="mp3")
            path.write_bytes(resp.read())
            secs = _duration(path)
            ledger.record_call(run_id=run_id, agent="narrator", model=TTS_MODEL, mode=settings.model_mode,
                               input_tokens=len(text) // 4, output_tokens=int(secs * 21),
                               cost_usd=secs * TTS_USD_PER_SECOND + len(text) / 4 * 0.6e-6, ok=True,
                               note="text-to-speech; cost estimated from audio length")
        else:
            silent = cache / f"silent-{max(1, round(est * 10))}.mp3"
            if not silent.exists():
                _run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", f"{est:.1f}",
                      "-q:a", "9", str(silent)])
            return silent, est
    return path, _duration(path)


# --- scenes ---------------------------------------------------------------------------------------

def _series(curve: dict[str, float]) -> tuple[list[float], list[float]]:
    xs, ys = [], []
    for k, v in curve.items():
        d = date.fromisoformat(k)
        xs.append(d.year + (d.month - 0.5) / 12)
        ys.append(v)
    return xs, ys


def _scene_class(kind: str, scene: Any, facts: dict, fmt: str, seconds: float):
    import manim as mn

    vertical = fmt == "short"
    title_size = 44 if vertical else 40
    body_size = 30 if vertical else 28

    def caption(text: str, size: int = body_size):
        # one Text per line, centred: Manim's Paragraph misplaces glyphs when centring
        lines = [mn.Text(line, font_size=size, color=FG) for line in _wrap(text, 26 if vertical else 48)]
        return mn.VGroup(*lines).arrange(mn.DOWN, buff=0.18)

    class S(mn.Scene):
        def fit(self, m, wf: float = 0.88, hf: float = 0.85):
            """Shrink anything wider or taller than the frame (titles, tables on a vertical video)."""
            if m.width > self.camera.frame_width * wf:
                m.scale_to_fit_width(self.camera.frame_width * wf)
            if m.height > self.camera.frame_height * hf:
                m.scale_to_fit_height(self.camera.frame_height * hf)
            return m.move_to(mn.ORIGIN)

        def construct(self):
            self.camera.background_color = BG
            spent = 0.0
            if kind == "title":
                t = caption(scene.on_screen or facts["title"], title_size).set_color(FG)
                sub = mn.Text("A QRD backtest", font_size=body_size - 6, color=BLUE)
                self.fit(mn.VGroup(t, sub).arrange(mn.DOWN, buff=0.5))
                self.play(mn.Write(t), run_time=1.5); self.play(mn.FadeIn(sub), run_time=0.5); spent = 2.0
            elif kind == "statement":
                t = self.fit(caption(scene.on_screen or ""))
                self.play(mn.FadeIn(t, shift=mn.UP * 0.3), run_time=1.0); spent = 1.0
            elif kind == "formula":
                try:
                    f = mn.MathTex(scene.latex, color=FG, font_size=48 if vertical else 44)
                except Exception:                      # bad LaTeX: show it as plain text
                    f = mn.Text(scene.latex, font_size=26, color=FG)
                cap = caption(scene.on_screen, body_size - 4) if scene.on_screen else None
                self.fit(mn.VGroup(f, cap).arrange(mn.DOWN, buff=0.6) if cap is not None else f)
                self.play(mn.Write(f), run_time=2.0); spent = 2.0
                if cap is not None:
                    self.play(mn.FadeIn(cap), run_time=0.5); spent += 0.5
            elif kind in ("curves", "weights"):
                spent = self._chart(kind)
            elif kind == "checks":
                rows = []
                for c in facts["checks"]:
                    ok = c["passed"]
                    rows.append(mn.Text(f"{'PASS' if ok else 'FAIL'}  {c['name'].replace('_', ' ')}",
                                        font_size=body_size - 4, color=GREEN if ok else RED))
                g = mn.VGroup(*rows).arrange(mn.DOWN, aligned_edge=mn.LEFT, buff=0.35)
                head = mn.Text("Verdict gate", font_size=title_size - 6, color=FG).next_to(g, mn.UP, buff=0.6)
                self.fit(mn.VGroup(head, g))
                self.play(mn.FadeIn(head), run_time=0.5)
                self.play(mn.LaggedStart(*[mn.FadeIn(r, shift=mn.RIGHT * 0.2) for r in rows], lag_ratio=0.3),
                          run_time=2.0); spent = 2.5
            elif kind == "verdict":
                v = facts["verdict"].replace("_", " ").upper()
                big = mn.Text(v, font_size=96 if vertical else 80, color=GREEN if v == "PASS" else RED, weight=mn.BOLD)
                why = caption(scene.on_screen or (facts["reasons"][0] if facts["reasons"] else ""), body_size - 4)
                self.fit(mn.VGroup(big, why).arrange(mn.DOWN, buff=0.6))
                self.play(mn.GrowFromCenter(big), run_time=1.0); self.play(mn.FadeIn(why), run_time=0.5); spent = 1.5
            elif kind == "disclaimer":
                t = self.fit(caption(DISCLAIMER, body_size - 8).set_color(MUTED))
                self.play(mn.FadeIn(t), run_time=0.5); spent = 0.5
            self.wait(max(seconds - spent, 0.5))

        def _chart(self, which: str) -> float:
            curves = facts["curves"]
            w, h = (3.8, 6.0) if vertical else (11.0, 5.2)
            if which == "curves":
                series = [("strategy", curves["primary"], BLUE), ("buy and hold", curves["buy_and_hold"], RED),
                          ("same average exposure", curves["exposure_matched"], YELLOW)]
                ys_all = [math.log10(v) for _, c, _ in series for v in c.values() if v > 0]
                y_lo, y_hi = math.floor(min(ys_all) * 2) / 2, math.ceil(max(ys_all) * 2) / 2
                label = "growth of $1 (log scale)"
            else:
                series = [("share in the market", curves["primary_weight"], GREEN)]
                y_lo, y_hi, label = 0.0, 1.0, "share in the market"
            xs0, _ = _series(series[0][1])
            ax = mn.Axes(x_range=[math.floor(xs0[0]), math.ceil(xs0[-1]), 5 if vertical else 5],
                         y_range=[y_lo, y_hi, 0.5 if which == "curves" else 0.25], x_length=w, y_length=h,
                         axis_config={"color": MUTED, "font_size": 18,
                                      "decimal_number_config": {"num_decimal_places": 0, "group_with_commas": False}},
                         x_axis_config={"numbers_to_include": list(range(math.ceil(xs0[0] / 10) * 10, int(xs0[-1]) + 1, 10))})
            ylabels = mn.VGroup()
            if which == "curves":      # log axis: label whole powers of ten as dollars
                for k in range(math.ceil(y_lo), math.floor(y_hi) + 1):
                    ylabels.add(mn.Text(f"${10 ** k:,}", font_size=16, color=MUTED).next_to(ax.c2p(xs0[0], k), mn.LEFT, buff=0.15))
            else:
                for v in (0.0, 0.5, 1.0):
                    ylabels.add(mn.Text(f"{v:.0%}", font_size=16, color=MUTED).next_to(ax.c2p(xs0[0], v), mn.LEFT, buff=0.15))
            hs = date.fromisoformat(facts["holdout_start"])
            x_h = hs.year + (hs.month - 0.5) / 12
            shade = mn.Rectangle(width=ax.c2p(xs0[-1], 0)[0] - ax.c2p(x_h, 0)[0], height=h,
                                 fill_color=MUTED, fill_opacity=0.15, stroke_width=0)
            shade.move_to([(ax.c2p(xs0[-1], 0)[0] + ax.c2p(x_h, 0)[0]) / 2, ax.get_center()[1], 0])
            lines, keys = [], []
            for name, curve, color in series:
                xs, ys = _series(curve)
                ys = [math.log10(max(v, 1e-6)) for v in ys] if which == "curves" else ys
                step = max(1, len(xs) // 240)
                lines.append(ax.plot_line_graph(xs[::step] + [xs[-1]], ys[::step] + [ys[-1]], line_color=color,
                                                add_vertex_dots=False, stroke_width=3))
                keys.append(mn.VGroup(mn.Line(mn.ORIGIN, mn.RIGHT * 0.4, color=color, stroke_width=6),
                                      mn.Text(name, font_size=18, color=FG)).arrange(mn.RIGHT, buff=0.15))
            legend = mn.VGroup(*keys).arrange(mn.DOWN, aligned_edge=mn.LEFT, buff=0.2)
            head = mn.Text(label, font_size=22, color=FG)
            hold = mn.Text("holdout", font_size=16, color=MUTED).next_to(shade, mn.UP, buff=0.05)
            # everything drawn on the axes moves with them
            plot = mn.VGroup(ax, shade, ylabels, *lines, hold)
            self.fit(mn.VGroup(head, plot, legend).arrange(mn.DOWN, buff=0.35), hf=0.92)
            self.play(mn.FadeIn(head), mn.Create(ax), mn.FadeIn(ylabels), run_time=1.0)
            self.play(mn.FadeIn(shade), mn.FadeIn(hold), run_time=0.4)
            self.play(*[mn.Create(l) for l in lines], run_time=2.5)
            self.play(mn.FadeIn(legend), run_time=0.4)
            return 4.3

    S.__name__ = f"Scene_{kind}"
    return S


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur); cur = w
        else:
            cur = f"{cur} {w}".strip()
    return lines + ([cur] if cur else []) or [" "]


def render(settings: Settings, ledger: Ledger, script: Script, facts: dict) -> Path:
    import manim as mn
    out_dir = settings.data_dir / "videos" / facts["run_id"]
    work = out_dir / f"work-{script.format}"
    work.mkdir(parents=True, exist_ok=True)
    w, h = FORMATS[script.format]
    scenes = list(script.scenes) + [type(script.scenes[0])(kind="statement", narration=DISCLAIMER, on_screen="")]
    pieces = []
    for i, sc in enumerate(scenes):
        kind = "disclaimer" if i == len(scenes) - 1 else sc.kind
        audio, secs = narrate(settings, ledger, sc.narration, facts["run_id"])
        cfg = {"pixel_width": w, "pixel_height": h, "frame_rate": 30, "background_color": BG,
               "frame_height": 8.0, "frame_width": 8.0 * w / h, "media_dir": str(work / "media"),
               "output_file": f"scene{i:02d}", "disable_caching": True, "verbosity": "WARNING",
               "progress_bar": "none"}
        with mn.tempconfig(cfg):
            sc_obj = _scene_class(kind, sc, facts, script.format, secs + 0.4)()
            sc_obj.render()
            video = Path(sc_obj.renderer.file_writer.movie_file_path)
        piece = work / f"piece{i:02d}.mp4"
        _run(["ffmpeg", "-y", "-i", str(video), "-i", str(audio), "-c:v", "copy", "-c:a", "aac",
              "-b:a", "128k", "-af", "apad", "-shortest", str(piece)])
        pieces.append(piece)
    listing = work / "concat.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in pieces), encoding="utf-8")
    final = out_dir / f"{script.format}.mp4"
    _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(final)])
    (out_dir / f"{script.format}.script.json").write_text(script.model_dump_json(indent=1), encoding="utf-8")
    return final
