"""Bilingual SIMPLIS 8.40 device lookup & .lb model interface inspector (pure stdlib)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .errors import ValidationError
from .runtime import resolve_runtime


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REFERENCE_DIR = PLUGIN_ROOT / "assets" / "device-reference"
DEFAULT_REFERENCE_INDEX = DEFAULT_REFERENCE_DIR / "index.json"
DEFAULT_REFERENCE_SCHEMATIC = DEFAULT_REFERENCE_DIR / "devices.sxsch"

# Priority order when resolving exact symbol definitions across installed 8.40 libraries.
PREFERRED_LIBRARY_ORDER: tuple[str, ...] = (
    "passives.sxslb",
    "sources.sxslb",
    "connection.sxslb",
    "simplis.sxslb",
    "simplis_analog_functions.sxslb",
    "simplis_discrete_time_filters.sxslb",
    "SIMPLIS_SYSTEMDESIGNER.sxslb",
    "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb",
    "SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb",
    "analog.sxslb",
    "digital.sxslb",
    "semiconductors.sxslb",
    "psu.sxslb",
    "power_supply_source_and_loads.sxslb",
)

FEATURED_840_LIBRARIES: dict[str, str] = {
    "SIMPLIS_SYSTEMDESIGNER.sxslb": "SystemDesigner Digital Control",
    "SIMPLIS_SYSTEMDESIGNER_PROBES.sxslb": "SystemDesigner Digital Bode/Bus Probes",
    "SIMPLIS_SYSTEMDESIGNER_PWMs.sxslb": "SystemDesigner Digital ePWM Modulators",
    "simplis_discrete_time_filters.sxslb": "Discrete-Time Z-Domain Filters (DTF)",
    "simplis_analog_functions.sxslb": "SIMPLIS Analog Functions & Laplace S-Domain",
    "simplis.sxslb": "SIMPLIS Core Primitives & POP Trigger",
}

# 60+ bilingual Chinese/English power-electronics query aliases.
BILINGUAL_ALIASES: dict[str, tuple[str, ...]] = {
    # Passives & Magnetics
    "电阻": ("res", "resistor"),
    "电容": ("cap", "capacitor"),
    "电感": ("ind", "inductor"),
    "耦合电感": ("coupled", "inductor", "mutual", "xfmr"),
    "变压器": ("transformer", "xfmr", "tx_"),
    "磁芯": ("core", "saturable", "inductor"),
    "非线性电感": ("nonlin", "ind", "saturable"),
    "分段线性电阻": ("pwlr", "simplis_pwlr_box"),
    "分段线性": ("pwl", "pwlr", "vpwl", "ipwl"),
    # Power switches & semiconductors
    "功率管": ("mosfet", "nmos", "pmos", "pwrmos", "switch", "vcswitch"),
    "开关管": ("mosfet", "nmos", "switch", "vcswitch"),
    "开关": ("switch", "vcswitch", "ccswitch", "simplis_prim_vcswitch"),
    "压控开关": ("vcswitch", "simplis_prim_vcswitch"),
    "流控开关": ("ccswitch", "simplis_prim_ccswitch"),
    "场效应管": ("mosfet", "nmos", "pmos"),
    "mosfet": ("mosfet", "nmos", "pmos", "pwrmos"),
    "igbt": ("igbt",),
    "二极管": ("diode", "dio"),
    "肖特基": ("schottky", "diode"),
    "稳压管": ("zener", "diode"),
    "光耦": ("opto", "coupler", "pc817", "tl431"),
    # Sources & loads
    "直流电压源": ("dc_source", "voltage", "source"),
    "直流电流源": ("dc_isource", "current", "source"),
    "交流电压源": ("ac_source", "ac", "source"),
    "交流电流源": ("ac_isource", "ac", "current", "source"),
    "脉冲": ("pulse", "vwave", "iwave", "square"),
    "脉冲源": ("vwave_v2", "iwave_v2", "pulse"),
    "方波": ("vwave_v2", "iwave_v2", "square"),
    "三角波": ("vwave_v2", "triangle", "ramp"),
    "斜坡": ("ramp", "sawtooth", "vwave_v2", "vpwl"),
    "锯齿波": ("sawtooth", "ramp", "vwave_v2"),
    "负载跃变": ("ipwl", "iwave_v2", "load", "step"),
    "负载": ("load", "dc_isource", "iwave_v2", "ipwl"),
    "电源": ("dc_source", "source", "supply"),
    "压控电压源": ("vcvs",),
    "压控电流源": ("vccs",),
    "流控电压源": ("ccvs",),
    "流控电流源": ("cccs",),
    # Analog control & math
    "运放": ("opamp", "amp", "param_opamp"),
    "放大器": ("opamp", "amp", "vcvs"),
    "跨导": ("vccs", "ota", "transconductance"),
    "比较器": ("comp", "comparator", "simplis_digi1_comp"),
    "锁存器": ("latch", "srlatch", "simplis_digi1_srlatch", "simplis_prim_latch"),
    "触发器": ("dff", "flip", "flop", "simplis_digi1_dff"),
    "死区": ("deadtime", "delay", "driver", "buf"),
    "驱动": ("driver", "totem", "buf", "gate"),
    "单稳态": ("1shot", "oneshot", "simplis_1shot", "monostable"),
    "加法器": ("summer", "simplis_summer", "adder"),
    "减法器": ("summer", "subtractor", "simplis_summer"),
    "乘法器": ("multiplier", "mult"),
    "限幅器": ("limiter", "clamp"),
    "压控振荡器": ("vco", "simplis_vco"),
    "拉普拉斯": ("laplace", "simplis_laplacexfer", "xfer"),
    "传递函数": ("laplace", "simplis_laplacexfer", "dtf", "filter"),
    # Digital, DTF & SystemDesigner
    "采样保持": ("snh", "sample", "hold", "simplis_dtf_snh"),
    "跟踪保持": ("tnh", "track", "hold", "simplis_dtf_tnh"),
    "采样时钟": ("scg", "clock", "simplis_dtf_scg"),
    "单位延时": ("unit_delay", "delay", "dtf_unit_delay", "sd_unit_delay"),
    "数字滤波器": ("dtf", "filter", "simplis_dtf_", "1pole", "2pole"),
    "离散": ("dtf", "discrete", "simplis_dtf_"),
    "pid": ("pid", "simplis_dtf_pid", "compensator"),
    "数字控制": ("simplis_sd_", "systemdesigner", "dtf", "epwm"),
    "adc": ("simplis_sd_adc", "adc"),
    "dac": ("simplis_sd_dac", "dac"),
    "epwm": ("epwm", "pwm", "simplis_sd_"),
    "调制器": ("pwm", "epwm", "tem_pwm", "modulator"),
    "寄存器": ("data_reg", "reg", "dff"),
    "移位": ("shift", "simplis_sd_shift"),
    "多路选择器": ("mux", "simplis_sd_mux"),
    "与门": ("and", "simplis_digi1_and"),
    "或门": ("or", "simplis_digi1_or"),
    "缓冲器": ("buf", "buffer", "simplis_digi1_buf"),
    # Probes, POP & Connections
    "波特探针": ("bode", "bode_probe2", "simplis_sd_bode_probe"),
    "环路注入": ("bode_probe2", "ac_source", "bode"),
    "扫频": ("bode", "ac_source", "ac_isource"),
    "电流探针": ("inlinecurrentprobe", "current", "probe"),
    "电压探针": ("probev_new", "voltage", "probe"),
    "探针": ("probe", "bode_probe2", "inlinecurrentprobe", "probev_new"),
    "pop": ("periodic_op", "periodic_op_v8", "pop"),
    "稳态触发": ("periodic_op", "periodic_op_v8", "pop"),
    "接地": ("gnd", "ground"),
    "参考地": ("gnd", "ground"),
    "网络标签": ("term", "terminal", "label"),
    "子模块端口": ("modport", "port"),
}

_ATTR_RE = re.compile(r'(\w+)=(?:"((?:\\.|[^"\\])*)"|([^\s]+))')
_SYMBOL_BLOCK_RE = re.compile(r"(?ms)^\.Symbol[ \t]*\n(.*?)^\.EndSymbol[ \t]*$")
_SUBCKT_RE = re.compile(r"(?im)^\.subckt\s+([^\r\n]+)((?:\r?\n\+[^\r\n]*)*)")
_KEYVAL_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_$]*)\s*=\s*('[^']*'|\"[^\"]*\"|[^\s+]+)")


def parse_attr_line(line: str) -> dict[str, str]:
    """Parse SIMetrix key=value attribute pairs from a single line."""
    return {
        m.group(1): m.group(2) if m.group(2) is not None else m.group(3)
        for m in _ATTR_RE.finditer(line)
    }


def parse_symbol_library(path: str | Path, *, include_definition: bool = True) -> list[dict[str, Any]]:
    """Parse all `.Symbol ... .EndSymbol` blocks from a `.sxslb`, `.sxsch`, or `.sxcmp` file."""
    source = Path(path)
    raw = source.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
    entries: list[dict[str, Any]] = []
    for match in _SYMBOL_BLOCK_RE.finditer(text):
        body = match.group(1)
        lines = body.splitlines()
        meta: dict[str, str] = {}
        pins: list[dict[str, Any]] = []
        props: list[dict[str, str]] = []
        for line in lines:
            if line.startswith("Attributes "):
                meta = parse_attr_line(line)
            elif line.startswith("Pin "):
                p = parse_attr_line(line)
                pins.append(
                    {
                        "name": p.get("name", ""),
                        "order": int(p.get("order", len(pins) + 1)),
                        "x": int(p.get("x", 0)),
                        "y": int(p.get("y", 0)),
                        "visible": p.get("visible", "0"),
                    }
                )
            elif line.startswith("Property "):
                props.append(parse_attr_line(line))
        pins.sort(key=lambda item: item["order"])
        name = meta.get("name", "")
        if not name:
            continue
        item: dict[str, Any] = {
            "name": name,
            "description": meta.get("description", ""),
            "catalog": meta.get("catalog", ""),
            "pins": pins,
            "properties": props,
            "source_path": str(source.resolve()),
            "library": source.name,
        }
        if include_definition:
            item["definition"] = f".Symbol\n{body}.EndSymbol"
        entries.append(item)
    return entries


def _ordered_installed_sxslb(symbol_lib_dir: Path) -> list[Path]:
    if not symbol_lib_dir.is_dir():
        return []
    all_libs = {p.name.casefold(): p for p in symbol_lib_dir.glob("*.sxslb") if p.is_file()}
    ordered: list[Path] = []
    seen: set[str] = set()
    for name in PREFERRED_LIBRARY_ORDER:
        key = name.casefold()
        if key in all_libs:
            ordered.append(all_libs[key])
            seen.add(key)
    for key in sorted(all_libs):
        if key not in seen:
            ordered.append(all_libs[key])
    return ordered


def _resolve_symbol_lib_dir(install: str | Path | None = None) -> tuple[Path | None, dict[str, Any] | None]:
    active = resolve_runtime(install=install)
    sym_dir = Path(active["symbol_library"]) if active.get("symbol_library") else None
    if sym_dir and sym_dir.is_dir():
        return sym_dir, active
    return None, active


def load_symbol_definition(
    symbol_name: str,
    *,
    symbol_sources: Sequence[str | Path] | None = None,
    install: str | Path | None = None,
    case_sensitive: bool = False,
) -> dict[str, Any] | None:
    """Resolve one `.Symbol` block from explicit sources, repo device-reference, or installed 8.40 `.sxslb`."""
    candidates: list[Path] = []
    if symbol_sources:
        for src in symbol_sources:
            p = Path(src)
            if p.is_dir():
                candidates.extend(_ordered_installed_sxslb(p))
            elif p.is_file():
                candidates.append(p)
    if DEFAULT_REFERENCE_SCHEMATIC.is_file():
        candidates.append(DEFAULT_REFERENCE_SCHEMATIC)
    sym_dir, _ = _resolve_symbol_lib_dir(install=install)
    if sym_dir is not None:
        candidates.extend(_ordered_installed_sxslb(sym_dir))

    seen_paths: set[str] = set()
    target = symbol_name if case_sensitive else symbol_name.casefold()
    for path in candidates:
        key = str(path.resolve()).casefold()
        if key in seen_paths or not path.is_file():
            continue
        seen_paths.add(key)
        # Fast pre-filter before full regex parse for large .sxslb files
        raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
        haystack = raw_text if case_sensitive else raw_text.casefold()
        if f'name="{target}"' not in haystack:
            continue
        for entry in parse_symbol_library(path, include_definition=True):
            ename = entry["name"] if case_sensitive else entry["name"].casefold()
            if ename == target:
                return entry
    return None


def expand_bilingual_query(query: str) -> list[str]:
    """Expand Chinese/English power-electronics query terms into normalized search tokens."""
    cleaned = query.strip()
    if not cleaned:
        raise ValidationError("Device search query must not be empty")
    q_low = cleaned.casefold()
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        t = tok.strip().casefold()
        if t and t not in seen:
            seen.add(t)
            tokens.append(t)

    for word in re.split(r"[\s,;/、，；]+", cleaned):
        _add(word)
    for phrase, translations in BILINGUAL_ALIASES.items():
        p_low = phrase.casefold()
        if p_low in q_low:
            for item in translations:
                _add(item)
    return tokens


def _score_text(query_low: str, expanded_tokens: Sequence[str], fields: Sequence[str]) -> int:
    joined = " ".join(f for f in fields if f).casefold()
    score = 0
    for tok in expanded_tokens:
        if tok in joined:
            score += max(2, len(tok) * 2)
    for field in fields:
        f_low = field.casefold().strip()
        if len(f_low) >= 2 and f_low in query_low:
            score += len(f_low) * 3
    if fields and fields[0].casefold() == query_low:
        score += 50
    return score


def find_devices(
    query: str,
    *,
    install: str | Path | None = None,
    reference_index: str | Path | None = None,
    official: bool = False,
    include_official: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """Bilingual device search: checks `assets/device-reference/` first, then installed 8.40 `.sxslb`."""
    expanded = expand_bilingual_query(query)
    q_low = query.strip().casefold()
    ref_path = Path(reference_index) if reference_index else DEFAULT_REFERENCE_INDEX

    ref_matches: list[dict[str, Any]] = []
    ref_symbols_by_name: dict[str, dict[str, Any]] = {}
    if ref_path.is_file():
        index_data = json.loads(ref_path.read_text(encoding="utf-8-sig"))
        ref_schem = ref_path.parent / index_data.get("schematic", "devices.sxsch")
        if ref_schem.is_file():
            for entry in parse_symbol_library(ref_schem, include_definition=True):
                ref_symbols_by_name[entry["name"].casefold()] = entry
        for dev in index_data.get("devices", []):
            fields = [
                dev.get("name", ""),
                dev.get("chinese_name", ""),
                dev.get("description", ""),
                *dev.get("aliases", []),
            ]
            score = _score_text(q_low, expanded, fields)
            if score > 0:
                sym = ref_symbols_by_name.get(dev["name"].casefold())
                ref_matches.append(
                    {
                        **dev,
                        "score": score,
                        "source": "device-reference",
                        "properties": sym["properties"] if sym else [],
                        "definition": sym["definition"] if sym else None,
                    }
                )
        ref_matches.sort(key=lambda item: (-item["score"], item.get("id", item["name"])))

    if ref_matches and not official and not include_official:
        return {
            "query": query,
            "expanded_terms": expanded,
            "source": "device-reference",
            "reference_index": str(ref_path.resolve()),
            "match_count": len(ref_matches),
            "matches": ref_matches[:limit],
            "next_step": "Verify pin order and properties; pass official=True to search all installed 8.40 .sxslb libraries.",
        }

    # Search installed 8.40 .sxslb libraries
    sym_dir, active = _resolve_symbol_lib_dir(install=install)
    official_matches: list[dict[str, Any]] = []
    if sym_dir is not None:
        # Also include reference symbol names matched by query as search targets
        extra_tokens = list(expanded)
        for m in ref_matches[:5]:
            n = m["name"].casefold()
            if n not in extra_tokens:
                extra_tokens.append(n)
        for lib_path in _ordered_installed_sxslb(sym_dir):
            featured_label = FEATURED_840_LIBRARIES.get(lib_path.name)
            for sym in parse_symbol_library(lib_path, include_definition=False):
                score = _score_text(
                    q_low,
                    extra_tokens,
                    [sym["name"], sym["description"], sym["catalog"], lib_path.stem],
                )
                if score > 0:
                    if featured_label:
                        score += 6
                    official_matches.append(
                        {
                            "name": sym["name"],
                            "description": sym["description"],
                            "catalog": sym["catalog"],
                            "library": lib_path.name,
                            "library_path": str(lib_path.resolve()),
                            "featured_840_group": featured_label,
                            "pins": sym["pins"],
                            "score": score,
                            "source": "installed-840-sxslb",
                        }
                    )
        official_matches.sort(
            key=lambda item: (
                -item["score"],
                0 if item["featured_840_group"] else 1,
                item["library"],
                item["name"],
            )
        )
        # Hydrate definitions & properties for top returned hits only
        top_official = official_matches[:limit]
        by_lib: dict[str, set[str]] = {}
        for item in top_official:
            by_lib.setdefault(item["library_path"], set()).add(item["name"])
        hydrated: dict[tuple[str, str], dict[str, Any]] = {}
        for lib_str, names in by_lib.items():
            for entry in parse_symbol_library(lib_str, include_definition=True):
                if entry["name"] in names:
                    hydrated[(lib_str, entry["name"])] = entry
        for item in top_official:
            full = hydrated.get((item["library_path"], item["name"]))
            if full:
                item["properties"] = full["properties"]
                item["definition"] = full["definition"]
    else:
        top_official = []

    combined = (ref_matches + top_official) if include_official else top_official
    return {
        "query": query,
        "expanded_terms": expanded,
        "source": "combined" if include_official else "installed-840-sxslb",
        "install_root": active.get("install_root") if active else None,
        "symbol_library_dir": str(sym_dir) if sym_dir else None,
        "match_count": len(ref_matches) + len(official_matches) if include_official else len(official_matches),
        "matches": combined[:limit],
        "reference_matches_count": len(ref_matches),
        "featured_libraries_checked": sorted(FEATURED_840_LIBRARIES.keys()),
    }


def _parse_subckt_header(header_text: str) -> tuple[str, list[str], dict[str, str], dict[str, str]]:
    """Parse a joined `.SUBCKT name port1 port2 ... [vars: ...] [params: ...]` header."""
    # Remove line continuation markers (+ at line starts)
    joined = re.sub(r"\r?\n\+", " ", header_text)
    joined = re.sub(r"\s+", " ", joined).strip()
    # Split off vars: and params: sections case-insensitively
    section_re = re.compile(r"\b(vars:|params:)", re.IGNORECASE)
    parts = section_re.split(joined)
    head_tokens = parts[0].strip().split()
    if not head_tokens:
        return "", [], {}, {}
    name = head_tokens[0]
    ports: list[str] = []
    vars_dict: dict[str, str] = {}
    params_dict: dict[str, str] = {}

    # Any inline key=val before vars:/params: goes into params_dict
    for tok in head_tokens[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            params_dict[k] = v
        else:
            ports.append(tok)

    idx = 1
    while idx + 1 < len(parts):
        label = parts[idx].lower()
        body = parts[idx + 1]
        target = vars_dict if label == "vars:" else params_dict
        for m in _KEYVAL_RE.finditer(body):
            target[m.group(1)] = m.group(2)
        idx += 2
    return name, ports, vars_dict, params_dict


def _extract_body_annotations(text: str, start_pos: int) -> tuple[dict[str, str], dict[str, str]]:
    """Extract only interface metadata (.NODE_MAP and *#ASSOC) right after .subckt without copying model body."""
    end_match = re.search(r"(?im)^\.ends\b", text[start_pos:])
    slice_end = start_pos + end_match.start() if end_match else min(len(text), start_pos + 4000)
    snippet = text[start_pos:slice_end]
    node_map: dict[str, str] = {}
    assoc: dict[str, str] = {}
    for line in snippet.splitlines()[:60]:
        s = line.strip()
        if not s:
            continue
        if s.upper().startswith(".NODE_MAP"):
            toks = s.split()
            if len(toks) >= 3:
                node_map[toks[1]] = toks[2]
        elif s.startswith("*#ASSOC"):
            assoc.update(parse_attr_line(s[len("*#ASSOC") :]))
    return node_map, assoc


def lookup_model_interface(
    model_name: str,
    *,
    install: str | Path | None = None,
    models_dir: str | Path | None = None,
    exact: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """Scan installed `support/models/*.lb` for `.subckt` port list & `vars:`/`params:` declarations.

    Strictly extracts interface signatures only — never copies or exposes vendor circuit bodies.
    """
    query = model_name.strip()
    if not query:
        raise ValidationError("model_name must not be empty")
    if models_dir is not None:
        mdir = Path(models_dir)
        active = None
    else:
        active = resolve_runtime(install=install)
        mdir = Path(active["models"]) if active.get("models") else Path("__missing__")

    if not mdir.is_dir():
        return {
            "ok": False,
            "query": query,
            "models_dir": str(mdir),
            "matches": [],
            "match_count": 0,
            "error": "Installed SIMPLIS models directory not found",
        }

    q_low = query.casefold()
    matches: list[dict[str, Any]] = []
    lb_files = sorted(mdir.glob("*.lb"))
    for lb_path in lb_files:
        try:
            text = lb_path.read_text(encoding="latin-1", errors="replace")
        except OSError:
            continue
        if q_low not in text.casefold():
            continue
        for m in _SUBCKT_RE.finditer(text):
            raw_sig = m.group(1) + m.group(2)
            name, ports, vars_dict, params_dict = _parse_subckt_header(raw_sig)
            if not name:
                continue
            n_low = name.casefold()
            if exact and n_low != q_low:
                continue
            if not exact and q_low not in n_low:
                continue
            line_no = text.count("\n", 0, m.start()) + 1
            node_map, assoc = _extract_body_annotations(text, m.end())
            matches.append(
                {
                    "model_name": name,
                    "library_file": lb_path.name,
                    "library_path": str(lb_path.resolve()),
                    "line_number": line_no,
                    "port_count": len(ports),
                    "ports": ports,
                    "vars": vars_dict,
                    "params": params_dict,
                    "node_map": node_map,
                    "assoc": assoc,
                    "exact_match": n_low == q_low,
                }
            )
    matches.sort(
        key=lambda item: (
            0 if item["exact_match"] else 1,
            0 if item["library_file"].casefold().startswith("simplis") else 1,
            0 if item["vars"] else 1,
            len(item["model_name"]),
            item["library_file"],
            item["name"] if "name" in item else item["model_name"],
        )
    )
    return {
        "ok": True,
        "query": query,
        "models_dir": str(mdir.resolve()),
        "libraries_scanned": len(lb_files),
        "match_count": len(matches),
        "matches": matches[:limit],
        "note": "Interface metadata only (.subckt ports, vars:, params:, .NODE_MAP); vendor model bodies are not copied.",
    }


def locate_resources(query: str = "", *, install: str | Path | None = None) -> dict[str, Any]:
    """Locate installed SIMetrix/SIMPLIS 8.40 docs, examples, symbollibs, and models."""
    active = resolve_runtime(install=install)
    root = Path(active["install_root"])
    support = root / "support"
    terms = [t.casefold() for t in query.split() if t.strip()]
    docs_and_examples: list[str] = []
    for folder in (support / "docs", support / "examples", support / "html"):
        if folder.is_dir():
            for p in folder.rglob("*"):
                if p.is_file() and (not terms or any(t in p.name.casefold() for t in terms)):
                    docs_and_examples.append(str(p))
    return {
        "install_root": str(root),
        "ready": active["ready"],
        "version": active["version"],
        "symbol_libraries": str(support / "symbollibs"),
        "models": str(support / "models"),
        "key_libraries": active.get("key_libraries", {}),
        "documents_and_examples": docs_and_examples[:60],
        "match_count": len(docs_and_examples),
    }


def library_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
