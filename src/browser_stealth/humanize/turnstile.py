"""Совместимый фасад решения Cloudflare Turnstile."""

from .page.turnstile import detect_cf_turnstile, is_cf_turnstile_solved, solve_cf_turnstile

__all__ = [
    "detect_cf_turnstile",
    "is_cf_turnstile_solved",
    "solve_cf_turnstile",
]
