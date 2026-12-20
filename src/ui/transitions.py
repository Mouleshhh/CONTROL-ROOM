"""Lightweight cancelable Tkinter UI transitions (zero threads, zero bloat)."""

from __future__ import annotations

from typing import Callable

import customtkinter as ctk


def _ease_out_cubic(t: float) -> float:
    inv = 1.0 - max(0.0, min(1.0, t))
    return 1.0 - (inv * inv * inv)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    r = int(r1 + (r2 - r1) * t)
    g = int(g1 + (g2 - g1) * t)
    b = int(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


class TransitionManager:
    """Schedules cancelable ease-out micro-animations via root.after()."""

    def __init__(self, root: ctk.CTk, enabled_fn: Callable[[], bool]) -> None:
        self._root = root
        self._enabled_fn = enabled_fn
        self._jobs: dict[str, str] = {}

    def cancel(self, key: str) -> None:
        """Cancel any active animation sharing the same key."""
        job_id = self._jobs.pop(key, None)
        if job_id is not None:
            try:
                self._root.after_cancel(job_id)
            except Exception:
                pass

    def cancel_all(self) -> None:
        """Cancel all pending transitions (call during shutdown)."""
        for key in list(self._jobs.keys()):
            self.cancel(key)

    def animate_underline_glide(
        self,
        indicator: ctk.CTkFrame,
        start_x: int,
        end_x: int,
        width: int,
        *,
        y: int,
        duration_ms: int = 160,
        steps: int = 10,
    ) -> None:
        """Glide the active tab gold hairline underline smoothly."""
        key = "tab_underline"
        self.cancel(key)

        if not self._enabled_fn():
            indicator.configure(width=width)
            indicator.place(x=end_x, y=y)
            return

        step_ms = max(12, duration_ms // steps)

        def _tick(step: int) -> None:
            eased = _ease_out_cubic(step / steps)
            x = int(round(start_x + (end_x - start_x) * eased))
            try:
                indicator.configure(width=width)
                indicator.place(x=x, y=y)
            except Exception:
                self._jobs.pop(key, None)
                return
            if step < steps:
                self._jobs[key] = self._root.after(step_ms, _tick, step + 1)
            else:
                self._jobs.pop(key, None)

        _tick(1)

    def animate_content_reveal(
        self,
        widget: ctk.CTkBaseClass,
        *,
        start_pady: int = 18,
        end_pady: int = 0,
        duration_ms: int = 150,
        steps: int = 8,
    ) -> None:
        """Apply a brief stepped vertical entrance glide when switching views."""
        key = f"reveal_{id(widget)}"
        self.cancel(key)

        if not self._enabled_fn():
            widget.grid_configure(pady=(end_pady, 0))
            return

        step_ms = max(14, duration_ms // steps)

        def _tick(step: int) -> None:
            eased = _ease_out_cubic(step / steps)
            pad_top = int(round(start_pady + (end_pady - start_pady) * eased))
            try:
                widget.grid_configure(pady=(pad_top, 0))
            except Exception:
                self._jobs.pop(key, None)
                return
            if step < steps:
                self._jobs[key] = self._root.after(step_ms, _tick, step + 1)
            else:
                self._jobs.pop(key, None)

        _tick(0)

    def pulse_border(
        self,
        card: ctk.CTkFrame,
        peak_color: str,
        rest_color: str = "#3A3426",
        *,
        key: str | None = None,
        duration_ms: int = 560,
        steps: int = 10,
    ) -> None:
        """Subtle hairline border highlight flash on thermal/action state changes."""
        anim_key = key or f"pulse_{id(card)}"
        self.cancel(anim_key)

        if not self._enabled_fn():
            try:
                card.configure(border_color=rest_color)
            except Exception:
                pass
            return

        step_ms = max(25, duration_ms // steps)

        def _tick(step: int) -> None:
            # Quick rise to peak, graceful fade back to rest border.
            progress = step / steps
            color = (
                peak_color
                if progress <= 0.25
                else _blend_hex(peak_color, rest_color, (progress - 0.25) / 0.75)
            )
            try:
                card.configure(border_color=color)
            except Exception:
                self._jobs.pop(anim_key, None)
                return
            if step < steps:
                self._jobs[anim_key] = self._root.after(step_ms, _tick, step + 1)
            else:
                self._jobs.pop(anim_key, None)

        _tick(0)

    def bind_card_hover(
        self,
        card: ctk.CTkFrame,
        *,
        rest_border: str = "#2A2825",
        hover_border: str = "#D4AF5A",
    ) -> None:
        """Shift a card's hairline border subtly toward Kintsugi gold on hover."""

        def _on_enter(_event: object) -> None:
            if not self._enabled_fn():
                return
            try:
                card.configure(border_color=hover_border)
            except Exception:
                pass

        def _on_leave(event: object) -> None:
            # Only reset when pointer actually leaves the card bounds.
            try:
                px, py = card.winfo_pointerxy()
                cx, cy = card.winfo_rootx(), card.winfo_rooty()
                cw, ch = card.winfo_width(), card.winfo_height()
                if cx <= px <= cx + cw and cy <= py <= cy + ch:
                    return
                card.configure(border_color=rest_border)
            except Exception:
                pass

        card.bind("<Enter>", _on_enter, add="+")
        card.bind("<Leave>", _on_leave, add="+")
