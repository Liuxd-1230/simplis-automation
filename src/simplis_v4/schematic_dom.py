"""Span-preserving native SIMetrix/SIMPLIS 8.40 `.sxsch`/`.sxcmp` DOM, NetGraph & Patch Engine (pure stdlib)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence

from .device_lookup import load_symbol_definition
from .errors import SchematicError, ValidationError


GRID_UNIT = 120
_STRUCTURAL_SYMBOLS = frozenset({"gnd", "term", "modport", "free_text"})

_ATTR_RE = re.compile(r'(\w+)=(?:"((?:\\.|[^"\\])*)"|([^\s]+))')
_VALUE_ATTR_RE = re.compile(r'(\bvalue=)(?:"((?:\\.|[^"\\])*)"|([^\s]+))')
_PATH_ATTR_RE = re.compile(r'(\bpath=)(?:"((?:\\.|[^"\\])*)"|([^\s]+))')


def snap_grid(value: float | int, grid: int = GRID_UNIT) -> int:
    """Snap a coordinate to the SIMetrix 120-unit schematic grid."""
    return int(round(value / grid)) * grid


def parse_attributes(line: str) -> dict[str, str]:
    """Parse SIMetrix `key=value` / `key="quoted"` attributes on a single line."""
    return {
        m.group(1): m.group(2) if m.group(2) is not None else m.group(3)
        for m in _ATTR_RE.finditer(line)
    }


def escape_attr_value(value: str) -> str:
    """Escape a string value for a SIMetrix double-quoted attribute."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r\n", "\\n").replace("\n", "\\n")


def unescape_attr_value(value: str) -> str:
    """Unescape common escapes in a SIMetrix quoted attribute value."""
    out: list[str] = []
    idx = 0
    n = len(value)
    while idx < n:
        ch = value[idx]
        if ch == "\\" and idx + 1 < n:
            nxt = value[idx + 1]
            if nxt == "n":
                out.append("\n")
                idx += 2
                continue
            if nxt in ('"', "\\"):
                out.append(nxt)
                idx += 2
                continue
        out.append(ch)
        idx += 1
    return "".join(out)


def transform_pin(x: int, y: int, orient: str = "N0") -> tuple[int, int]:
    """Transform a symbol-local coordinate `(x, y)` under SIMetrix orientation `N0..N270`, `M0..M270`.

    Empirically verified against SIMetrix/SIMPLIS 8.40 schematics (+x right, +y down):
    mirrored orientations (`M*`) mirror across the Y axis (`x -> -x`) BEFORE clockwise rotation.
    """
    code = orient.upper()
    if code == "N0":
        return (x, y)
    if code == "N90":
        return (-y, x)
    if code == "N180":
        return (-x, -y)
    if code == "N270":
        return (y, -x)
    if code == "M0":
        return (-x, y)
    if code == "M90":
        return (-y, -x)
    if code == "M180":
        return (x, -y)
    if code == "M270":
        return (y, x)
    raise ValidationError("Unsupported SIMetrix orientation", orient=orient)


def choose_two_pin_orient(p1: tuple[int, int], p2: tuple[int, int], target_dx: int, target_dy: int) -> tuple[str, tuple[int, int], tuple[int, int]]:
    """Choose an orientation so local vector `(p2 - p1)` aligns with `(target_dx, target_dy)`.

    Returns `(orient, t_p1, t_p2)` where `t_p1 = transform_pin(*p1, orient)`.
    """
    want_x = 0 if target_dx == 0 else (1 if target_dx > 0 else -1)
    want_y = 0 if target_dy == 0 else (1 if target_dy > 0 else -1)
    for orient in ("N0", "N90", "N180", "N270", "M0", "M90", "M180", "M270"):
        tp1 = transform_pin(p1[0], p1[1], orient)
        tp2 = transform_pin(p2[0], p2[1], orient)
        dx = tp2[0] - tp1[0]
        dy = tp2[1] - tp1[1]
        sx = 0 if dx == 0 else (1 if dx > 0 else -1)
        sy = 0 if dy == 0 else (1 if dy > 0 else -1)
        if sx == want_x and sy == want_y:
            return orient, tp1, tp2
    raise SchematicError("Cannot orient 2-pin symbol along requested direction", p1=p1, p2=p2, target=(target_dx, target_dy))


@dataclass
class PinDef:
    name: str
    order: int
    x: int
    y: int
    visible: str = "0"


@dataclass
class PropertyLine:
    raw: str
    name: str
    value: str
    attrs: dict[str, str]
    dirty: bool = False

    def set_value(self, new_value: str) -> None:
        self.value = new_value
        self.attrs["value"] = new_value
        escaped = escape_attr_value(new_value)
        if _VALUE_ATTR_RE.search(self.raw):
            self.raw = _VALUE_ATTR_RE.sub(lambda m: f'{m.group(1)}"{escaped}"', self.raw, count=1)
        else:
            nl = "\r\n" if self.raw.endswith("\r\n") else ("\n" if self.raw.endswith("\n") else "")
            body = self.raw[: len(self.raw) - len(nl)]
            self.raw = f'{body} value="{escaped}"{nl}'
        self.dirty = True

    def serialize(self) -> str:
        return self.raw


@dataclass
class SymbolBlock:
    raw: str
    name: str
    description: str = ""
    catalog: str = ""
    pins: list[PinDef] = field(default_factory=list)
    segments: list[tuple[int, int, int, int]] = field(default_factory=list)
    arcs: list[tuple[int, int, int, int]] = field(default_factory=list)
    filled_polys: list[list[tuple[int, int]]] = field(default_factory=list)
    properties: list[PropertyLine] = field(default_factory=list)

    def serialize(self) -> str:
        return self.raw

    def local_bounds(self) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for x1, y1, x2, y2 in self.segments:
            xs.extend((x1, x2))
            ys.extend((y1, y2))
        for l, t, r, b in self.arcs:
            xs.extend((l, r))
            ys.extend((t, b))
        for poly in self.filled_polys:
            for px, py in poly:
                xs.append(px)
                ys.append(py)
        for p in self.pins:
            xs.append(p.x)
            ys.append(p.y)
        if not xs:
            return (0, 0, 0, 0)
        return (min(xs), min(ys), max(xs), max(ys))

    def local_body_bounds(self) -> tuple[int, int, int, int]:
        """Inner graphical body bounds excluding pure lead-stub segments touching pins."""
        pin_pts = {(p.x, p.y) for p in self.pins}
        xs: list[int] = []
        ys: list[int] = []
        for l, t, r, b in self.arcs:
            xs.extend((l, r))
            ys.extend((t, b))
        for poly in self.filled_polys:
            for px, py in poly:
                xs.append(px)
                ys.append(py)
        for x1, y1, x2, y2 in self.segments:
            if (x1, y1) in pin_pts or (x2, y2) in pin_pts:
                # If a rectangle edge touches a pin (like a component box), keep it when non-lead
                if len(self.segments) <= 6 and not self.arcs and not self.filled_polys and self.name == "component":
                    xs.extend((x1, x2))
                    ys.extend((y1, y2))
                continue
            xs.extend((x1, x2))
            ys.extend((y1, y2))
        if not xs:
            return self.local_bounds()
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class SymbolLibraryBlock:
    header_line: str
    symbols: list[SymbolBlock]
    footer_line: str
    trailing_lines: list[str] = field(default_factory=list)

    def get(self, name: str) -> SymbolBlock | None:
        for sym in self.symbols:
            if sym.name == name:
                return sym
        low = name.casefold()
        for sym in self.symbols:
            if sym.name.casefold() == low:
                return sym
        return None

    def has(self, name: str) -> bool:
        return self.get(name) is not None

    def add_symbol_text(self, definition_text: str, newline: str = "\n") -> SymbolBlock:
        normalized = definition_text.replace("\r\n", "\n").strip("\n") + "\n"
        if newline != "\n":
            normalized = normalized.replace("\n", newline)
        block = _parse_symbol_block(normalized.splitlines(keepends=True))
        if not self.has(block.name):
            self.symbols.append(block)
        return self.get(block.name) or block

    def serialize(self) -> str:
        return self.header_line + "".join(s.serialize() for s in self.symbols) + self.footer_line + "".join(self.trailing_lines)


