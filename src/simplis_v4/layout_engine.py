"""Composable power-electronics Motif SheetAssembler & Static Layout Linter (pure stdlib)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import SchematicError, ValidationError
from .schematic_dom import (
    GRID_UNIT,
    InstanceBlock,
    RawBlock,
    SchematicDocument,
    SimulatorModeLine,
    SymbolBlock,
    SymbolLibraryBlock,
    TextLine,
    WirePair,
    _make_instance_block,
    _make_wire_pair,
    _parse_symbol_block,
    _point_on_orthogonal_interior,
    build_netgraph,
    escape_attr_value,
    instance_bbox,
    instance_pins_world,
    instance_text_bboxes,
    parse_schematic,
    snap_grid,
)


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MOTIFS_PATH = PLUGIN_ROOT / "assets" / "motifs" / "motifs.json"
_STRUCTURAL_LINT_SKIP = frozenset({"gnd", "term", "modport", "free_text", "probev_new"})
_PIN_CHECK_SKIP = frozenset({"gnd", "term", "modport", "free_text"})


def load_motif_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Load composable power-electronics motifs from `assets/motifs/motifs.json`."""
    source = Path(path) if path is not None else DEFAULT_MOTIFS_PATH
    if not source.is_file():
        raise SchematicError("Motif catalog not found", path=str(source))
    return json.loads(source.read_text(encoding="utf-8-sig"))


def list_motifs(path: str | Path | None = None) -> list[dict[str, Any]]:
    """List available motif names, bands, descriptions, and anchors."""
    catalog = load_motif_catalog(path)
    return [
        {
            "name": name,
            "band": spec["band"],
            "description": spec.get("description", ""),
            "width": spec["width"],
            "height": spec["height"],
            "anchors": sorted(spec.get("anchors", {}).keys()),
        }
        for name, spec in sorted(catalog.get("motifs", {}).items())
    ]


@dataclass
class _PlacedMotifRecord:
    motif_name: str
    band: str
    ox: int
    oy: int
    width: int
    height: int
    anchors: dict[str, dict[str, Any]]  # name -> {x, y, side, net, wired}


def _build_external_component_symbol(
    module_name: str,
    ports: Sequence[dict[str, Any]],
    newline: str = "\n",
) -> SymbolBlock:
    """Create a clean revision-8 external `.Symbol` box for a generated `.sxcmp` module."""
    left_ports = [p for p in ports if p.get("side", "left") == "left"]
    right_ports = [p for p in ports if p.get("side", "left") != "left"]
    rows = max(1, len(left_ports), len(right_ports))
    width = 2400
    height = max(960, snap_grid((rows + 1) * 480))
    nl = newline
    lines = [
        f".Symbol{nl}",
        f'Attributes format=1.0 revision=8 name="component" description="{escape_attr_value(module_name)}" track=1{nl}',
        f"Segment x1=0 y1=0 x2={width} y2=0{nl}",
        f"Segment x1={width} y1=0 x2={width} y2={height}{nl}",
        f"Segment x1={width} y1={height} x2=0 y2={height}{nl}",
        f"Segment x1=0 y1={height} x2=0 y2=0{nl}",
    ]
    order = 1
    for idx, p in enumerate(left_ports):
        py = snap_grid(480 + idx * 480)
        lines.append(
            f'Pin name="{escape_attr_value(p["name"])}" order={order} x=0 y={py} visible=1 xlabel=120 ylabel=-60 align=LeftBase rotated=0{nl}'
        )
        order += 1
    for idx, p in enumerate(right_ports):
        py = snap_grid(480 + idx * 480)
        lines.append(
            f'Pin name="{escape_attr_value(p["name"])}" order={order} x={width} y={py} visible=1 xlabel=-120 ylabel=-60 align=RightBase rotated=0{nl}'
        )
        order += 1
    lines.extend(
        [
            f'Property name="MODEL" value="X" visible=0{nl}',
            f'Property name="ModuleName" value="{escape_attr_value(module_name)}" visible=0{nl}',
            f'Property name="SIMULATOR" value="Simplis" visible=0{nl}',
            f".EndSymbol{nl}",
        ]
    )
    return _parse_symbol_block(lines)


