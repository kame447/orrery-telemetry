"""Default and user-chosen colour and mark for each machine on the peer network.

Pure functions: no files, network, locks or caches.
"""

from __future__ import annotations

import hashlib
import re

_PEER_STYLE_PALETTE = (
    ("◆", "diamond", "solid", "local", "#f2b65a"),
    ("▲", "triangle", "dashed", "peer-a", "#68b6d6"),
    ("●", "circle", "dotted", "peer-b", "#b48ef0"),
    ("■", "square", "double", "peer-c", "#63c98a"),
    ("⬢", "hexagon", "dashed", "peer-d", "#e87f9a"),
)
_PEER_STYLE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PEER_STYLE_MAX_EMOJI_LEN = 16


def _default_machine_style_for_index(idx: int) -> dict:
    slot = int(idx) % len(_PEER_STYLE_PALETTE)
    glyph, glyph_id, pattern_id, tone_token, color = _PEER_STYLE_PALETTE[slot]
    return {
        "glyph": glyph,
        "glyph_id": glyph_id,
        "emoji": None,
        "color": color,
        "tone_token": tone_token,
        "pattern_id": pattern_id,
        "custom": False,
    }


def _default_machine_style(label: str, *, order_index: int | None = None) -> dict:
    if order_index is not None:
        return _default_machine_style_for_index(order_index)
    canonical = str(label or "").strip().lower()
    idx = hashlib.sha256(canonical.encode("utf-8")).digest()[0] % len(_PEER_STYLE_PALETTE)
    return _default_machine_style_for_index(idx)


def _compute_machine_order_indices(created_at_by_label: dict) -> dict[str, int]:
    if not created_at_by_label:
        return {}
    entries: list[tuple[int, str, str]] = []
    for raw_label, raw_ts in created_at_by_label.items():
        label = str(raw_label or "").strip()
        if not label or type(raw_ts) is not int or raw_ts < 0:
            return {}
        entries.append((raw_ts, label.lower(), raw_label))
    entries.sort(key=lambda item: (item[0], item[1]))
    return {orig_label: idx for idx, (_, _, orig_label) in enumerate(entries)}


def _parse_peer_created_at(raw) -> int | None:
    if type(raw) is int and raw >= 0:
        return raw
    return None


def _validate_machine_style_emoji(raw) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "emoji must be a string or null"
    if raw == "":
        return None, None
    if any(
        ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or 0xD800 <= ord(c) <= 0xDFFF or c in "\u2028\u2029"
        for c in raw
    ):
        return None, "emoji must not contain control characters or newlines"
    val = raw.strip(" ")
    if not val:
        return None, None
    if any(c.isspace() for c in val):
        return None, "emoji must not contain whitespace"
    if "<" in val or ">" in val:
        return None, "emoji must not contain HTML angle brackets"
    if len(val) > _PEER_STYLE_MAX_EMOJI_LEN:
        return None, f"emoji must be at most {_PEER_STYLE_MAX_EMOJI_LEN} characters"
    return val, None


def _validate_machine_style_color(raw) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "color must be a string or null"
    if raw == "":
        return None, None
    if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in raw):
        return None, "color must not contain control characters"
    val = raw.strip(" ")
    if not val:
        return None, None
    if not _PEER_STYLE_HEX_RE.fullmatch(val):
        return None, "color must be a 6-digit hex color (#rrggbb)"
    return val.lower(), None


def _parse_peer_colors(raw, peer_labels: set[str]) -> dict[str, str]:
    """Keep only valid local color overrides for configured peers."""
    if not isinstance(raw, dict):
        return {}
    colors: dict[str, str] = {}
    for raw_label, raw_color in raw.items():
        label = str(raw_label or "").strip()
        if label not in peer_labels:
            continue
        color, color_err = _validate_machine_style_color(raw_color)
        if color_err is None and color is not None:
            colors[label] = color
    return colors


def _resolve_machine_style(label: str, raw_style=None, *, auto_style=None, order_index: int | None = None) -> dict:
    auto = dict(auto_style) if isinstance(auto_style, dict) else _default_machine_style(label, order_index=order_index)
    emoji = None
    color = None
    raw_custom = None
    if isinstance(raw_style, dict):
        parsed_emoji, emoji_err = _validate_machine_style_emoji(raw_style.get("emoji"))
        if emoji_err is None:
            emoji = parsed_emoji
        parsed_color, color_err = _validate_machine_style_color(raw_style.get("color"))
        if color_err is None:
            color = parsed_color
        raw_custom = raw_style.get("custom")
    if raw_custom is False and emoji is None:
        color = None
    custom = bool(
        emoji is not None
        or (color is not None and (color != auto["color"] or raw_custom is not False))
    )
    return {
        "glyph": emoji if emoji is not None else auto["glyph"],
        "glyph_id": "emoji" if emoji is not None else auto["glyph_id"],
        "emoji": emoji,
        "color": color if color is not None else auto["color"],
        "tone_token": auto["tone_token"],
        "pattern_id": auto["pattern_id"],
        "custom": custom,
    }