@dataclass
class InstanceBlock:
    raw: str
    header_line: str
    attr_line: str
    attr_type: str  # "symbol" or "component"
    name: str  # symbol name (empty if component)
    path: str  # component path (empty if symbol)
    x: int
    y: int
    orient: str
    properties: list[PropertyLine]
    footer_lines: list[str]  # Netnames ... .EndInstance
    dirty: bool = False

    @property
    def ref(self) -> str:
        prop = self.get_property("REF")
        return prop.value if prop else ""

    @property
    def value(self) -> str:
        prop = self.get_property("VALUE")
        return prop.value if prop else ""

    def get_property(self, prop_name: str) -> PropertyLine | None:
        for p in self.properties:
            if p.name == prop_name:
                return p
        low = prop_name.casefold()
        for p in self.properties:
            if p.name.casefold() == low:
                return p
        return None

    def properties_dict(self) -> dict[str, str]:
        return {p.name: p.value for p in self.properties}

    def set_property(self, prop_name: str, new_value: str, *, newline: str = "\n", visible: str | None = None) -> str | None:
        existing = self.get_property(prop_name)
        if existing is not None:
            old = existing.value
            existing.set_value(new_value)
            self.dirty = True
            return old
        vis = visible if visible is not None else ("1" if prop_name.upper() in {"REF", "VALUE"} else "0")
        escaped = escape_attr_value(new_value)
        line = f'Property name="{prop_name}" value="{escaped}" autopos=1 normal=Top rotated=Top visible={vis} font=Default order=-1{newline}'
        self.properties.append(
            PropertyLine(
                raw=line,
                name=prop_name,
                value=new_value,
                attrs={"name": prop_name, "value": new_value, "autopos": "1", "normal": "Top", "rotated": "Top", "visible": vis},
                dirty=True,
            )
        )
        self.dirty = True
        return None

    def set_component_path(self, new_path: str) -> None:
        self.path = new_path
        escaped = escape_attr_value(new_path)
        if _PATH_ATTR_RE.search(self.attr_line):
            self.attr_line = _PATH_ATTR_RE.sub(lambda m: f'{m.group(1)}"{escaped}"', self.attr_line, count=1)
        self.dirty = True

    def serialize(self) -> str:
        if not self.dirty:
            return self.raw
        return self.header_line + self.attr_line + "".join(p.serialize() for p in self.properties) + "".join(self.footer_lines)


@dataclass
class WirePair:
    raw: str
    x1: int
    y1: int
    x2: int
    y2: int
    dirty: bool = False
    newline: str = "\n"

    def serialize(self) -> str:
        if not self.dirty:
            return self.raw
        nl = self.newline
        return (
            f"Wire x1={self.x1} y1={self.y1} x2={self.x2} y2={self.y2}{nl}"
            f".Wire{nl}"
            f"Attributes x1={self.x1} y1={self.y1} x2={self.x2} y2={self.y2}{nl}"
            f".EndWire{nl}"
        )


@dataclass
class TextLine:
    raw: str
    value: str
    dirty: bool = False

    def set_value(self, new_value: str) -> None:
        self.value = new_value
        escaped = escape_attr_value(new_value)
        nl = "\r\n" if self.raw.endswith("\r\n") else ("\n" if self.raw.endswith("\n") else "\n")
        self.raw = f'Text value="{escaped}"{nl}'
        self.dirty = True

    def serialize(self) -> str:
        return self.raw


@dataclass
class SimulatorModeLine:
    raw: str
    value: str
    dirty: bool = False

    def set_value(self, new_value: str) -> None:
        self.value = new_value
        nl = "\r\n" if self.raw.endswith("\r\n") else ("\n" if self.raw.endswith("\n") else "\n")
        self.raw = f'SimulatorMode value="{escape_attr_value(new_value)}"{nl}'
        self.dirty = True

    def serialize(self) -> str:
        return self.raw


@dataclass
class RawBlock:
    raw: str

    def serialize(self) -> str:
        return self.raw


@dataclass
class SchematicDocument:
    path: Path | None
    encoding: str
    newline: str
    prefix_blocks: list[RawBlock]  # header + .Component + anything before external .Symbol or .Schematic
    external_symbol: SymbolBlock | None  # preserved byte-for-byte in .sxcmp
    between_ext_and_schem: list[RawBlock]
    schematic_header: str  # ".Schematic\n"
    symbol_library: SymbolLibraryBlock | None
    body_items: list[InstanceBlock | WirePair | TextLine | SimulatorModeLine | RawBlock]
    suffix_blocks: list[RawBlock]  # .EndSchematic + .EndComponent + trailing lines
    _child_cache: dict[str, "SchematicDocument | None"] = field(default_factory=dict, repr=False)

    @property
    def file_type(self) -> str:
        if self.path is not None and self.path.suffix.lower() == ".sxcmp":
            return "sxcmp"
        if self.external_symbol is not None:
            return "sxcmp"
        return "sxsch"

    @property
    def instances(self) -> list[InstanceBlock]:
        return [item for item in self.body_items if isinstance(item, InstanceBlock)]

    @property
    def wires(self) -> list[WirePair]:
        return [item for item in self.body_items if isinstance(item, WirePair)]

    @property
    def text_line(self) -> TextLine | None:
        for item in self.body_items:
            if isinstance(item, TextLine):
                return item
        return None

    @property
    def simulator_mode_line(self) -> SimulatorModeLine | None:
        for item in self.body_items:
            if isinstance(item, SimulatorModeLine):
                return item
        return None

    def serialize(self) -> str:
        parts: list[str] = [b.serialize() for b in self.prefix_blocks]
        if self.external_symbol is not None:
            parts.append(self.external_symbol.serialize())
        parts.extend(b.serialize() for b in self.between_ext_and_schem)
        parts.append(self.schematic_header)
        if self.symbol_library is not None:
            parts.append(self.symbol_library.serialize())
        parts.extend(item.serialize() for item in self.body_items)
        parts.extend(b.serialize() for b in self.suffix_blocks)
        return "".join(parts)

    def save(self, target: str | Path | None = None) -> Path:
        out = Path(target) if target is not None else self.path
        if out is None:
            raise ValidationError("No target path specified for saving schematic")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(self.serialize().encode(self.encoding))
        return out

    def insert_body_item(self, item: InstanceBlock | WirePair | RawBlock) -> None:
        """Insert an instance or wire right before trailing `Text` / `SimulatorMode` lines."""
        insert_at = len(self.body_items)
        for idx, existing in enumerate(self.body_items):
            if isinstance(existing, (TextLine, SimulatorModeLine)):
                insert_at = idx
                break
        self.body_items.insert(insert_at, item)

    def ensure_symbol(
        self,
        symbol_name: str,
        *,
        symbol_sources: Sequence[str | Path] | None = None,
        install: str | Path | None = None,
    ) -> SymbolBlock:
        """Ensure `symbol_name` exists in `.SymbolLibrary`; load from reference/8.40 if absent."""
        if self.symbol_library is None:
            self.symbol_library = SymbolLibraryBlock(
                header_line=f".SymbolLibrary{self.newline}",
                symbols=[],
                footer_line=f".EndSymbolLibrary{self.newline}",
            )
        existing = self.symbol_library.get(symbol_name)
        if existing is not None:
            return existing
        loaded = load_symbol_definition(symbol_name, symbol_sources=symbol_sources, install=install)
        if loaded is None or not loaded.get("definition"):
            raise SchematicError("Symbol definition not found in schematic, device-reference, or 8.40 libraries", symbol=symbol_name)
        return self.symbol_library.add_symbol_text(loaded["definition"], newline=self.newline)

    def resolve_child_component(self, inst: InstanceBlock) -> "SchematicDocument | None":
        if inst.attr_type != "component" or not inst.path or self.path is None:
            return None
        key = inst.path
        if key not in self._child_cache:
            child_path = (self.path.parent / inst.path).resolve()
            if child_path.is_file():
                try:
                    self._child_cache[key] = parse_schematic(child_path)
                except Exception:
                    self._child_cache[key] = None
            else:
                self._child_cache[key] = None
        return self._child_cache[key]

    def resolve_instance_symbol(self, inst: InstanceBlock) -> SymbolBlock | None:
        if inst.attr_type == "component":
            child = self.resolve_child_component(inst)
            if child is not None and child.external_symbol is not None:
                return child.external_symbol
            return None
        if self.symbol_library is not None:
            sym = self.symbol_library.get(inst.name)
            if sym is not None:
                return sym
        return None