class SheetAssembler:
    """Assemble clean 3-band revision-8 `.sxsch` / `.sxcmp` schematics from composable Motifs."""

    DEFAULT_BAND_Y: dict[str, int] = {
        "power": 0,
        "sense": 2640,
        "control": 5280,
    }

    def __init__(
        self,
        *,
        title: str = "",
        simulator_mode: str = "Simplis",
        analysis_text: str = "",
        as_component: bool = False,
        module_name: str = "module",
        external_ports: Sequence[dict[str, Any]] | None = None,
        motifs_path: str | Path | None = None,
        symbol_sources: Sequence[str | Path] | None = None,
        install: str | Path | None = None,
        band_gap_x: int = 960,
        newline: str = "\n",
    ) -> None:
        self.catalog = load_motif_catalog(motifs_path)
        self.symbol_sources = list(symbol_sources) if symbol_sources else None
        self.install = install
        self.band_gap_x = snap_grid(band_gap_x)
        self.newline = newline
        self.as_component = as_component
        self.module_name = module_name
        self.external_ports = list(external_ports or [])

        ext_sym = (
            _build_external_component_symbol(module_name, self.external_ports, newline=newline)
            if as_component
            else None
        )
        nl = newline
        self.doc = SchematicDocument(
            path=None,
            encoding="utf-8",
            newline=nl,
            prefix_blocks=[
                RawBlock(f"SIMetrixFile type=schematic format=1.0 revision=8{nl}"),
                RawBlock(f".Component{nl}"),
            ],
            external_symbol=ext_sym,
            between_ext_and_schem=[],
            schematic_header=f".Schematic{nl}",
            symbol_library=SymbolLibraryBlock(
                header_line=f".SymbolLibrary{nl}",
                symbols=[],
                footer_line=f".EndSymbolLibrary{nl}",
            ),
            body_items=[
                TextLine(raw=f'Text value="{escape_attr_value(analysis_text)}"{nl}', value=analysis_text),
                SimulatorModeLine(raw=f'SimulatorMode value="{escape_attr_value(simulator_mode)}"{nl}', value=simulator_mode),
            ],
            suffix_blocks=[
                RawBlock(f".EndSchematic{nl}"),
                RawBlock(f".EndComponent{nl}"),
            ],
        )

        self._band_cursor_x: dict[str, int] = {b: 1200 for b in self.DEFAULT_BAND_Y}
        self._placed_by_band: dict[str, list[_PlacedMotifRecord]] = defaultdict(list)
        self._placed_all: list[_PlacedMotifRecord] = []
        self._used_refs: set[str] = set()
        self._finalized_anchors = False

        if title:
            self.add_title(title, x=0, y=-960)

    def _allocate_ref(self, base: str | None) -> str | None:
        if not base:
            return None
        cand = base
        idx = 2
        while cand.casefold() in self._used_refs:
            cand = f"{base}_{idx}"
            idx += 1
        self._used_refs.add(cand.casefold())
        return cand

    def _ensure_symbol_with_fallback(self, symbol_name: str, fallback: str | None = None) -> SymbolBlock:
        try:
            return self.doc.ensure_symbol(symbol_name, symbol_sources=self.symbol_sources, install=self.install)
        except SchematicError:
            if fallback:
                return self.doc.ensure_symbol(fallback, symbol_sources=self.symbol_sources, install=self.install)
            raise

    def add_title(self, text: str, *, x: int = 0, y: int = -960) -> InstanceBlock:
        sym = self._ensure_symbol_with_fallback("Free_text")
        inst = _make_instance_block(
            sym,
            x=snap_grid(x),
            y=snap_grid(y),
            orient="N0",
            ref=None,
            props={"VALUE": text},
            newline=self.newline,
            visible_props={"VALUE"},
        )
        self.doc.insert_body_item(inst)
        return inst

    def set_analysis_text(self, text: str) -> None:
        if self.doc.text_line is not None:
            self.doc.text_line.set_value(text)

    def add_wire(self, x1: int, y1: int, x2: int, y2: int) -> WirePair:
        wp = _make_wire_pair(snap_grid(x1), snap_grid(y1), snap_grid(x2), snap_grid(y2), self.newline)
        self.doc.insert_body_item(wp)
        return wp

    def add_instance(
        self,
        symbol_name: str,
        *,
        x: int,
        y: int,
        orient: str = "N0",
        ref: str | None = None,
        props: Mapping[str, str] | None = None,
        visible_props: set[str] | None = None,
        fallback_symbol: str | None = None,
    ) -> InstanceBlock:
        sym = self._ensure_symbol_with_fallback(symbol_name, fallback=fallback_symbol)
        allocated = self._allocate_ref(ref) if ref is not None else None
        inst = _make_instance_block(
            sym,
            x=snap_grid(x),
            y=snap_grid(y),
            orient=orient,
            ref=allocated,
            props=props,
            newline=self.newline,
            visible_props=visible_props,
        )
        self.doc.insert_body_item(inst)
        return inst

    def add_term(self, net_name: str, *, x: int, y: int, orient: str = "N0") -> InstanceBlock:
        sym = self._ensure_symbol_with_fallback("term")
        # Place VALUE neatly clear of wire stub
        inst = _make_instance_block(
            sym,
            x=snap_grid(x),
            y=snap_grid(y),
            orient=orient,
            ref=None,
            props={"VALUE": net_name},
            newline=self.newline,
            visible_props={"VALUE"},
        )
        # Position term VALUE clearly outside the box so it never collides with wire stubs
        val_prop = inst.get_property("VALUE")
        if val_prop is not None:
            nl = self.newline
            if orient.upper() == "N180":
                val_prop.raw = (
                    f'Property name="VALUE" value="{escape_attr_value(net_name)}" '
                    f'autopos=0 x=280 y=30 align=RightBase visible=1 font=Default order=-1{nl}'
                )
                val_prop.attrs.update({"autopos": "0", "x": "280", "y": "30", "align": "RightBase", "visible": "1"})
            else:
                val_prop.raw = (
                    f'Property name="VALUE" value="{escape_attr_value(net_name)}" '
                    f'autopos=0 x=280 y=30 align=LeftBase visible=1 font=Default order=-1{nl}'
                )
                val_prop.attrs.update({"autopos": "0", "x": "280", "y": "30", "align": "LeftBase", "visible": "1"})
            inst.dirty = True
        self.doc.insert_body_item(inst)
        return inst

    def add_gnd(self, *, x: int, y: int) -> InstanceBlock:
        return self.add_instance("gnd", x=x, y=y, orient="N0", ref=None, visible_props=set())

    def add_motif(
        self,
        motif_name: str,
        *,
        band: str | None = None,
        ref_suffix: str = "",
        param_overrides: Mapping[str, Mapping[str, str]] | None = None,
        net_bindings: Mapping[str, str] | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, Any]:
        """Instantiate a named Motif into its functional band and return world anchor coordinates."""
        motifs = self.catalog.get("motifs", {})
        if motif_name not in motifs:
            raise ValidationError("Unknown motif name", motif_name=motif_name, available=sorted(motifs))
        spec = motifs[motif_name]
        chosen_band = band or spec.get("band", "power")
        if chosen_band not in self._band_cursor_x:
            self._band_cursor_x[chosen_band] = 1200

        ox = snap_grid(x) if x is not None else self._band_cursor_x[chosen_band]
        oy = snap_grid(y) if y is not None else self.DEFAULT_BAND_Y.get(chosen_band, 0)

        overrides = param_overrides or {}
        placed_refs: dict[str, str | None] = {}
        for inst_spec in spec.get("instances", []):
            inst_id = inst_spec["id"]
            sym_name = inst_spec["symbol"]
            fallback = inst_spec.get("fallback_symbol")
            props = dict(inst_spec.get("props", {}))
            if inst_id in overrides:
                props.update({k: str(v) for k, v in overrides[inst_id].items()})
            ref_base = inst_spec.get("ref_prefix")
            if ref_base:
                ref_name = f"{ref_base}{ref_suffix}"
            else:
                ref_name = None
            vis_list = inst_spec.get("visible_props")
            vis_set = set(vis_list) if vis_list is not None else {"REF", "VALUE"}
            if sym_name.casefold() == "term":
                inst = self.add_term(
                    str(props.get("VALUE", "NET")),
                    x=ox + int(inst_spec["x"]),
                    y=oy + int(inst_spec["y"]),
                    orient=inst_spec.get("orient", "N0"),
                )
            else:
                inst = self.add_instance(
                    sym_name,
                    x=ox + int(inst_spec["x"]),
                    y=oy + int(inst_spec["y"]),
                    orient=inst_spec.get("orient", "N0"),
                    ref=ref_name,
                    props=props,
                    visible_props=vis_set,
                    fallback_symbol=fallback,
                )
            placed_refs[inst_id] = inst.ref or None

        for w in spec.get("wires", []):
            self.add_wire(ox + int(w[0]), oy + int(w[1]), ox + int(w[2]), oy + int(w[3]))

        bindings = net_bindings or {}
        world_anchors: dict[str, dict[str, Any]] = {}
        for aname, aspec in spec.get("anchors", {}).items():
            net_name = bindings.get(aname, aspec.get("default_net", aname))
            world_anchors[aname] = {
                "x": ox + int(aspec["x"]),
                "y": oy + int(aspec["y"]),
                "side": aspec.get("side", "left"),
                "net": net_name,
                "wired": False,
            }

        rec = _PlacedMotifRecord(
            motif_name=motif_name,
            band=chosen_band,
            ox=ox,
            oy=oy,
            width=int(spec["width"]),
            height=int(spec["height"]),
            anchors=world_anchors,
        )
        self._placed_by_band[chosen_band].append(rec)
        self._placed_all.append(rec)
        if x is None:
            self._band_cursor_x[chosen_band] = snap_grid(ox + int(spec["width"]) + self.band_gap_x)

        return {
            "motif": motif_name,
            "band": chosen_band,
            "origin": [ox, oy],
            "refs": placed_refs,
            "anchors": {k: {"x": v["x"], "y": v["y"], "net": v["net"]} for k, v in world_anchors.items()},
        }

    def finalize_connections(self) -> None:
        """Wire directly adjacent same-band anchors with matching nets, and bind remaining anchors via aligned `term` labels."""
        if self._finalized_anchors:
            return
        self._finalized_anchors = True

        # 1. Connect horizontally adjacent same-band motifs when net & Y align cleanly
        for band, records in self._placed_by_band.items():
            for left_rec, right_rec in zip(records, records[1:]):
                for la in left_rec.anchors.values():
                    if la["side"] != "right" or la["wired"] or not la["net"]:
                        continue
                    for ra in right_rec.anchors.values():
                        if ra["side"] != "left" or ra["wired"] or ra["net"] != la["net"]:
                            continue
                        if la["y"] == ra["y"] and ra["x"] >= la["x"]:
                            if ra["x"] > la["x"]:
                                self.add_wire(la["x"], la["y"], ra["x"], ra["y"])
                            la["wired"] = True
                            ra["wired"] = True
                            break

        # 2. Emit aligned `term` labels for all remaining unbound anchors
        # Avoid crowding when two anchors on the same side are only 120 units apart vertically
        for rec in self._placed_all:
            # Group remaining anchors by side and sort by y
            for side in ("left", "right"):
                side_anchors = sorted(
                    (a for a in rec.anchors.values() if a["side"] == side and not a["wired"] and a["net"]),
                    key=lambda item: item["y"],
                )
                prev_y: int | None = None
                for a in side_anchors:
                    tx, ty = a["x"], a["y"]
                    if prev_y is not None and abs(ty - prev_y) <= 120:
                        # Stagger horizontally by 240 so label text stays clean and non-overlapping
                        step = -240 if side == "left" else 240
                        self.add_wire(tx, ty, tx + step, ty)
                        tx += step
                    orient = "N180" if side == "left" else "N0"
                    self.add_term(a["net"], x=tx, y=ty, orient=orient)
                    a["wired"] = True
                    prev_y = ty

    def build(self) -> SchematicDocument:
        """Finalize connections and return the assembled `SchematicDocument`."""
        self.finalize_connections()
        return self.doc

    def save(self, target: str | Path) -> SchematicDocument:
        """Build and write the assembled `.sxsch`/`.sxcmp` file."""
        doc = self.build()
        doc.save(target)
        return doc


