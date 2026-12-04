"""Colours and line style of DFD symbols (PowerDesigner COM, live-verified on 16.7).

Node symbols (process, external entity, data store) expose ``FillColor``,
``LineColor``, ``GradientEndColor``, ``GradientFillMode``, ``LineWidth`` and
``DashStyle``; link symbols (flows) only ``LineColor``, ``LineWidth`` and
``DashStyle``.  Colours are integers in BGR order (``R + G*256 + B*65536``).
``GradientFillMode`` 0 means a solid fill; the template's symbols use 65.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from ..errors import InvalidParamsError
from .com_adapter import _iter_coll, _safe

STYLE_KINDS = ("process", "external_entity", "data_store", "flow")
SOLID_FILL = 0
_HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
_NAMED = {"red": "#FF0000", "green": "#00A000", "blue": "#0000FF", "yellow": "#FFFF00",
          "orange": "#FFA500", "purple": "#800080", "gray": "#808080", "grey": "#808080",
          "black": "#000000", "white": "#FFFFFF", "pink": "#FFC0CB", "cyan": "#00FFFF"}
_FIELDS = ("fill", "line", "gradient_end", "line_width", "dash")


def parse_color(value: Any) -> int:
    """'#RRGGBB' (or 'RRGGBB', or a basic English name) -> PowerDesigner BGR int."""
    text = _NAMED.get(str(value).strip().lower(), str(value).strip())
    match = _HEX.match(text)
    if not match:
        raise InvalidParamsError(f"colour '{value}' must be #RRGGBB or a basic colour name")
    rgb = int(match.group(1), 16)
    return ((rgb & 0xFF) << 16) | (rgb & 0xFF00) | (rgb >> 16)


def color_hex(bgr: int) -> str:
    return "#{:02X}{:02X}{:02X}".format(bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF)


def validate_style(style: Dict[str, Any]) -> Dict[str, Any]:
    """Normalise one style request; raise InvalidParamsError when it is unusable."""
    unknown = set(style) - set(_FIELDS) - {"targets", "kind"}
    if unknown:
        raise InvalidParamsError(f"unknown style field(s): {sorted(unknown)}")
    kind = style.get("kind") or ""
    if kind and kind not in STYLE_KINDS:
        raise InvalidParamsError(f"kind must be one of {list(STYLE_KINDS)}")
    targets = list(style.get("targets") or [])
    if not targets and not kind:
        raise InvalidParamsError("give targets (codes/names) or a kind to style")
    if not any(style.get(f) not in (None, "") for f in _FIELDS):
        raise InvalidParamsError(f"give at least one of {list(_FIELDS)}")
    out: Dict[str, Any] = {"targets": targets, "kind": kind}
    for field in ("fill", "line", "gradient_end"):
        if style.get(field) not in (None, ""):
            out[field] = parse_color(style[field])
    if style.get("line_width") not in (None, ""):
        width = int(style["line_width"])
        if not 0 <= width <= 20:
            raise InvalidParamsError("line_width must be between 0 and 20")
        out["line_width"] = width
    if style.get("dash") not in (None, ""):
        out["dash"] = int(style["dash"])
    return out


def _is_shortcut(obj: Any) -> bool:
    try:
        return bool(obj.IsShortcut())
    except Exception:
        return False


def _symbol_target(sym: Any) -> Optional[Any]:
    obj = _safe(sym, "Object", None)
    if obj is not None and _is_shortcut(obj):
        obj = _safe(obj, "TargetObject", None) or obj
    return obj


def _kind_of(obj: Any) -> str:
    stereotype = _safe(obj, "Stereotype", "")
    if stereotype == "External Entity":
        return "external_entity"
    if stereotype == "Data Store":
        return "data_store"
    cls = str(_safe(obj, "ClassName", "")).lower()
    if "flow" in cls:
        return "flow"
    return "process" if "process" in cls else ""


def _wanted(obj: Any, style: Dict[str, Any]) -> bool:
    kind = _kind_of(obj)
    if style["kind"] and kind != style["kind"]:
        return False
    if not style["targets"]:
        return bool(kind)
    code, name = _safe(obj, "Code", ""), _safe(obj, "Name", "")
    wanted = {str(t).strip() for t in style["targets"]}
    return bool(wanted & {code, name, code.replace("_", ".")})


def style_symbol(sym: Any, style: Dict[str, Any], is_link: bool) -> List[str]:
    """Write the requested properties; return the names that were applied."""
    applied: List[str] = []

    def put(prop: str, value: Any) -> None:
        setattr(sym, prop, value)
        applied.append(prop)

    if not is_link:
        if "fill" in style:
            put("FillColor", style["fill"])
            if "gradient_end" not in style:
                put("GradientFillMode", SOLID_FILL)      # else the gradient hides the fill
        if "gradient_end" in style:
            put("GradientEndColor", style["gradient_end"])
    if "line" in style:
        put("LineColor", style["line"])
    if "line_width" in style:
        put("LineWidth", style["line_width"])
    if "dash" in style:
        put("DashStyle", style["dash"])
    return applied


def apply_styles(diagrams: Iterable[Any], styles: List[Dict[str, Any]]) -> Dict[str, int]:
    """Apply already-validated styles to every matching symbol of ``diagrams``."""
    counts = {kind: 0 for kind in STYLE_KINDS}
    for diagram in diagrams:
        for sym in _iter_coll(_safe(diagram, "Symbols", None)):
            obj = _symbol_target(sym)
            if obj is None:
                continue
            for style in styles:
                if _wanted(obj, style):
                    is_link = _kind_of(obj) == "flow"
                    if style_symbol(sym, style, is_link):
                        counts[_kind_of(obj)] += 1
    return counts