def _parse_symbol_block(lines: list[str]) -> SymbolBlock:
    raw = "".join(lines)
    name = ""
    description = ""
    catalog = ""
    pins: list[PinDef] = []
    segments: list[tuple[int, int, int, int]] = []
    arcs: list[tuple[int, int, int, int]] = []
    filled_polys: list[list[tuple[int, int]]] = []
    properties: list[PropertyLine] = []

    for line in lines:
        s = line.strip()
        if s.startswith("Attributes "):
            attrs = parse_attributes(s)
            name = attrs.get("name", name)
            description = attrs.get("description", description)
            catalog = attrs.get("catalog", catalog)
        elif s.startswith("Pin "):
            a = parse_attributes(s)
            pins.append(
                PinDef(
                    name=a.get("name", ""),
                    order=int(a.get("order", len(pins) + 1)),
                    x=int(a.get("x", 0)),
                    y=int(a.get("y", 0)),
                    visible=a.get("visible", "0"),
                )
            )
        elif s.startswith("Segment "):
            a = parse_attributes(s)
            if all(k in a for k in ("x1", "y1", "x2", "y2")):
                segments.append((int(a["x1"]), int(a["y1"]), int(a["x2"]), int(a["y2"])))
        elif s.startswith("Arc "):
            a = parse_attributes(s)
            if all(k in a for k in ("l", "t", "r", "b")):
                arcs.append((int(a["l"]), int(a["t"]), int(a["r"]), int(a["b"])))
        elif s.startswith("FilledPoly "):
            a = parse_attributes(s)
            if "x" in a and "y" in a:
                xs = [int(v) for v in a["x"].split(",") if v.strip()]
                ys = [int(v) for v in a["y"].split(",") if v.strip()]
                if len(xs) == len(ys) and xs:
                    filled_polys.append(list(zip(xs, ys)))
        elif s.startswith("Property "):
            a = parse_attributes(s)
            properties.append(PropertyLine(raw=line, name=a.get("name", ""), value=a.get("value", ""), attrs=a))

    pins.sort(key=lambda p: p.order)
    return SymbolBlock(
        raw=raw,
        name=name,
        description=description,
        catalog=catalog,
        pins=pins,
        segments=segments,
        arcs=arcs,
        filled_polys=filled_polys,
        properties=properties,
    )


def _parse_instance_block(lines: list[str]) -> InstanceBlock:
    raw = "".join(lines)
    header_line = lines[0]
    attr_line = ""
    attr_type = "symbol"
    name = ""
    path = ""
    x = 0
    y = 0
    orient = "N0"
    properties: list[PropertyLine] = []
    footer_lines: list[str] = []
    in_footer = False

    for line in lines[1:]:
        s = line.strip()
        if not attr_line and s.startswith("Attributes "):
            attr_line = line
            a = parse_attributes(s)
            attr_type = a.get("type", "symbol")
            name = a.get("name", "")
            path = a.get("path", "")
            x = int(a.get("x", 0))
            y = int(a.get("y", 0))
            orient = a.get("orient", "N0")
        elif not in_footer and s.startswith("Property "):
            a = parse_attributes(s)
            properties.append(PropertyLine(raw=line, name=a.get("name", ""), value=a.get("value", ""), attrs=a))
        else:
            in_footer = True
            footer_lines.append(line)

    return InstanceBlock(
        raw=raw,
        header_line=header_line,
        attr_line=attr_line,
        attr_type=attr_type,
        name=name,
        path=path,
        x=x,
        y=y,
        orient=orient,
        properties=properties,
        footer_lines=footer_lines,
    )