# ---------------------------------------------------------------------------
# Static Aesthetic Layout Linter
# ---------------------------------------------------------------------------


def _strict_box_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def _wire_intersects_strict_box(w: WirePair, box: tuple[int, int, int, int]) -> bool:
    """Return True if an orthogonal wire segment cuts into the strict interior of `box`."""
    bx1, by1, bx2, by2 = box
    if bx2 <= bx1 or by2 <= by1:
        return False
    if w.y1 == w.y2:
        y = w.y1
        if not (by1 < y < by2):
            return False
        wx1, wx2 = (w.x1, w.x2) if w.x1 <= w.x2 else (w.x2, w.x1)
        return wx1 < bx2 and wx2 > bx1
    if w.x1 == w.x2:
        x = w.x1
        if not (bx1 < x < bx2):
            return False
        wy1, wy2 = (w.y1, w.y2) if w.y1 <= w.y2 else (w.y2, w.y1)
        return wy1 < by2 and wy2 > by1
    # Fallback bounding-box check for diagonal wires
    wx1, wx2 = min(w.x1, w.x2), max(w.x1, w.x2)
    wy1, wy2 = min(w.y1, w.y2), max(w.y1, w.y2)
    return wx1 < bx2 and wx2 > bx1 and wy1 < by2 and wy2 > by1


