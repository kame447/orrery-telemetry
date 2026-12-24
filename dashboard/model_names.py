"""One display name for the many spellings of a model string."""

from __future__ import annotations

import re

# --- Model-string normalization (read-time, non-destructive) ---------------
# Each session registers a free-form `model` string, so the same model shows
# up under many spellings (claude-opus-4-7 / opus-4.7 / claude-opus-4-7[1m]).
# Fold them to one display label. Structural parser (<family>-<version>) so
# future versions (opus-4.8 ...) work with no code change. Source of truth:
# ORRERY Mail and the dashboard share these accepted provider spellings.
_MN_FAMILIES = ("fable", "mythos", "opus", "sonnet", "haiku", "gpt", "gemini", "grok",
                "llama", "qwen", "mistral", "deepseek", "glm")
_MN_FAMILY_RE = re.compile(
    r"(?P<family>" + "|".join(
        r"(?<![a-z0-9])glm" if family == "glm" else family
        for family in _MN_FAMILIES
    ) + r")[-_. ]*"
    r"v?(?P<version>\d+(?:[.\-]\d+)?)"
    r"(?P<variant>[-_]?(?:codex|thinking|mini|nano|turbo|flash|pro|preview|exp))?"
)
# GPT suffixes are identifiers, including future names and compound variants.
_GPT_MODEL_RE = re.compile(
    r"\bgpt[-_. ]*v?(?P<version>\d+(?:[.\-]\d+)?)"
    r"(?P<variant>(?:-[a-z0-9_]+)*)\b", re.IGNORECASE,
)


def _display_gpt_model(raw: str | None) -> str:
    family = _MN_FAMILY_RE.search((raw or "").lower())
    if not family or family.group("family") != "gpt":
        return ""
    match = _GPT_MODEL_RE.search(raw or "")
    if not match:
        return ""
    version = match.group("version").replace("-", ".")
    variant = "-".join(word[:1].upper() + word[1:] for word in match.group("variant").split("-")[1:])
    return f"GPT-{version}" + (f"-{variant}" if variant else "")


_MN_VENDOR_RE = re.compile(r"^(?:claude|anthropic|openai|google)[-_. ]*")
_MN_CTX_RE = re.compile(r"[\[\(\-_ ]*\d+\s*m(?:[-_ ]?context)?[\]\)]*\s*$")
_MN_DISPLAY = {"fable": "Fable", "mythos": "Mythos", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku",
               "gpt": "GPT", "gemini": "Gemini", "grok": "Grok",
               "llama": "Llama", "qwen": "Qwen", "mistral": "Mistral",
               "deepseek": "DeepSeek", "glm": "GLM"}
_MN_ALIASES: dict[str, str] = {}  # add codename->canonical when one appears


def _normalize_model(raw: str | None) -> str:
    if not raw or not raw.strip():
        return ""
    original = raw.strip()
    s = _MN_ALIASES.get(original.lower(), original.lower())
    s = _MN_VENDOR_RE.sub("", s)
    s = _MN_CTX_RE.sub("", s).strip()
    m = _MN_FAMILY_RE.search(s)
    if not m:
        return original
    if m.group("family") == "gpt":
        gpt = _GPT_MODEL_RE.match(s, m.start())
        if gpt:
            return "gpt-" + gpt.group("version").replace("-", ".") + gpt.group("variant")
    variant = (m.group("variant") or "").lstrip("-_")
    canon = f"{m.group('family')}-{m.group('version').replace('-', '.')}"
    return f"{canon}-{variant}" if variant else canon


def _display_model(raw: str | None) -> str:
    gpt = _display_gpt_model(raw)
    if gpt:
        return gpt
    canon = _normalize_model(raw)
    if not canon:
        return ""
    m = _MN_FAMILY_RE.search(canon)
    if not m:
        return canon
    fam = _MN_DISPLAY.get(m.group("family"), m.group("family").title())
    variant = (m.group("variant") or "").lstrip("-_")
    label = f"{fam} {m.group('version')}"
    return f"{label} {variant}" if variant else label