def parse_schematic_text(text: str, *, path: Path | None = None, encoding: str = "utf-8") -> SchematicDocument:
    """Parse SIMetrix/SIMPLIS revision-8 `.sxsch`/`.sxcmp` text into a span-preserving DOM."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    n = len(lines)
    idx = 0

    prefix_blocks: list[RawBlock] = []
    external_symbol: SymbolBlock | None = None
    between_ext_and_schem: list[RawBlock] = []
    schematic_header = ""
    symbol_library: SymbolLibraryBlock | None = None
    body_items: list[InstanceBlock | WirePair | TextLine | SimulatorModeLine | RawBlock] = []
    suffix_blocks: list[RawBlock] = []

    # 1. Pre-schematic section (header, .Component, optional external .Symbol)
    while idx < n:
        s = lines[idx].strip()
        if s == ".Schematic":
            schematic_header = lines[idx]
            idx += 1
            break
        if s == ".Symbol" and external_symbol is None:
            start = idx
            idx += 1
            while idx < n and lines[idx].strip() != ".EndSymbol":
                idx += 1
            if idx < n:
                idx += 1
            external_symbol = _parse_symbol_block(lines[start:idx])
            continue
        target_list = prefix_blocks if external_symbol is None else between_ext_and_schem
        target_list.append(RawBlock(lines[idx]))
        idx += 1

    if not schematic_header:
        raise SchematicError("Missing .Schematic section in SIMetrix schematic file", path=str(path) if path else None)

    # 2. Inside .Schematic until .EndSchematic
    while idx < n:
        line = lines[idx]
        s = line.strip()
        if s == ".EndSchematic":
            break
        if s == ".SymbolLibrary" and symbol_library is None:
            lib_header = line
            idx += 1
            syms: list[SymbolBlock] = []
            lib_footer = ""
            while idx < n:
                ls = lines[idx].strip()
                if ls == ".EndSymbolLibrary":
                    lib_footer = lines[idx]
                    idx += 1
                    break
                if ls == ".Symbol":
                    start = idx
                    idx += 1
                    while idx < n and lines[idx].strip() != ".EndSymbol":
                        idx += 1
                    if idx < n:
                        idx += 1
                    syms.append(_parse_symbol_block(lines[start:idx]))
                else:
                    idx += 1
            symbol_library = SymbolLibraryBlock(header_line=lib_header, symbols=syms, footer_line=lib_footer)
            continue

        if s == ".Instance":
            start = idx
            idx += 1
            while idx < n and lines[idx].strip() != ".EndInstance":
                idx += 1
            if idx < n:
                idx += 1
            body_items.append(_parse_instance_block(lines[start:idx]))
            continue

        if s.startswith("Wire "):
            start = idx
            a = parse_attributes(s)
            idx += 1
            if idx < n and lines[idx].strip() == ".Wire":
                idx += 1
                while idx < n and lines[idx].strip() != ".EndWire":
                    idx += 1
                if idx < n:
                    idx += 1
            body_items.append(
                WirePair(
                    raw="".join(lines[start:idx]),
                    x1=int(a.get("x1", 0)),
                    y1=int(a.get("y1", 0)),
                    x2=int(a.get("x2", 0)),
                    y2=int(a.get("y2", 0)),
                    newline=newline,
                )
            )
            continue

        if s == ".Wire":
            start = idx
            idx += 1
            x1 = y1 = x2 = y2 = 0
            while idx < n and lines[idx].strip() != ".EndWire":
                ws = lines[idx].strip()
                if ws.startswith("Attributes "):
                    wa = parse_attributes(ws)
                    x1, y1 = int(wa.get("x1", 0)), int(wa.get("y1", 0))
                    x2, y2 = int(wa.get("x2", 0)), int(wa.get("y2", 0))
                idx += 1
            if idx < n:
                idx += 1
            body_items.append(WirePair(raw="".join(lines[start:idx]), x1=x1, y1=y1, x2=x2, y2=y2, newline=newline))
            continue

        if s.startswith("Text "):
            a = parse_attributes(s)
            body_items.append(TextLine(raw=line, value=unescape_attr_value(a.get("value", ""))))
            idx += 1
            continue

        if s.startswith("SimulatorMode "):
            a = parse_attributes(s)
            body_items.append(SimulatorModeLine(raw=line, value=a.get("value", "")))
            idx += 1
            continue

        body_items.append(RawBlock(line))
        idx += 1

    # 3. Suffix (.EndSchematic .. EOF)
    while idx < n:
        suffix_blocks.append(RawBlock(lines[idx]))
        idx += 1

    return SchematicDocument(
        path=path,
        encoding=encoding,
        newline=newline,
        prefix_blocks=prefix_blocks,
        external_symbol=external_symbol,
        between_ext_and_schem=between_ext_and_schem,
        schematic_header=schematic_header,
        symbol_library=symbol_library,
        body_items=body_items,
        suffix_blocks=suffix_blocks,
    )


def parse_schematic(path: str | Path) -> SchematicDocument:
    """Load a `.sxsch` or `.sxcmp` file losslessly into a `SchematicDocument`."""
    source = Path(path)
    if not source.is_file():
        raise SchematicError("Schematic file does not exist", path=str(source))
    raw_bytes = source.read_bytes()
    try:
        text = raw_bytes.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1")
        encoding = "latin-1"
    return parse_schematic_text(text, path=source, encoding=encoding)


# ---------------------------------------------------------------------------
# Geometry: pins, body bboxes, text bboxes, and free regions
# ---------------------------------------------------------------------------


def instance_pins_world(doc: SchematicDocument, inst: InstanceBlock) -> dict[str, tuple[int, int]]:
    """Compute `{pin_name: (world_x, world_y)}` for an instance."""
    sym = doc.resolve_instance_symbol(inst)
    if sym is None:
        return {}
    result: dict[str, tuple[int, int]] = {}
    for p in sym.pins:
        dx, dy = transform_pin(p.x, p.y, inst.orient)
        result[p.name] = (inst.x + dx, inst.y + dy)
    return result


def instance_bbox(doc: SchematicDocument, inst: InstanceBlock, *, body_only: bool = False) -> tuple[int, int, int, int]:
    """Compute world bounding box `(xmin, ymin, xmax, ymax)` for an instance."""
    sym = doc.resolve_instance_symbol(inst)
    if sym is None:
        return (inst.x, inst.y, inst.x, inst.y)
    lx1, ly1, lx2, ly2 = sym.local_body_bounds() if body_only else sym.local_bounds()
    corners = [
        transform_pin(lx1, ly1, inst.orient),
        transform_pin(lx1, ly2, inst.orient),
        transform_pin(lx2, ly1, inst.orient),
        transform_pin(lx2, ly2, inst.orient),
    ]
    xs = [inst.x + c[0] for c in corners]
    ys = [inst.y + c[1] for c in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def instance_text_bboxes(doc: SchematicDocument, inst: InstanceBlock) -> list[dict[str, Any]]:
    """Estimate world bounding boxes for all visible text properties on an instance."""
    bbox = instance_bbox(doc, inst)
    is_rotated = inst.orient.upper() in {"N90", "N270", "M90", "M270"}
    results: list[dict[str, Any]] = []
    stack_counts: dict[str, int] = {}

    for prop in inst.properties:
        if prop.attrs.get("visible", "1") == "0":
            continue
        text = prop.value.strip()
        if not text:
            continue
        # Only track user-visible schematic text properties
        if prop.name.upper() not in {"REF", "VALUE", "MODULENAME", "LABEL", "DESC"}:
            continue
        width = max(100, min(960, len(text) * 56))
        height = 90
        if prop.attrs.get("autopos") == "0" and "x" in prop.attrs and "y" in prop.attrs:
            lx = int(prop.attrs["x"])
            ly = int(prop.attrs["y"])
            dx, dy = transform_pin(lx, ly, inst.orient)
            wx, wy = inst.x + dx, inst.y + dy
            align = prop.attrs.get("align", "LeftBase")
            if "Right" in align:
                x1, x2 = wx - width, wx
            elif "Centre" in align or "Center" in align:
                x1, x2 = wx - width // 2, wx + width // 2
            else:
                x1, x2 = wx, wx + width
            y1, y2 = wy - height, wy
        else:
            side = prop.attrs.get("rotated" if is_rotated else "normal", "Top")
            slot = stack_counts.get(side, 0)
            stack_counts[side] = slot + 1
            gap = 40 + slot * 110
            cx = (bbox[0] + bbox[2]) // 2
            cy = (bbox[1] + bbox[3]) // 2
            if side == "Bottom":
                x1, x2 = cx - width // 2, cx + width // 2
                y1, y2 = bbox[3] + gap, bbox[3] + gap + height
            elif side == "Right":
                x1, x2 = bbox[2] + 40, bbox[2] + 40 + width
                y1, y2 = cy - height // 2 + slot * 110, cy + height // 2 + slot * 110
            elif side == "Left":
                x1, x2 = bbox[0] - 40 - width, bbox[0] - 40
                y1, y2 = cy - height // 2 + slot * 110, cy + height // 2 + slot * 110
            else:  # Top
                x1, x2 = cx - width // 2, cx + width // 2
                y2 = bbox[1] - gap
                y1 = y2 - height
        results.append({"prop": prop.name, "text": text, "bbox": (x1, y1, x2, y2)})
    return results


def compute_canvas_bounds(doc: SchematicDocument) -> tuple[int, int, int, int]:
    """Compute overall occupied `(xmin, ymin, xmax, ymax)` across all instances and wires."""
    xs: list[int] = []
    ys: list[int] = []
    for inst in doc.instances:
        x1, y1, x2, y2 = instance_bbox(doc, inst)
        xs.extend((x1, x2))
        ys.extend((y1, y2))
    for w in doc.wires:
        xs.extend((w.x1, w.x2))
        ys.extend((w.y1, w.y2))
    if not xs:
        return (0, 0, 2400, 1200)
    return (min(xs), min(ys), max(xs), max(ys))


def compute_free_regions(doc: SchematicDocument, *, margin: int = 600) -> dict[str, dict[str, int]]:
    """Return grid-snapped unoccupied safe canvas regions outside current schematic bounds."""
    xmin, ymin, xmax, ymax = compute_canvas_bounds(doc)
    m = snap_grid(margin)
    width = max(2400, snap_grid(xmax - xmin))
    height = max(2400, snap_grid(ymax - ymin))
    return {
        "right": {"x": snap_grid(xmax + m), "y": snap_grid(ymin), "width": 3600, "height": height},
        "bottom": {"x": snap_grid(xmin), "y": snap_grid(ymax + m), "width": width, "height": 3000},
        "top_left": {"x": snap_grid(xmin - m - 2400), "y": snap_grid(ymin - m - 2400), "width": 2400, "height": 2400},
        "left": {"x": snap_grid(xmin - m - 3600), "y": snap_grid(ymin), "width": 3600, "height": height},
        "top": {"x": snap_grid(xmin), "y": snap_grid(ymin - m - 2400), "width": width, "height": 2400},
    }


# ---------------------------------------------------------------------------
# NetGraph Connectivity & Diff
# ---------------------------------------------------------------------------


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}

    def find(self, x: Any) -> Any:
        if x not in self.parent:
            self.parent[x] = x
            return x
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            nxt = self.parent[x]
            self.parent[x] = root
            x = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _point_on_orthogonal_interior(pt: tuple[int, int], w: WirePair) -> bool:
    px, py = pt
    if w.y1 == w.y2 == py:
        lo, hi = (w.x1, w.x2) if w.x1 <= w.x2 else (w.x2, w.x1)
        return lo < px < hi
    if w.x1 == w.x2 == px:
        lo, hi = (w.y1, w.y2) if w.y1 <= w.y2 else (w.y2, w.y1)
        return lo < py < hi
    return False


def build_netgraph(doc: SchematicDocument) -> dict[str, set[tuple[str, str]]]:
    """Compute electrical connectivity `net_name -> {(ref, pin), ...}` using Union-Find.

    Unions exact wire endpoints, orthogonal T-junction points (where a wire endpoint or pin
    touches the interior of another orthogonal wire), `term` labels, `modport` ports, and `gnd` (`"0"`).
    """
    uf = _UnionFind()
    all_points: set[tuple[int, int]] = set()

    # 1. Wire endpoints (tracked by wire orientation for true orthogonal T-junctions)
    horiz_wire_pts: set[tuple[int, int]] = set()
    vert_wire_pts: set[tuple[int, int]] = set()
    for w in doc.wires:
        p1 = (w.x1, w.y1)
        p2 = (w.x2, w.y2)
        all_points.add(p1)
        all_points.add(p2)
        uf.union(("PT", p1), ("PT", p2))
        if w.y1 == w.y2 and w.x1 != w.x2:
            horiz_wire_pts.add(p1)
            horiz_wire_pts.add(p2)
        elif w.x1 == w.x2 and w.y1 != w.y2:
            vert_wire_pts.add(p1)
            vert_wire_pts.add(p2)

    # 2. Instance pins & named net symbols
    device_pins: list[tuple[tuple[int, int], str, str]] = []
    tap_label_points: set[tuple[int, int]] = set()  # 1-pin term/modport/probev_new that can tap wire interiors
    modport_names: dict[Any, set[str]] = {}
    term_names: dict[Any, set[str]] = {}
    unnamed_counter = 0

    for idx, inst in enumerate(doc.instances):
        sym_low = inst.name.casefold() if inst.attr_type == "symbol" else ""
        pins = instance_pins_world(doc, inst)
        for pt in pins.values():
            all_points.add(pt)
            uf.find(("PT", pt))

        if sym_low == "free_text":
            continue
        if sym_low == "gnd":
            for pt in pins.values():
                uf.union(("PT", pt), ("NET", "0"))
            continue
        if sym_low == "term":
            label = inst.value.strip()
            for pt in pins.values():
                tap_label_points.add(pt)
                if label:
                    uf.union(("PT", pt), ("NET", label))
                    term_names.setdefault(("NET", label), set()).add(label)
            continue
        if sym_low == "modport":
            label = inst.value.strip()
            for pt in pins.values():
                tap_label_points.add(pt)
                if label:
                    uf.union(("PT", pt), ("NET", label))
                    modport_names.setdefault(("NET", label), set()).add(label)
            continue
        if sym_low == "probev_new":
            for pt in pins.values():
                tap_label_points.add(pt)

        ref = inst.ref.strip()
        if not ref:
            unnamed_counter += 1
            ref = f"__INST_{idx}_{inst.name or inst.path}"
        for pin_name, pt in pins.items():
            device_pins.append((pt, ref, pin_name))

    # 3. True orthogonal T-junctions:
    #    - Perpendicular wire endpoints landing on the interior of an orthogonal wire
    #    - 1-pin tap symbols (term/modport/probev_new) placed directly on an orthogonal wire interior
    #    Collinear wires/pins passing over an unrelated component column are NOT shorted.
    for w in doc.wires:
        if w.y1 == w.y2 and w.x1 != w.x2:
            anchor = ("PT", (w.x1, w.y1))
            for pt in vert_wire_pts | tap_label_points:
                if _point_on_orthogonal_interior(pt, w):
                    uf.union(("PT", pt), anchor)
        elif w.x1 == w.x2 and w.y1 != w.y2:
            anchor = ("PT", (w.x1, w.y1))
            for pt in horiz_wire_pts | tap_label_points:
                if _point_on_orthogonal_interior(pt, w):
                    uf.union(("PT", pt), anchor)

    # 4. Group device pins and labels by DSU root
    root_pins: dict[Any, set[tuple[str, str]]] = {}
    for pt, ref, pin_name in device_pins:
        r = uf.find(("PT", pt))
        root_pins.setdefault(r, set()).add((ref, pin_name))

    root_labels: dict[Any, dict[str, set[str]]] = {}
    for node in list(uf.parent.keys()):
        if isinstance(node, tuple) and node[0] == "NET":
            r = uf.find(node)
            bucket = root_labels.setdefault(r, {"gnd": set(), "modport": set(), "term": set()})
            if node[1] == "0":
                bucket["gnd"].add("0")
            if node in modport_names:
                bucket["modport"].update(modport_names[node])
            if node in term_names:
                bucket["term"].update(term_names[node])

    nets: dict[str, set[tuple[str, str]]] = {}
    all_roots = set(root_pins.keys()) | set(root_labels.keys())
    for r in all_roots:
        pins_set = root_pins.get(r, set())
        labels = root_labels.get(r, {"gnd": set(), "modport": set(), "term": set()})
        if labels["gnd"]:
            net_name = "0"
        elif labels["modport"]:
            net_name = sorted(labels["modport"])[0]
        elif labels["term"]:
            net_name = sorted(labels["term"])[0]
        elif pins_set:
            first_ref, first_pin = sorted(pins_set)[0]
            net_name = f"NET:{first_ref}.{first_pin}"
        else:
            continue
        nets.setdefault(net_name, set()).update(pins_set)

    return nets


def diff_netgraphs(
    before_nets: Mapping[str, Iterable[tuple[str, str]]],
    after_nets: Mapping[str, Iterable[tuple[str, str]]],
    *,
    allowed_modified_nets: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Compare two NetGraphs and verify whether any undeclared original net was broken or shorted."""
    before = {k: {tuple(p) for p in v} for k, v in before_nets.items()}
    after = {k: {tuple(p) for p in v} for k, v in after_nets.items()}
    allowed = set(allowed_modified_nets) if allowed_modified_nets is not None else None

    added_nets = sorted(set(after) - set(before))
    removed_nets = sorted(set(before) - set(after))
    modified_nets: dict[str, dict[str, list[list[str]]]] = {}
    unchanged_nets: list[str] = []

    for net in sorted(set(before) & set(after)):
        b_pins = before[net]
        a_pins = after[net]
        if b_pins == a_pins:
            unchanged_nets.append(net)
        else:
            modified_nets[net] = {
                "added_pins": [list(p) for p in sorted(a_pins - b_pins)],
                "removed_pins": [list(p) for p in sorted(b_pins - a_pins)],
            }

    # Reverse index: pin -> net name in `after`
    pin_to_after: dict[tuple[str, str], str] = {}
    for net, pins in after.items():
        for p in pins:
            pin_to_after[p] = net

    broken_original_nets: list[dict[str, Any]] = []
    after_to_orig_nets: dict[str, set[str]] = {}
    for orig_net, orig_pins in sorted(before.items()):
        if not orig_pins:
            continue
        dest_groups: dict[str, list[list[str]]] = {}
        missing: list[list[str]] = []
        for p in sorted(orig_pins):
            dest = pin_to_after.get(p)
            if dest is None:
                missing.append(list(p))
            else:
                dest_groups.setdefault(dest, []).append(list(p))
                after_to_orig_nets.setdefault(dest, set()).add(orig_net)
        if missing or len(dest_groups) > 1:
            broken_original_nets.append(
                {
                    "net": orig_net,
                    "after_groups": dest_groups,
                    "missing_pins": missing,
                }
            )

    shorted_original_nets: list[dict[str, Any]] = []
    for after_net, orig_set in sorted(after_to_orig_nets.items()):
        if len(orig_set) > 1:
            shorted_original_nets.append(
                {
                    "nets": sorted(orig_set),
                    "merged_into": after_net,
                }
            )

    undeclared_violations: list[dict[str, Any]] = []
    for item in broken_original_nets:
        if allowed is None or item["net"] not in allowed:
            undeclared_violations.append({"kind": "broken_net", **item})
    for item in shorted_original_nets:
        if allowed is None or not all(n in allowed for n in item["nets"]):
            undeclared_violations.append({"kind": "shorted_nets", **item})

    return {
        "added_nets": added_nets,
        "removed_nets": removed_nets,
        "modified_nets": modified_nets,
        "unchanged_nets": unchanged_nets,
        "broken_original_nets": broken_original_nets,
        "shorted_original_nets": shorted_original_nets,
        "undeclared_violations": undeclared_violations,
        "intact": len(undeclared_violations) == 0,
    }