def _wire_length(w: WirePair) -> int:
    return abs(w.x2 - w.x1) + abs(w.y2 - w.y1)


def _wire_axis(w: WirePair) -> str:
    if w.y1 == w.y2:
        return "H"
    if w.x1 == w.x2:
        return "V"
    return "D"


def lint_schematic(
    doc_or_path: SchematicDocument | str | Path,
    *,
    max_wire_length: int = 7200,
    max_wire_bends: int = 5,
) -> dict[str, Any]:
    """Static aesthetic & connectivity linter for `.sxsch`/`.sxcmp` schematics.

    Checks:
      - `E_OVERLAP_SYMBOL`: symbol body bounding box overlaps.
      - `E_WIRE_THROUGH_BODY`: wire segment cuts through interior of an unrelated symbol body.
      - `E_AMBIGUOUS_CROSS`: 4-way wire junction or overlapping collinear wire ambiguity.
      - `W_TEXT_COLLISION`: visible REF/VALUE text box intersects wires or other symbols.
      - `W_LONG_FEEDBACK_WIRE`: contiguous wire tree exceeds length/bend threshold (recommend named `term`).
      - `W_FLOATING_PIN`: unconnected device pin.
    """
    doc = parse_schematic(doc_or_path) if not isinstance(doc_or_path, SchematicDocument) else doc_or_path

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    instances = doc.instances
    wires = doc.wires

    inst_meta: list[dict[str, Any]] = []
    all_pin_points: dict[tuple[int, int], list[int]] = defaultdict(list)

    for idx, inst in enumerate(instances):
        sym_low = inst.name.casefold() if inst.attr_type == "symbol" else "__component__"
        pins = instance_pins_world(doc, inst)
        full_box = instance_bbox(doc, inst, body_only=False)
        body_box = instance_bbox(doc, inst, body_only=True)
        text_boxes = instance_text_bboxes(doc, inst)
        for pt in pins.values():
            all_pin_points[pt].append(idx)
        inst_meta.append(
            {
                "idx": idx,
                "inst": inst,
                "ref": inst.ref or f"{inst.name}@{inst.x},{inst.y}",
                "sym_low": sym_low,
                "pins": pins,
                "pin_set": set(pins.values()),
                "full_box": full_box,
                "body_box": body_box,
                "text_boxes": text_boxes,
            }
        )

    # 1. E_OVERLAP_SYMBOL
    real_devices = [m for m in inst_meta if m["sym_low"] not in _STRUCTURAL_LINT_SKIP]
    for i in range(len(real_devices)):
        a = real_devices[i]
        for j in range(i + 1, len(real_devices)):
            b = real_devices[j]
            if _strict_box_overlap(a["body_box"], b["body_box"]):
                errors.append(
                    {
                        "code": "E_OVERLAP_SYMBOL",
                        "severity": "error",
                        "message": f"Symbol bodies overlap: {a['ref']} and {b['ref']}",
                        "location": [a["inst"].x, a["inst"].y],
                        "details": {"a": a["ref"], "b": b["ref"], "a_bbox": list(a["body_box"]), "b_bbox": list(b["body_box"])},
                    }
                )

    # 2. E_WIRE_THROUGH_BODY
    for w_idx, w in enumerate(wires):
        w_pts = {(w.x1, w.y1), (w.x2, w.y2)}
        for m in real_devices:
            # Shrink body box by 1 unit so tangent wires along a component outline are allowed
            bx1, by1, bx2, by2 = m["body_box"]
            inner = (bx1 + 1, by1 + 1, bx2 - 1, by2 - 1)
            if not _wire_intersects_strict_box(w, inner):
                continue
            # If the wire terminates at one of this device's own pins, only flag if it passes all the way across the body
            if w_pts & m["pin_set"]:
                # Allow short stubs touching boundary pins; flag if wire extends past opposite edge
                other_pts = w_pts - m["pin_set"]
                if not other_pts:
                    continue
                ox, oy = next(iter(other_pts))
                if not (bx1 < ox < bx2 and by1 < oy < by2):
                    # Check if segment stays strictly outside or exits opposite side
                    pin_pt = next(iter(w_pts & m["pin_set"]))
                    px, py = pin_pt
                    if (w.y1 == w.y2 and min(px, ox) < bx1 + 1 and max(px, ox) > bx2 - 1) or (
                        w.x1 == w.x2 and min(py, oy) < by1 + 1 and max(py, oy) > by2 - 1
                    ):
                        pass  # crosses completely through body -> flag
                    else:
                        continue
            errors.append(
                {
                    "code": "E_WIRE_THROUGH_BODY",
                    "severity": "error",
                    "message": f"Wire ({w.x1},{w.y1})-({w.x2},{w.y2}) passes through symbol body {m['ref']}",
                    "location": [w.x1, w.y1],
                    "details": {"wire_index": w_idx, "wire": [w.x1, w.y1, w.x2, w.y2], "ref": m["ref"], "body_bbox": list(m["body_box"])},
                }
            )

    # 3. E_AMBIGUOUS_CROSS (4-way wire junctions & collinear overlapping segments)
    # Count wire rays leaving each junction point (endpoint +1, interior pass-through +2)
    point_rays: dict[tuple[int, int], int] = defaultdict(int)
    wire_endpoints: set[tuple[int, int]] = set()
    for w in wires:
        if (w.x1, w.y1) == (w.x2, w.y2):
            continue
        p1, p2 = (w.x1, w.y1), (w.x2, w.y2)
        wire_endpoints.add(p1)
        wire_endpoints.add(p2)
        point_rays[p1] += 1
        point_rays[p2] += 1

    # Add +2 rays when an endpoint lands on the interior of another orthogonal wire
    for pt in wire_endpoints:
        for w in wires:
            if _point_on_orthogonal_interior(pt, w):
                point_rays[pt] += 2

    for pt, rays in sorted(point_rays.items()):
        if rays >= 4:
            errors.append(
                {
                    "code": "E_AMBIGUOUS_CROSS",
                    "severity": "error",
                    "message": f"Ambiguous 4-way wire junction at {pt} (stagger into two 3-way T-junctions)",
                    "location": list(pt),
                    "details": {"point": list(pt), "ray_count": rays},
                }
            )

    # 4. W_TEXT_COLLISION
    for m in inst_meta:
        for tb in m["text_boxes"]:
            tbox = tb["bbox"]
            # Check collision against wires
            collided = False
            for w in wires:
                if _wire_intersects_strict_box(w, tbox):
                    warnings.append(
                        {
                            "code": "W_TEXT_COLLISION",
                            "severity": "warning",
                            "message": f"Visible text '{tb['text']}' ({m['ref']}.{tb['prop']}) intersects wire ({w.x1},{w.y1})-({w.x2},{w.y2})",
                            "location": [tbox[0], tbox[1]],
                            "details": {"ref": m["ref"], "prop": tb["prop"], "text": tb["text"], "wire": [w.x1, w.y1, w.x2, w.y2]},
                        }
                    )
                    collided = True
                    break
            if collided:
                continue
            # Check collision against other device bodies
            for other in real_devices:
                if other["idx"] == m["idx"]:
                    continue
                if _strict_box_overlap(tbox, other["body_box"]):
                    warnings.append(
                        {
                            "code": "W_TEXT_COLLISION",
                            "severity": "warning",
                            "message": f"Visible text '{tb['text']}' ({m['ref']}.{tb['prop']}) overlaps symbol {other['ref']}",
                            "location": [tbox[0], tbox[1]],
                            "details": {"ref": m["ref"], "prop": tb["prop"], "other_ref": other["ref"]},
                        }
                    )
                    break

    # 5. W_LONG_FEEDBACK_WIRE (contiguous physical wire components)
    if wires:
        adj: dict[int, set[int]] = {i: set() for i in range(len(wires))}
        pt_to_wires: dict[tuple[int, int], list[int]] = defaultdict(list)
        for i, w in enumerate(wires):
            pt_to_wires[(w.x1, w.y1)].append(i)
            pt_to_wires[(w.x2, w.y2)].append(i)
        for idxs in pt_to_wires.values():
            for a in idxs:
                for b in idxs:
                    if a != b:
                        adj[a].add(b)
        for i, wi in enumerate(wires):
            for j, wj in enumerate(wires):
                if i < j and (
                    _point_on_orthogonal_interior((wi.x1, wi.y1), wj)
                    or _point_on_orthogonal_interior((wi.x2, wi.y2), wj)
                    or _point_on_orthogonal_interior((wj.x1, wj.y1), wi)
                    or _point_on_orthogonal_interior((wj.x2, wj.y2), wi)
                ):
                    adj[i].add(j)
                    adj[j].add(i)

        visited: set[int] = set()
        for start in range(len(wires)):
            if start in visited:
                continue
            comp: list[int] = []
            stack = [start]
            visited.add(start)
            while stack:
                cur = stack.pop()
                comp.append(cur)
                for nxt in adj[cur]:
                    if nxt not in visited:
                        visited.add(nxt)
                        stack.append(nxt)
            total_len = sum(_wire_length(wires[i]) for i in comp)
            # Count true corner bends (unique vertices where both H and V segments meet)
            corner_pts: dict[tuple[int, int], set[str]] = defaultdict(set)
            for i in comp:
                ax = _wire_axis(wires[i])
                corner_pts[(wires[i].x1, wires[i].y1)].add(ax)
                corner_pts[(wires[i].x2, wires[i].y2)].add(ax)
            bends = sum(1 for axes in corner_pts.values() if len(axes) > 1)
            if total_len > max_wire_length or (bends > max_wire_bends and total_len > max_wire_length // 2):
                w0 = wires[comp[0]]
                warnings.append(
                    {
                        "code": "W_LONG_FEEDBACK_WIRE",
                        "severity": "warning",
                        "message": f"Long/complex wire run (length={total_len}, bends={bends}); consider named `term` labels",
                        "location": [w0.x1, w0.y1],
                        "details": {"segment_count": len(comp), "total_length": total_len, "bends": bends},
                    }
                )

    # 6. W_FLOATING_PIN
    for m in inst_meta:
        if m["sym_low"] in _PIN_CHECK_SKIP:
            continue
        for pin_name, pt in m["pins"].items():
            connected = (
                pt in wire_endpoints
                or len(all_pin_points.get(pt, [])) > 1
                or any(_point_on_orthogonal_interior(pt, w) for w in wires)
            )
            if not connected:
                warnings.append(
                    {
                        "code": "W_FLOATING_PIN",
                        "severity": "warning",
                        "message": f"Floating unconnected pin {m['ref']}.{pin_name} at {pt}",
                        "location": list(pt),
                        "details": {"ref": m["ref"], "pin": pin_name, "point": list(pt)},
                    }
                )

    score = max(0, min(100, 100 - 20 * len(errors) - 5 * len(warnings)))
    return {
        "ok": len(errors) == 0,
        "score": score,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "error_count": len(errors),
            "warning_count": len(warnings),
            "instance_count": len(instances),
            "wire_count": len(wires),
            "net_count": len(build_netgraph(doc)),
        },
    }