# ---------------------------------------------------------------------------
# Five Atomic Non-Destructive Operations
# ---------------------------------------------------------------------------


def inspect_schematic(path: str | Path) -> dict[str, Any]:
    """Operation 1: Inspect a `.sxsch`/`.sxcmp` file and return structured hierarchy, geometry, nets, and free regions."""
    doc = parse_schematic(path)
    nets = build_netgraph(doc)

    child_components: list[dict[str, Any]] = []
    instances_info: list[dict[str, Any]] = []
    for idx, inst in enumerate(doc.instances):
        pins_w = instance_pins_world(doc, inst)
        bbox = instance_bbox(doc, inst)
        tbboxes = instance_text_bboxes(doc, inst)
        if inst.attr_type == "component":
            resolved = (doc.path.parent / inst.path).resolve() if (doc.path and inst.path) else None
            child_components.append(
                {
                    "ref": inst.ref,
                    "path": inst.path,
                    "module_name": inst.get_property("ModuleName").value if inst.get_property("ModuleName") else "",
                    "resolved_path": str(resolved) if resolved else None,
                    "exists": bool(resolved and resolved.is_file()),
                }
            )
        instances_info.append(
            {
                "index": idx,
                "ref": inst.ref,
                "type": inst.attr_type,
                "symbol": inst.name if inst.attr_type == "symbol" else None,
                "path": inst.path if inst.attr_type == "component" else None,
                "x": inst.x,
                "y": inst.y,
                "orient": inst.orient,
                "properties": inst.properties_dict(),
                "pins_world": {k: list(v) for k, v in pins_w.items()},
                "bbox": list(bbox),
                "text_bboxes": [{"prop": t["prop"], "text": t["text"], "bbox": list(t["bbox"])} for t in tbboxes],
            }
        )

    ext_info = None
    if doc.external_symbol is not None:
        ext_info = {
            "name": doc.external_symbol.name,
            "description": doc.external_symbol.description,
            "pins": [
                {"name": p.name, "order": p.order, "x": p.x, "y": p.y}
                for p in doc.external_symbol.pins
            ],
            "local_bounds": list(doc.external_symbol.local_bounds()),
        }

    return {
        "path": str(doc.path.resolve()) if doc.path else None,
        "file_type": doc.file_type,
        "has_external_symbol": doc.external_symbol is not None,
        "external_symbol": ext_info,
        "symbol_library_names": [s.name for s in doc.symbol_library.symbols] if doc.symbol_library else [],
        "child_components": child_components,
        "instances": instances_info,
        "wires": [{"x1": w.x1, "y1": w.y1, "x2": w.x2, "y2": w.y2} for w in doc.wires],
        "nets": {k: [list(p) for p in sorted(v)] for k, v in sorted(nets.items())},
        "analysis_text": doc.text_line.value if doc.text_line else "",
        "simulator_mode": doc.simulator_mode_line.value if doc.simulator_mode_line else "",
        "canvas_bounds": list(compute_canvas_bounds(doc)),
        "free_regions": compute_free_regions(doc),
    }


def _normalize_param_updates(updates: Mapping[str, str] | Sequence[str]) -> list[tuple[list[str], str]]:
    """Parse updates into `(path_tokens, value)` where `path_tokens` is `[XMOD..., REF, PROP]` or `[REF]`."""
    pairs: list[tuple[str, str]] = []
    if isinstance(updates, Mapping):
        for k, v in updates.items():
            pairs.append((str(k).strip(), str(v)))
    else:
        for item in updates:
            s = str(item)
            if "=" not in s:
                raise ValidationError("Parameter update must have form REF[.PROP]=VAL", update=s)
            k, v = s.split("=", 1)
            pairs.append((k.strip(), v))
    parsed: list[tuple[list[str], str]] = []
    for key, val in pairs:
        tokens = [t.strip() for t in key.split(".") if t.strip()]
        if not tokens:
            raise ValidationError("Empty parameter target", target=key)
        parsed.append((tokens, val))
    return parsed


def _find_instance_by_ref(doc: SchematicDocument, ref: str) -> InstanceBlock | None:
    for inst in doc.instances:
        if inst.ref == ref:
            return inst
    low = ref.casefold()
    for inst in doc.instances:
        if inst.ref.casefold() == low:
            return inst
    return None


def _safe_child_relpath(base_dir: Path, rel_path: str) -> Path:
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / rel_path).resolve()
    if not candidate.is_file():
        raise SchematicError("Referenced child .sxcmp file does not exist", path=rel_path, resolved=str(candidate))
    try:
        candidate.relative_to(resolved_base)
    except ValueError as exc:
        raise SchematicError("Child .sxcmp path escapes parent directory", path=rel_path, base=str(resolved_base)) from exc
    return candidate


def _apply_doc_updates(
    source_path: Path,
    target_path: Path,
    entries: list[tuple[list[str], str]],
    files_written: list[str],
    changes: list[dict[str, Any]],
) -> None:
    doc = parse_schematic(source_path)
    direct: list[tuple[str, str, str]] = []
    by_child: dict[str, list[tuple[list[str], str]]] = {}

    for tokens, val in entries:
        if len(tokens) == 1:
            direct.append((tokens[0], "VALUE", val))
            continue
        # Check if first token matches a child component instance in this doc
        inst0 = _find_instance_by_ref(doc, tokens[0])
        if inst0 is not None and inst0.attr_type == "component":
            by_child.setdefault(inst0.ref, []).append((tokens[1:], val))
        elif len(tokens) == 2:
            direct.append((tokens[0], tokens[1], val))
        else:
            raise SchematicError(
                "Hierarchical component reference not found in schematic",
                component_ref=tokens[0],
                target=".".join(tokens),
                file=str(source_path),
            )

    for ref, prop, val in direct:
        inst = _find_instance_by_ref(doc, ref)
        if inst is None:
            raise SchematicError("Instance REF not found in schematic", ref=ref, file=str(source_path))
        old = inst.set_property(prop, val, newline=doc.newline)
        changes.append(
            {
                "file": str(target_path),
                "ref": inst.ref,
                "property": prop,
                "old_value": old,
                "new_value": val,
            }
        )

    same_dir = target_path.parent.resolve() == source_path.parent.resolve()
    inplace = target_path.resolve() == source_path.resolve()

    for comp_ref, child_entries in by_child.items():
        comp_inst = _find_instance_by_ref(doc, comp_ref)
        assert comp_inst is not None
        child_src = _safe_child_relpath(source_path.parent, comp_inst.path)
        if inplace:
            child_dst = child_src
        elif same_dir:
            # Non-destructive copy in same dir: suffix child name & re-point component path in target doc
            new_child_name = f"{target_path.stem}_{child_src.name}"
            child_dst = target_path.parent / new_child_name
            comp_inst.set_component_path(new_child_name)
        else:
            child_dst = (target_path.parent / comp_inst.path).resolve()
        _apply_doc_updates(child_src, child_dst, child_entries, files_written, changes)

    doc.save(target_path)
    files_written.append(str(target_path.resolve()))


def patch_parameters(
    path: str | Path,
    updates: Mapping[str, str] | Sequence[str],
    *,
    out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Operation 2: Non-destructively patch `REF[.PROP]=VAL` and hierarchical `XMOD.REF[.PROP]=VAL`."""
    source = Path(path).resolve()
    target = Path(out_path).resolve() if out_path is not None else source
    parsed = _normalize_param_updates(updates)
    before_nets = build_netgraph(parse_schematic(source))
    files_written: list[str] = []
    changes: list[dict[str, Any]] = []
    _apply_doc_updates(source, target, parsed, files_written, changes)
    after_nets = build_netgraph(parse_schematic(target))
    diff = diff_netgraphs(before_nets, after_nets)
    return {
        "ok": True,
        "source": str(source),
        "target": str(target),
        "files_written": files_written,
        "changes": changes,
        "netgraph_diff": diff,
    }


def _make_instance_block(
    sym: SymbolBlock,
    *,
    x: int,
    y: int,
    orient: str,
    ref: str | None,
    props: Mapping[str, str] | None,
    newline: str = "\n",
    visible_props: set[str] | None = None,
) -> InstanceBlock:
    header = f".Instance{newline}"
    attr = f'Attributes type=symbol name="{sym.name}" x={x} y={y} orient={orient}{newline}'
    overrides = dict(props or {})
    if ref is not None:
        overrides["REF"] = ref

    # Default visible properties: REF and VALUE (unless symbol hides them or caller specifies)
    vis_set = visible_props if visible_props is not None else {"REF", "VALUE"}
    prop_lines: list[PropertyLine] = []
    seen_names: set[str] = set()

    for sp in sym.properties:
        pname = sp.name
        seen_names.add(pname.casefold())
        # Check case-insensitive override
        val = sp.value
        for ok, ov in overrides.items():
            if ok.casefold() == pname.casefold():
                val = str(ov)
                break
        sym_vis = sp.attrs.get("visible")
        if pname.upper() in vis_set and sym.name.casefold() not in {"gnd"}:
            vis = "1"
        elif sym_vis == "0":
            vis = "0"
        else:
            vis = "1" if pname.upper() in {"REF", "VALUE"} else "0"
        normal = sp.attrs.get("normal", "Top")
        rotated = sp.attrs.get("rotated", "Top")
        escaped = escape_attr_value(val)
        line = f'Property name="{pname}" value="{escaped}" autopos=1 normal={normal} rotated={rotated} visible={vis} font=Default order=-1{newline}'
        prop_lines.append(
            PropertyLine(
                raw=line,
                name=pname,
                value=val,
                attrs={"name": pname, "value": val, "autopos": "1", "normal": normal, "rotated": rotated, "visible": vis},
            )
        )

    for ok, ov in overrides.items():
        if ok.casefold() not in seen_names:
            vis = "1" if ok.upper() in vis_set else "0"
            escaped = escape_attr_value(str(ov))
            line = f'Property name="{ok}" value="{escaped}" autopos=1 normal=Top rotated=Top visible={vis} font=Default order=-1{newline}'
            prop_lines.append(
                PropertyLine(
                    raw=line,
                    name=ok,
                    value=str(ov),
                    attrs={"name": ok, "value": str(ov), "autopos": "1", "normal": "Top", "rotated": "Top", "visible": vis},
                )
            )

    footer = [f"Netnames{newline}", f".EndInstance{newline}"]
    raw = header + attr + "".join(p.raw for p in prop_lines) + "".join(footer)
    return InstanceBlock(
        raw=raw,
        header_line=header,
        attr_line=attr,
        attr_type="symbol",
        name=sym.name,
        path="",
        x=x,
        y=y,
        orient=orient,
        properties=prop_lines,
        footer_lines=footer,
        dirty=False,
    )


def _make_wire_pair(x1: int, y1: int, x2: int, y2: int, newline: str = "\n") -> WirePair:
    wp = WirePair(raw="", x1=x1, y1=y1, x2=x2, y2=y2, dirty=True, newline=newline)
    wp.raw = wp.serialize()
    wp.dirty = False
    return wp


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], *, pad: int = 0) -> bool:
    return (a[0] - pad < b[2] + pad) and (a[2] + pad > b[0] - pad) and (a[1] - pad < b[3] + pad) and (a[3] + pad > b[1] - pad)


def insert_series(
    path: str | Path,
    *,
    ref: str,
    pin: str,
    device_name: str,
    new_ref: str,
    props: Mapping[str, str] | None = None,
    out_path: str | Path | None = None,
    symbol_sources: Sequence[str | Path] | None = None,
    install: str | Path | None = None,
) -> dict[str, Any]:
    """Operation 3: Insert a 2-pin device in series with `(ref, pin)` by splitting its wire or building a U-bypass."""
    source = Path(path).resolve()
    target = Path(out_path).resolve() if out_path is not None else source
    doc = parse_schematic(source)
    before_nets = build_netgraph(doc)

    anchor_inst = _find_instance_by_ref(doc, ref)
    if anchor_inst is None:
        raise SchematicError("Anchor instance not found", ref=ref)
    pins_w = instance_pins_world(doc, anchor_inst)
    pin_key = next((k for k in pins_w if k.casefold() == pin.casefold()), None)
    if pin_key is None:
        raise SchematicError("Anchor pin not found on instance", ref=ref, pin=pin, available=sorted(pins_w))
    px, py = pins_w[pin_key]

    # Identify original net containing (anchor_inst.ref, pin_key)
    orig_net_name = next((n for n, ps in before_nets.items() if (anchor_inst.ref, pin_key) in ps), None)

    sym = doc.ensure_symbol(device_name, symbol_sources=symbol_sources, install=install)
    if len(sym.pins) < 2:
        raise SchematicError("Series insertion requires a 2-pin symbol", device_name=device_name, pin_count=len(sym.pins))
    p1_def, p2_def = sym.pins[0], sym.pins[1]
    span = abs(p2_def.x - p1_def.x) + abs(p2_def.y - p1_def.y)
    if span <= 0:
        raise SchematicError("Series symbol pins coincide", device_name=device_name)

    # Locate wire touching (px, py)
    wire_idx: int | None = None
    wire_reversed = False
    for idx, item in enumerate(doc.body_items):
        if isinstance(item, WirePair):
            if (item.x1, item.y1) == (px, py):
                wire_idx = idx
                wire_reversed = False
                break
            if (item.x2, item.y2) == (px, py):
                wire_idx = idx
                wire_reversed = True
                break

    if wire_idx is None:
        # Check if (px, py) lands in the interior of an orthogonal wire; if so split at (px, py) first
        for idx, item in enumerate(doc.body_items):
            if isinstance(item, WirePair) and _point_on_orthogonal_interior((px, py), item):
                w = item
                w_left = _make_wire_pair(w.x1, w.y1, px, py, doc.newline)
                w_right = _make_wire_pair(px, py, w.x2, w.y2, doc.newline)
                doc.body_items[idx : idx + 1] = [w_left, w_right]
                wire_idx = idx + 1
                wire_reversed = False
                break

    if wire_idx is None:
        raise SchematicError("No wire found attached to anchor pin", ref=ref, pin=pin_key, point=(px, py))

    orig_wire = doc.body_items[wire_idx]
    assert isinstance(orig_wire, WirePair)
    qx, qy = (orig_wire.x1, orig_wire.y1) if wire_reversed else (orig_wire.x2, orig_wire.y2)
    dx, dy = qx - px, qy - py
    if dx != 0 and dy != 0:
        raise SchematicError("Only orthogonal wires are supported for automatic series splitting", wire=(px, py, qx, qy))

    is_horiz = dy == 0
    length = abs(dx) if is_horiz else abs(dy)
    step_sign = (1 if dx > 0 else -1) if is_horiz else (1 if dy > 0 else -1)
    orient, tp1, tp2 = choose_two_pin_orient((p1_def.x, p1_def.y), (p2_def.x, p2_def.y), dx, dy)

    new_wires: list[WirePair] = []
    if length >= span:
        mode = "inline"
        lead = snap_grid((length - span) // 2)
        if lead < 0:
            lead = 0
        if lead + span > length:
            lead = length - span
        if is_horiz:
            pt1 = (px + step_sign * lead, py)
            pt2 = (pt1[0] + step_sign * span, py)
        else:
            pt1 = (px, py + step_sign * lead)
            pt2 = (px, pt1[1] + step_sign * span)
        ix = pt1[0] - tp1[0]
        iy = pt1[1] - tp1[1]
        if pt1 != (px, py):
            new_wires.append(_make_wire_pair(px, py, pt1[0], pt1[1], doc.newline))
        if pt2 != (qx, qy):
            new_wires.append(_make_wire_pair(pt2[0], pt2[1], qx, qy, doc.newline))
    else:
        mode = "u_bypass"
        # Pick perpendicular offset (-480 or +480) avoiding existing symbol bboxes
        existing_boxes = [instance_bbox(doc, i) for i in doc.instances if i.name.casefold() not in _STRUCTURAL_SYMBOLS]
        chosen_offset = -480
        for cand_off in (-480, 480, -720, 720, -960, 960):
            if is_horiz:
                mid_x = snap_grid((px + qx) // 2 - step_sign * (span // 2))
                pt1 = (mid_x, py + cand_off)
                pt2 = (mid_x + step_sign * span, py + cand_off)
            else:
                mid_y = snap_grid((py + qy) // 2 - step_sign * (span // 2))
                pt1 = (px + cand_off, mid_y)
                pt2 = (px + cand_off, mid_y + step_sign * span)
            test_box = (min(pt1[0], pt2[0]) - 60, min(pt1[1], pt2[1]) - 60, max(pt1[0], pt2[0]) + 60, max(pt1[1], pt2[1]) + 60)
            if not any(_boxes_overlap(test_box, eb) for eb in existing_boxes):
                chosen_offset = cand_off
                break
        if is_horiz:
            by = py + chosen_offset
            # Align pt1/pt2 cleanly on bypass horizontal rail
            pt1_x = px if step_sign > 0 else px
            pt2_x = pt1_x + step_sign * span
            pt1 = (pt1_x, by)
            pt2 = (pt2_x, by)
            ix, iy = pt1[0] - tp1[0], pt1[1] - tp1[1]
            new_wires.append(_make_wire_pair(px, py, px, by, doc.newline))
            if pt2_x != qx:
                new_wires.append(_make_wire_pair(pt2_x, by, qx, by, doc.newline))
            new_wires.append(_make_wire_pair(qx, by, qx, qy, doc.newline))
        else:
            bx = px + chosen_offset
            pt1_y = py
            pt2_y = pt1_y + step_sign * span
            pt1 = (bx, pt1_y)
            pt2 = (bx, pt2_y)
            ix, iy = pt1[0] - tp1[0], pt1[1] - tp1[1]
            new_wires.append(_make_wire_pair(px, py, bx, py, doc.newline))
            if pt2_y != qy:
                new_wires.append(_make_wire_pair(bx, pt2_y, bx, qy, doc.newline))
            new_wires.append(_make_wire_pair(bx, qy, qx, qy, doc.newline))

    new_inst = _make_instance_block(sym, x=ix, y=iy, orient=orient, ref=new_ref, props=props, newline=doc.newline)
    doc.body_items[wire_idx : wire_idx + 1] = [*new_wires, new_inst]

    after_nets = build_netgraph(doc)
    allowed = {orig_net_name} if orig_net_name else None
    diff = diff_netgraphs(before_nets, after_nets, allowed_modified_nets=allowed)
    doc.save(target)

    return {
        "ok": True,
        "path": str(target),
        "new_ref": new_ref,
        "device_name": sym.name,
        "mode": mode,
        "placement": {"x": ix, "y": iy, "orient": orient, "pin1": list(pt1), "pin2": list(pt2)},
        "netgraph_diff": diff,
    }


def _resolve_shunt_anchor(doc: SchematicDocument, net_or_anchor: str | tuple[int, int]) -> tuple[int, int, str | None]:
    """Resolve a net name, `REF.PIN`, or `(x, y)` into an electrical anchor point `(ax, ay, net_name)`."""
    if isinstance(net_or_anchor, (tuple, list)) and len(net_or_anchor) == 2:
        return int(net_or_anchor[0]), int(net_or_anchor[1]), None

    spec = str(net_or_anchor).strip()
    if "." in spec:
        ref_part, pin_part = spec.split(".", 1)
        inst = _find_instance_by_ref(doc, ref_part)
        if inst is not None:
            pins_w = instance_pins_world(doc, inst)
            pk = next((k for k in pins_w if k.casefold() == pin_part.casefold()), None)
            if pk is not None:
                nets = build_netgraph(doc)
                nname = next((n for n, ps in nets.items() if (inst.ref, pk) in ps), None)
                return pins_w[pk][0], pins_w[pk][1], nname

    # Match net name (via term, modport, or netgraph pins)
    for inst in doc.instances:
        if inst.attr_type == "symbol" and inst.name.casefold() in {"term", "modport"}:
            if inst.value.strip().casefold() == spec.casefold():
                return inst.x, inst.y, inst.value.strip()

    nets = build_netgraph(doc)
    net_key = next((n for n in nets if n.casefold() == spec.casefold()), None)
    if net_key is not None and nets[net_key]:
        ref_name, pin_name = sorted(nets[net_key])[0]
        inst = _find_instance_by_ref(doc, ref_name)
        if inst is not None:
            pins_w = instance_pins_world(doc, inst)
            if pin_name in pins_w:
                return pins_w[pin_name][0], pins_w[pin_name][1], net_key

    raise SchematicError("Cannot resolve shunt anchor or net", net_or_anchor=net_or_anchor)


def insert_shunt(
    path: str | Path,
    *,
    net_or_anchor: str | tuple[int, int],
    device_name: str,
    new_ref: str,
    props: Mapping[str, str] | None = None,
    add_ground: bool = True,
    out_path: str | Path | None = None,
    symbol_sources: Sequence[str | Path] | None = None,
    install: str | Path | None = None,
) -> dict[str, Any]:
    """Operation 4: Drop an orthogonal stub from a net/pin into free space and attach a shunt device + local `gnd`."""
    source = Path(path).resolve()
    target = Path(out_path).resolve() if out_path is not None else source
    doc = parse_schematic(source)
    before_nets = build_netgraph(doc)

    ax, ay, net_name = _resolve_shunt_anchor(doc, net_or_anchor)
    sym = doc.ensure_symbol(device_name, symbol_sources=symbol_sources, install=install)
    if len(sym.pins) < 2:
        raise SchematicError("Shunt insertion requires a 2-pin symbol", device_name=device_name)
    gnd_sym = doc.ensure_symbol("gnd", symbol_sources=symbol_sources, install=install) if add_ground else None

    p1_def, p2_def = sym.pins[0], sym.pins[1]
    orient, tp1, tp2 = choose_two_pin_orient((p1_def.x, p1_def.y), (p2_def.x, p2_def.y), 0, 1)
    span_y = abs(tp2[1] - tp1[1])

    existing_boxes = [instance_bbox(doc, i) for i in doc.instances if i.name.casefold() not in _STRUCTURAL_SYMBOLS]
    # Search candidate (dx_shift, dy_drop) offsets to avoid collisions
    chosen: tuple[int, int] | None = None
    candidates = [
        (0, 360),
        (360, 360),
        (-360, 360),
        (720, 360),
        (-720, 360),
        (0, 720),
        (480, 720),
        (-480, 720),
        (960, 360),
        (1200, 360),
    ]
    for dx_shift, dy_drop in candidates:
        p1_world = (snap_grid(ax + dx_shift), snap_grid(ay + dy_drop))
        p2_world = (p1_world[0], p1_world[1] + span_y)
        cand_box = (p1_world[0] - 180, p1_world[1] - 60, p1_world[0] + 180, p2_world[1] + (240 if add_ground else 60))
        if not any(_boxes_overlap(cand_box, eb) for eb in existing_boxes):
            chosen = (dx_shift, dy_drop)
            break

    if chosen is None:
        # Place cleanly in bottom free region connected via right-aligned drop
        fr = compute_free_regions(doc)["right"]
        p1_world = (fr["x"], snap_grid(ay + 360))
    else:
        p1_world = (snap_grid(ax + chosen[0]), snap_grid(ay + chosen[1]))

    p2_world = (p1_world[0], p1_world[1] + span_y)
    ix = p1_world[0] - tp1[0]
    iy = p1_world[1] - tp1[1]

    # Add orthogonal stub wires from (ax, ay) to p1_world
    added_items: list[InstanceBlock | WirePair] = []
    if p1_world[0] != ax:
        added_items.append(_make_wire_pair(ax, ay, p1_world[0], ay, doc.newline))
    if p1_world[1] != ay:
        added_items.append(_make_wire_pair(p1_world[0], ay, p1_world[0], p1_world[1], doc.newline))

    new_inst = _make_instance_block(sym, x=ix, y=iy, orient=orient, ref=new_ref, props=props, newline=doc.newline)
    added_items.append(new_inst)

    gnd_pos = None
    if add_ground and gnd_sym is not None:
        gnd_y = p2_world[1] + 120
        added_items.append(_make_wire_pair(p2_world[0], p2_world[1], p2_world[0], gnd_y, doc.newline))
        gnd_inst = _make_instance_block(gnd_sym, x=p2_world[0], y=gnd_y, orient="N0", ref=None, props=None, newline=doc.newline, visible_props=set())
        added_items.append(gnd_inst)
        gnd_pos = [p2_world[0], gnd_y]

    for item in added_items:
        doc.insert_body_item(item)

    after_nets = build_netgraph(doc)
    diff = diff_netgraphs(before_nets, after_nets)
    doc.save(target)

    return {
        "ok": True,
        "path": str(target),
        "new_ref": new_ref,
        "device_name": sym.name,
        "anchor": {"x": ax, "y": ay, "net": net_name},
        "placement": {"x": ix, "y": iy, "orient": orient, "pin1": list(p1_world), "pin2": list(p2_world), "gnd": gnd_pos},
        "netgraph_diff": diff,
    }


def attach_module(
    path: str | Path,
    *,
    module_path: str | Path,
    ref: str,
    module_name: str,
    net_bindings: Mapping[str, str],
    region: str = "right",
    out_path: str | Path | None = None,
    symbol_sources: Sequence[str | Path] | None = None,
    install: str | Path | None = None,
) -> dict[str, Any]:
    """Operation 5: Place a `.sxcmp` module in an unoccupied `free_region` and wire aligned `term` labels to its external pins."""
    source = Path(path).resolve()
    target = Path(out_path).resolve() if out_path is not None else source
    doc = parse_schematic(source)
    before_nets = build_netgraph(doc)

    mod_input = Path(module_path)
    resolved_mod = mod_input.resolve() if mod_input.is_absolute() else (source.parent / mod_input).resolve()
    if not resolved_mod.is_file():
        raise SchematicError("Module .sxcmp file does not exist", module_path=str(module_path), resolved=str(resolved_mod))
    mod_doc = parse_schematic(resolved_mod)
    if mod_doc.external_symbol is None:
        raise SchematicError("Target .sxcmp has no external .Symbol interface", module_path=str(resolved_mod))

    ext_sym = mod_doc.external_symbol
    lx1, ly1, lx2, ly2 = ext_sym.local_bounds()
    center_x = (lx1 + lx2) / 2.0

    # Compute relative path from target directory if possible
    try:
        stored_rel_path = resolved_mod.relative_to(target.parent).as_posix()
    except ValueError:
        stored_rel_path = mod_input.as_posix()

    regions = compute_free_regions(doc)
    if region not in regions:
        raise ValidationError("Unknown free_region name", region=region, available=sorted(regions))
    reg = regions[region]
    # Leave 600-unit margin on left of region for left-side term stubs
    mx = snap_grid(reg["x"] + 600 - lx1)
    my = snap_grid(reg["y"] - ly1)

    term_sym = doc.ensure_symbol("term", symbol_sources=symbol_sources, install=install)
    nl = doc.newline
    comp_header = f".Instance{nl}"
    comp_attr = f'Attributes type=component path="{escape_attr_value(stored_rel_path)}" x={mx} y={my} orient=N0{nl}'
    comp_props = [
        f'Property name="REF" value="{escape_attr_value(ref)}" autopos=0 x=120 y=-240 align=LeftBase visible=1 font=Default order=-1{nl}',
        f'Property name="ModuleName" value="{escape_attr_value(module_name)}" autopos=0 x=120 y=-60 align=LeftBase visible=1 font=Default order=-1{nl}',
        f'Property name="MODEL" value="X" visible=0{nl}',
        f'Property name="SIMPLIS_TEMPLATE" value="<ref> <nodelist> <value>" visible=0{nl}',
        f'Property name="SIMULATOR" value="Simplis" visible=0{nl}',
    ]
    comp_footer = [f"Netnames{nl}", f".EndInstance{nl}"]
    comp_lines = [comp_header, comp_attr, *comp_props, *comp_footer]
    comp_inst = _parse_instance_block(comp_lines)
    doc.insert_body_item(comp_inst)

    bound_ports: list[dict[str, Any]] = []
    # Match case-insensitively on port name
    bindings_ci = {k.casefold(): (k, v) for k, v in net_bindings.items()}
    for pin_def in ext_sym.pins:
        hit = bindings_ci.get(pin_def.name.casefold())
        if hit is None:
            continue
        _, net_label = hit
        wx, wy = mx + pin_def.x, my + pin_def.y
        if pin_def.x <= center_x:
            # Left-side port: extend stub left and place N180 terminal facing left
            tx = wx - 360
            t_orient = "N180"
        else:
            # Right-side port: extend stub right and place N0 terminal facing right
            tx = wx + 360
            t_orient = "N0"
        doc.insert_body_item(_make_wire_pair(wx, wy, tx, wy, nl))
        term_inst = _make_instance_block(
            term_sym,
            x=tx,
            y=wy,
            orient=t_orient,
            ref=None,
            props={"VALUE": net_label},
            newline=nl,
            visible_props={"VALUE"},
        )
        doc.insert_body_item(term_inst)
        bound_ports.append({"port": pin_def.name, "net": net_label, "pin_world": [wx, wy], "term_world": [tx, wy]})

    doc.save(target)
    # Re-parse target so child component resolution uses target path cleanly
    after_nets = build_netgraph(parse_schematic(target))
    diff = diff_netgraphs(before_nets, after_nets)

    return {
        "ok": True,
        "path": str(target),
        "ref": ref,
        "module_name": module_name,
        "module_path": stored_rel_path,
        "region": region,
        "placement": {"x": mx, "y": my},
        "bound_ports": bound_ports,
        "netgraph_diff": diff,
    }
