"""Unified pure-stdlib CLI for SIMPLIS Automation v4."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

from .errors import SimplisError
from .units import parse_quantity


def _q(val: str | None) -> float | None:
    if val is None:
        return None
    return parse_quantity(val).value


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _parse_kv(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got: {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _parse_group_vectors(items: list[str] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"Expected GROUP=VEC1,VEC2, got: {item!r}")
        group, vecs = item.split("=", 1)
        names = [v.strip() for v in vecs.split(",") if v.strip()]
        if not group.strip() or not names:
            raise ValueError(f"Invalid --group-vectors entry: {item!r}")
        out.setdefault(group.strip(), []).extend(names)
    return out


def _cmd_doctor(args: argparse.Namespace) -> int:
    from .runtime import format_runtime, resolve_runtime

    runtime = resolve_runtime(
        simetrix_exe=args.simetrix_exe,
        symbol_library_dir=args.symbol_lib_dir,
        config_path=args.runtime_config,
        install=args.install,
    )
    if args.format == "text":
        print(format_runtime(runtime))
    else:
        _emit(runtime)
    return 0 if runtime["ready"] else 1


def _cmd_find(args: argparse.Namespace) -> int:
    from .device_lookup import find_devices

    result = find_devices(
        args.query,
        install=args.install,
        reference_index=args.reference,
        official=args.official,
        limit=args.limit,
    )
    _emit(result)
    return 0


def _cmd_symbols(args: argparse.Namespace) -> int:
    from .device_lookup import library_sha256, parse_symbol_library

    lib = Path(args.library)
    entries = parse_symbol_library(lib, include_definition=bool(args.name))
    if args.name:
        matched = [e for e in entries if e["name"] == args.name]
        if len(matched) != 1:
            raise ValueError(f"Expected one symbol {args.name!r}; found {len(matched)} in {lib.name}")
        out = matched
    else:
        q = (args.query or "").casefold()
        out = [
            {"name": e["name"], "description": e.get("description", "")}
            for e in entries
            if q in (e["name"] + " " + e.get("description", "")).casefold()
        ]
    _emit({"library": str(lib.resolve()), "sha256": library_sha256(lib), "symbols": out})
    return 0


def _cmd_model_info(args: argparse.Namespace) -> int:
    from .device_lookup import lookup_model_interface

    result = lookup_model_interface(
        args.model_name,
        install=args.install,
        models_dir=args.models_dir,
        exact=args.exact,
        limit=args.limit,
    )
    _emit(result)
    return 0


def _cmd_locate(args: argparse.Namespace) -> int:
    from .device_lookup import locate_resources

    _emit(locate_resources(args.query, install=args.install))
    return 0


def _cmd_design(args: argparse.Namespace) -> int:
    from .design_calc import (
        generate_verification_matrix,
        size_boost,
        size_buck,
        size_buck_boost,
        size_flyback,
        size_llc,
        synthesize_compensator,
    )

    topo = args.topology
    if topo == "buck":
        res = size_buck(
            _q(args.vin),
            _q(args.vout),
            _q(args.iout),
            _q(args.fsw),
            ripple_i_ratio=args.ripple_i,
            dv_ripple_max=_q(args.dv_ripple),
            di_step=_q(args.di_step),
            dv_step_max=_q(args.dv_step),
            n_phases=args.n_phases,
            esr_ohm=_q(args.esr),
        )
    elif topo == "boost":
        res = size_boost(
            _q(args.vin),
            _q(args.vout),
            _q(args.iout),
            _q(args.fsw),
            ripple_i_ratio=args.ripple_i,
            dv_ripple_max=_q(args.dv_ripple),
            n_phases=args.n_phases,
            esr_ohm=_q(args.esr),
        )
    elif topo == "buck-boost":
        res = size_buck_boost(
            _q(args.vin),
            _q(args.vout),
            _q(args.iout),
            _q(args.fsw),
            ripple_i_ratio=args.ripple_i,
            dv_ripple_max=_q(args.dv_ripple),
            mode=args.mode,
            esr_ohm=_q(args.esr),
        )
    elif topo == "flyback":
        res = size_flyback(
            _q(args.vin_min),
            _q(args.vin_max),
            _q(args.vout),
            _q(args.iout),
            _q(args.fsw),
            d_max=args.d_max,
            ripple_ratio=args.ripple_i,
            dv_ripple_max=_q(args.dv_ripple),
        )
    elif topo == "llc":
        res = size_llc(
            _q(args.vin_nom),
            _q(args.vin_min),
            _q(args.vin_max),
            _q(args.vout),
            _q(args.iout),
            _q(args.fr),
            ln_ratio=args.ln,
            qe=args.qe,
        )
    else:
        raise ValueError(f"Unsupported topology: {topo}")

    if getattr(args, "comp_fc", None):
        res["compensator"] = synthesize_compensator(
            res,
            fc_hz=_q(args.comp_fc),
            pm_target_deg=args.pm_target,
            comp_type=args.comp_type,
            fs_hz=_q(args.fsw) if hasattr(args, "fsw") and args.fsw else None,
            delay_s=_q(args.delay) or 0.0,
        )
    if getattr(args, "matrix", False):
        res["verification_matrix"] = generate_verification_matrix(res)
    _emit(res)
    return 0


def _cmd_schem(args: argparse.Namespace) -> int:
    from .layout_engine import lint_schematic, list_motifs
    from .schematic_dom import (
        attach_module,
        build_netgraph,
        diff_netgraphs,
        insert_series,
        insert_shunt,
        inspect_schematic,
        parse_schematic,
        patch_parameters,
    )

    sub = args.schem_cmd
    if sub == "preview":
        from .preview import preview

        result = preview(args.file, args.out_dir, after=args.after, live=args.live, install=args.install)
        _emit(result)
        return 0 if result["ok"] else 1
    if sub == "inspect":
        _emit(inspect_schematic(args.file))
        return 0
    if sub == "lint":
        res = lint_schematic(args.file)
        _emit(res)
        return 0 if res["ok"] else 1
    if sub == "motifs":
        _emit({"motifs": list_motifs()})
        return 0
    if sub == "patch-params":
        res = patch_parameters(args.file, _parse_kv(args.set), out_path=args.out)
        _emit(res)
        return 0
    if sub == "insert-series":
        res = insert_series(
            args.file,
            ref=args.ref,
            pin=args.pin,
            device_name=args.device,
            new_ref=args.new_ref,
            props=_parse_kv(args.prop) or None,
            out_path=args.out,
            install=args.install,
        )
        _emit(res)
        return 0
    if sub == "insert-shunt":
        res = insert_shunt(
            args.file,
            net_or_anchor=args.net,
            device_name=args.device,
            new_ref=args.new_ref,
            props=_parse_kv(args.prop) or None,
            add_ground=not args.no_ground,
            out_path=args.out,
            install=args.install,
        )
        _emit(res)
        return 0
    if sub == "attach-module":
        bindings = _parse_kv(args.bind)
        res = attach_module(
            args.file,
            module_path=args.module,
            ref=args.ref,
            module_name=args.module_name or Path(args.module).stem,
            net_bindings=bindings,
            region=args.region,
            out_path=args.out,
            install=args.install,
        )
        _emit(res)
        return 0
    if sub == "diff-net":
        before = build_netgraph(parse_schematic(args.before))
        after = build_netgraph(parse_schematic(args.after))
        allowed = [s.strip() for s in args.allow.split(",") if s.strip()] if args.allow else None
        res = diff_netgraphs(before, after, allowed_modified_nets=allowed)
        _emit(res)
        return 0 if res["intact"] else 1
    raise ValueError(f"Unknown schem command: {sub}")


def _cmd_run(args: argparse.Namespace) -> int:
    from .deck_runner import run_deck

    env_data = json.loads(Path(args.environment).read_text(encoding="utf-8")) if args.environment else None
    res = run_deck(
        args.deck,
        args.out_dir,
        exe=args.exe,
        project_root=args.project_root,
        timeout=args.timeout,
        kind=args.kind,
        environment=env_data,
        max_raw_mb=args.max_raw_mb,
    )
    _emit(res)
    return 0 if res.get("completed") else 1


def _cmd_batch(args: argparse.Namespace) -> int:
    from .deck_runner import run_batch

    specs = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    if isinstance(specs, dict) and "cases" in specs:
        specs = specs["cases"]
    res = run_batch(
        specs,
        args.out_dir,
        workers=args.workers,
        exe=args.exe,
        project_root=args.project_root,
        timeout=args.timeout,
        max_raw_mb=args.max_raw_mb,
    )
    _emit(res)
    return 0 if res.get("all_completed") else 1


def _cmd_acot(args: argparse.Namespace) -> int:
    from .acot import run_acot

    result = run_acot(args.out_dir, live=args.live, negative_control=args.negative_control, install=args.install)
    _emit(result)
    return 0 if result["ok"] else 1


def _cmd_native(args: argparse.Namespace) -> int:
    from .native_runner import run_native
    from .runtime import resolve_runtime

    rt = resolve_runtime(
        simetrix_exe=args.simetrix_exe,
        symbol_library_dir=args.symbol_lib_dir,
        config_path=args.runtime_config,
        install=args.install,
        project_dir=Path(args.schematic).resolve().parent,
    )
    gv = _parse_group_vectors(args.group_vectors) if args.group_vectors else None
    overrides = _parse_kv(args.set) if args.set else None
    res = run_native(
        args.schematic,
        args.out_dir,
        runtime=rt,
        group_vectors=gv,
        vectors=args.vector,
        group=args.group,
        skip_show_export=args.skip_show_export,
        param_overrides=overrides,
        project_root=args.project_root,
        kind=args.kind,
        timeout=args.timeout,
        max_raw_mb=args.max_raw_mb,
    )
    _emit(res)
    return 0 if res.get("completed") else 1


def _cmd_measure(args: argparse.Namespace) -> int:
    from .measurements import measure_t2
    from .run_storage import register_metrics

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8")) if args.spec else {}
    cols = args.col or spec.get("columns")
    start = _q(args.start) if args.start is not None else spec.get("start")
    end = _q(args.end) if args.end is not None else spec.get("end")
    res = measure_t2(
        args.file,
        columns=cols,
        start=start,
        end=end,
        switch_col=args.switch_col or spec.get("switch_col"),
        switch_threshold=_q(args.switch_th) if args.switch_th is not None else spec.get("switch_threshold"),
        switch_hysteresis=_q(args.switch_hyst) if args.switch_hyst is not None else spec.get("switch_hysteresis", 0.0),
        step_spec=spec.get("step_spec"),
        efficiency_spec=spec.get("efficiency_spec"),
    )
    if args.save_run:
        run_dir = Path(args.save_run).resolve()
        metrics_path = run_dir / "metrics.json"
        metrics = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.exists() else {}
        metrics.setdefault("measurements", []).append(res)
        register_metrics(run_dir, metrics)
    _emit(res)
    return 0


def _cmd_bode(args: argparse.Namespace) -> int:
    from .measurements import analyze_bode, bode_summary

    source: Any = (args.file, args.den_file) if args.den_file else args.file
    zrange = (_q(args.zout_fmin), _q(args.zout_fmax)) if (args.zout_fmin and args.zout_fmax) else None
    res = analyze_bode(
        source,
        num=args.num,
        den=args.den,
        negate=args.negate,
        zout_freq_range=zrange,
    )
    _emit(bode_summary(res) if args.summary else res)
    return 0


def _cmd_fra(args: argparse.Namespace) -> int:
    from .measurements import analyze_fra

    freqs = [_q(f.strip()) for f in args.freqs.split(",") if f.strip()]
    res = analyze_fra(
        args.file,
        input_col=args.input_col,
        output_col=args.output_col,
        freqs_hz=freqs,
        start=_q(args.start),
        end=_q(args.end),
        negate=args.negate,
    )
    _emit(res)
    return 0


def _cmd_diagnose(args: argparse.Namespace) -> int:
    from .diagnostics import diagnose_run

    _emit(diagnose_run(args.run_dir))
    return 0


def _cmd_storage(args: argparse.Namespace) -> int:
    from .run_storage import cleanup, compress_run, protect, raw_retention

    sub = args.storage_cmd
    if sub == "protect":
        _emit(protect(Path(args.run).resolve(), args.reason))
    elif sub == "raw-retention":
        _emit(raw_retention(Path(args.run), args.file, discard=args.discard, reason=args.reason))
    elif sub == "cleanup":
        reports = [cleanup(Path(r), apply=args.apply) for r in args.runs]
        _emit({"runs": reports, "reclaimable_bytes": sum(r["reclaimable_bytes"] for r in reports)})
    elif sub == "compress":
        reports = [compress_run(Path(r), apply=args.apply, level=args.level) for r in args.runs]
        _emit({"runs": reports})
    else:
        raise ValueError(f"Unknown storage command: {sub}")
    return 0


def _cmd_verilog(args: argparse.Namespace) -> int:
    from .verilog_bridge import check_verilog_syntax

    if args.verilog_cmd == "check":
        res = check_verilog_syntax(args.file, install=args.install, standard=args.standard)
        _emit(res)
        return 0 if res.get("ok") else 1
    raise ValueError(f"Unknown verilog command: {args.verilog_cmd}")


def _cmd_digital(args: argparse.Namespace) -> int:
    from .verilog_bridge import (
        DigitalControllerSpec,
        generate_dtf_subcircuit,
        generate_system_designer_recipe,
        generate_verilog_module,
        generate_verilog_tb,
        to_transfer_function_z,
    )

    if args.digital_cmd == "generate":
        spec = DigitalControllerSpec.load(args.spec)
        out_dir = Path(args.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        v_path = out_dir / f"{spec.name}.v"
        tb_path = out_dir / f"{spec.name}_tb.v"
        dtf_path = out_dir / f"{spec.name}_dtf.ckt"
        sd_path = out_dir / f"{spec.name}_system_designer.json"
        tf_path = out_dir / f"{spec.name}_tf_z.json"

        v_path.write_text(generate_verilog_module(spec), encoding="utf-8")
        tb_path.write_text(generate_verilog_tb(spec), encoding="utf-8")
        dtf = generate_dtf_subcircuit(spec)
        dtf_text = dtf["subckt_text"] + "\n\n" + dtf["ckt_snippet"] + "\n"
        dtf_path.write_text(dtf_text, encoding="utf-8")
        sd = generate_system_designer_recipe(spec)
        sd_path.write_text(json.dumps(sd, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tf_z = to_transfer_function_z(spec)
        tf_path.write_text(json.dumps(tf_z.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        _emit({
            "ok": True,
            "out_dir": str(out_dir),
            "files": {
                "verilog": str(v_path),
                "verilog_tb": str(tb_path),
                "dtf_subcircuit": str(dtf_path),
                "system_designer_recipe": str(sd_path),
                "transfer_function_z": str(tf_path),
            },
            "dtf_summary": {k: v for k, v in dtf.items() if k not in {"subckt_text", "ckt_snippet"}},
        })
        return 0
    raise ValueError(f"Unknown digital command: {args.digital_cmd}")


def _cmd_stability(args: argparse.Namespace) -> int:
    from .stability import bode_eval, closed_loop_z, compare_stability_tracks, lco_criterion, zoh_buck_plant_z
    from .verilog_bridge import DigitalControllerSpec, to_transfer_function_z

    sub = args.stab_cmd
    if sub == "lco":
        res = lco_criterion(
            _q(args.vout),
            _q(args.vin),
            args.adc_bits,
            _q(args.adc_vref),
            args.dpwm_bits,
            eff_gain=args.eff_gain,
        )
        _emit(res)
        return 0
    if sub == "z-bode":
        spec = DigitalControllerSpec.load(args.spec)
        ctrl_z = to_transfer_function_z(spec)
        plant_cfg = json.loads(Path(args.plant).read_text(encoding="utf-8"))
        plant_z = zoh_buck_plant_z(
            vin=float(plant_cfg["vin"]),
            l_h=float(plant_cfg["l_h"]),
            c_f=float(plant_cfg["c_f"]),
            esr_ohm=float(plant_cfg.get("esr_ohm", 0.0)),
            r_load=float(plant_cfg["r_load"]),
            ts=1.0 / spec.fs_hz,
            delay_s=float(plant_cfg.get("delay_s", 0.0)),
        )
        cl = closed_loop_z(plant_z, ctrl_z)
        fmin = _q(args.fmin) or 100.0
        fmax = _q(args.fmax) or (spec.fs_hz * 0.49)
        npts = args.points
        freqs = [fmin * (fmax / fmin) ** (i / max(1, npts - 1)) for i in range(npts)]
        loop_bode = bode_eval(plant_z * ctrl_z, freqs)
        _emit({"closed_loop": cl, "loop_bode": loop_bode})
        return 0
    if sub == "compare":
        theory = json.loads(Path(args.theory).read_text(encoding="utf-8"))
        pop_ac = json.loads(Path(args.pop_ac).read_text(encoding="utf-8")) if args.pop_ac else None
        fra = json.loads(Path(args.fra).read_text(encoding="utf-8")) if args.fra else None
        _emit(compare_stability_tracks(theory, pop_ac=pop_ac, fra=fra))
        return 0
    raise ValueError(f"Unknown stability command: {sub}")


def _add_runtime_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--install", help="SIMetrix/SIMPLIS 8.40 installation root or executable")
    p.add_argument("--simetrix-exe", help="Explicit SIMetrix.exe path")
    p.add_argument("--symbol-lib-dir", help="Explicit support/symbollibs directory")
    p.add_argument("--runtime-config", help="Runtime JSON config path")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="simplis",
        description="SIMPLIS Automation v4 — Power Electronics Architect & Native 8.40 EDA Platform",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p = sub.add_parser("doctor", help="Static 8.40 runtime & digital/Verilog capability check")
    _add_runtime_opts(p)
    p.add_argument("--format", choices=("json", "text"), default="json")
    p.set_defaults(handler=_cmd_doctor)

    # find / symbols / model-info / locate
    p = sub.add_parser("find", help="Bilingual device lookup (user reference + 8.40 official libraries)")
    p.add_argument("query")
    p.add_argument("--install")
    p.add_argument("--reference")
    p.add_argument("--official", action="store_true")
    p.add_argument("--limit", type=int, default=15)
    p.set_defaults(handler=_cmd_find)

    p = sub.add_parser("symbols", help="Inspect symbols in one .sxslb library statically")
    p.add_argument("--library", required=True)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--query", default="")
    g.add_argument("--name")
    p.set_defaults(handler=_cmd_symbols)

    p = sub.add_parser("model-info", help="Inspect installed 8.40 .lb subcircuit/parameterized model interface")
    p.add_argument("model_name")
    p.add_argument("--install")
    p.add_argument("--models-dir")
    p.add_argument("--exact", action="store_true")
    p.add_argument("--limit", type=int, default=15)
    p.set_defaults(handler=_cmd_model_info)

    p = sub.add_parser("locate", help="Locate installed 8.40 manuals, libraries, and examples")
    p.add_argument("--install")
    p.add_argument("--query", default="")
    p.set_defaults(handler=_cmd_locate)

    # design
    p = sub.add_parser("design", help="First-principles power-electronics analytical sizing & compensator synthesis")
    dsub = p.add_subparsers(dest="topology", required=True)
    for name in ("buck", "boost", "buck-boost"):
        dp = dsub.add_parser(name)
        dp.add_argument("--vin", required=True)
        dp.add_argument("--vout", required=True)
        dp.add_argument("--iout", required=True)
        dp.add_argument("--fsw", required=True)
        dp.add_argument("--ripple-i", type=float, default=0.3)
        dp.add_argument("--dv-ripple")
        dp.add_argument("--esr")
        if name == "buck":
            dp.add_argument("--di-step")
            dp.add_argument("--dv-step")
        if name in ("buck", "boost"):
            dp.add_argument("--n-phases", type=int, default=1)
        if name == "buck-boost":
            dp.add_argument("--mode", choices=("four_switch", "inverting"), default="four_switch")
        dp.add_argument("--comp-fc", help="Synthesize compensator for target crossover frequency")
        dp.add_argument("--pm-target", type=float, default=60.0)
        dp.add_argument("--comp-type", choices=("type2", "type3", "ota_type2", "digital_pid"), default="type3")
        dp.add_argument("--delay", help="Total loop delay (e.g. 2u)")
        dp.add_argument("--matrix", action="store_true", help="Include verification corner matrix")
        dp.set_defaults(handler=_cmd_design)

    dp = dsub.add_parser("flyback")
    dp.add_argument("--vin-min", required=True)
    dp.add_argument("--vin-max", required=True)
    dp.add_argument("--vout", required=True)
    dp.add_argument("--iout", required=True)
    dp.add_argument("--fsw", required=True)
    dp.add_argument("--d-max", type=float, default=0.45)
    dp.add_argument("--ripple-i", type=float, default=0.4)
    dp.add_argument("--dv-ripple")
    dp.add_argument("--matrix", action="store_true")
    dp.set_defaults(handler=_cmd_design)

    dp = dsub.add_parser("llc")
    dp.add_argument("--vin-nom", required=True)
    dp.add_argument("--vin-min", required=True)
    dp.add_argument("--vin-max", required=True)
    dp.add_argument("--vout", required=True)
    dp.add_argument("--iout", required=True)
    dp.add_argument("--fr", required=True)
    dp.add_argument("--ln", type=float, default=5.0)
    dp.add_argument("--qe", type=float, default=0.4)
    dp.add_argument("--matrix", action="store_true")
    dp.set_defaults(handler=_cmd_design)

    # schem
    p = sub.add_parser("schem", help="Lossless native .sxsch/.sxcmp DOM inspection, patching, and aesthetic linting")
    ssub = p.add_subparsers(dest="schem_cmd", required=True)
    sp = ssub.add_parser("inspect")
    sp.add_argument("file")
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("preview", help="Stage native PNG script for review; --live launches 8.40")
    sp.add_argument("file")
    sp.add_argument("--after", help="Optional edited .sxsch for a second PNG in the same session")
    sp.add_argument("--out-dir", required=True)
    sp.add_argument("--live", action="store_true", help="Use an isolated SIMetrix process on staged copies")
    sp.add_argument("--install")
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("lint")
    sp.add_argument("file")
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("motifs")
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("patch-params")
    sp.add_argument("file")
    sp.add_argument("--set", action="append", required=True, help="REF[.PROP]=VALUE or XMOD.REF[.PROP]=VALUE")
    sp.add_argument("--out", required=True)
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("insert-series")
    sp.add_argument("file")
    sp.add_argument("--ref", required=True)
    sp.add_argument("--pin", required=True)
    sp.add_argument("--device", required=True)
    sp.add_argument("--new-ref", required=True)
    sp.add_argument("--prop", action="append")
    sp.add_argument("--install")
    sp.add_argument("--out", required=True)
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("insert-shunt")
    sp.add_argument("file")
    sp.add_argument("--net", required=True)
    sp.add_argument("--device", required=True)
    sp.add_argument("--new-ref", required=True)
    sp.add_argument("--prop", action="append")
    sp.add_argument("--no-ground", action="store_true")
    sp.add_argument("--install")
    sp.add_argument("--out", required=True)
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("attach-module")
    sp.add_argument("file")
    sp.add_argument("--module", required=True)
    sp.add_argument("--ref", required=True)
    sp.add_argument("--module-name")
    sp.add_argument("--bind", action="append", required=True, help="PORT=NET")
    sp.add_argument("--region", choices=("right", "bottom", "top", "left"), default="right")
    sp.add_argument("--install")
    sp.add_argument("--out", required=True)
    sp.set_defaults(handler=_cmd_schem)

    sp = ssub.add_parser("diff-net")
    sp.add_argument("before")
    sp.add_argument("after")
    sp.add_argument("--allow", help="Comma-separated net names expected to change")
    sp.set_defaults(handler=_cmd_schem)

    p = sub.add_parser("acot", help="Repository Buck: archived parser replay OR opt-in 8.40 POP+AC")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="Read the old .f2 fixture; no GUI or solver")
    mode.add_argument("--live", action="store_true", help="Launch SIMetrix 8.40 on a staged copy")
    p.add_argument("--out-dir", required=True, help="New or empty directory for acceptance.json and evidence")
    p.add_argument("--install", help="Live only: 8.40 installation root or executable")
    p.add_argument("--negative-control", action="store_true",
                   help="Live only: first expect 5020/5039 on a separate 50 V trigger copy")
    p.set_defaults(handler=_cmd_acot)

    # run / batch / native
    p = sub.add_parser("run", help="Run standalone SIMPLIS deck with relative dependency staging and budget guard")
    p.add_argument("deck")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--exe")
    p.add_argument("--project-root")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--kind", choices=("temporary", "candidate", "final"), default="candidate")
    p.add_argument("--environment")
    p.add_argument("--max-raw-mb", type=float)
    p.set_defaults(handler=_cmd_run)

    p = sub.add_parser("batch", help="Run concurrent standalone SIMPLIS deck batch")
    p.add_argument("manifest", help="JSON list of deck paths or case objects")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--exe")
    p.add_argument("--project-root")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--max-raw-mb", type=float)
    p.set_defaults(handler=_cmd_batch)

    p = sub.add_parser("native", help="Run native .sxsch in SIMetrix/SIMPLIS 8.40 with multi-group & param overrides")
    _add_runtime_opts(p)
    p.add_argument("schematic")
    p.add_argument("--out-dir", required=True)
    p.add_argument("--project-root")
    p.add_argument("--group-vectors", action="append", help="GROUP=VEC1,VEC2 (repeatable)")
    p.add_argument("--vector", nargs="+")
    p.add_argument("--group", default="simplis_tran1")
    p.add_argument("--set", action="append", help="Lossless parameter override on staged copy")
    p.add_argument("--skip-show-export", action="store_true")
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--kind", choices=("temporary", "candidate", "final"), default="candidate")
    p.add_argument("--max-raw-mb", type=float)
    p.set_defaults(handler=_cmd_native)

    # measure / bode / fra / diagnose
    p = sub.add_parser("measure", help="Streaming O(1)-memory time-weighted power-electronics measurements (.t2/.gz)")
    p.add_argument("file")
    p.add_argument("--col", action="append")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--switch-col")
    p.add_argument("--switch-th")
    p.add_argument("--switch-hyst")
    p.add_argument("--spec", help="JSON measurement specification")
    p.add_argument("--save-run")
    p.set_defaults(handler=_cmd_measure)

    p = sub.add_parser("bode", help="Bode analysis with global minimum GM across all -180 deg crossings")
    p.add_argument("file")
    p.add_argument("--den-file", help="Optional second complex Show file for denominator")
    p.add_argument("--num")
    p.add_argument("--den")
    p.add_argument("--negate", action=argparse.BooleanOptionalAction, default=False,
                   help="Negate the transfer (CLI default: no); verify the injection polarity")
    p.add_argument("--summary", action="store_true", help="Omit points; show counts and up to 8 contacts per list")
    p.add_argument("--zout-fmin")
    p.add_argument("--zout-fmax")
    p.set_defaults(handler=_cmd_bode)

    p = sub.add_parser("fra", help="Time-domain Lock-In DFT FRA demodulation for RTL Verilog / nonlinear loops")
    p.add_argument("file")
    p.add_argument("--input-col", required=True)
    p.add_argument("--output-col", required=True)
    p.add_argument("--freqs", required=True, help="Comma-separated frequencies (e.g. 1k,3k,10k)")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--negate", action="store_true", default=False)
    p.set_defaults(handler=_cmd_fra)

    p = sub.add_parser("diagnose", help="Structured SIMPLIS/Verilog error & log diagnosis for a run directory")
    p.add_argument("run_dir")
    p.set_defaults(handler=_cmd_diagnose)

    # storage
    p = sub.add_parser("storage", help="Evidence retention, lossless gzip archival, and safe cleanup")
    stsub = p.add_subparsers(dest="storage_cmd", required=True)
    sp = stsub.add_parser("protect")
    sp.add_argument("run")
    sp.add_argument("--reason", required=True)
    sp.set_defaults(handler=_cmd_storage)

    sp = stsub.add_parser("raw-retention")
    sp.add_argument("run")
    sp.add_argument("--file", nargs="+", required=True)
    rg = sp.add_mutually_exclusive_group(required=True)
    rg.add_argument("--discard", action="store_true")
    rg.add_argument("--retain", action="store_true")
    sp.add_argument("--reason", required=True)
    sp.set_defaults(handler=_cmd_storage)

    sp = stsub.add_parser("cleanup")
    sp.add_argument("runs", nargs="+")
    sp.add_argument("--apply", action="store_true")
    sp.set_defaults(handler=_cmd_storage)

    sp = stsub.add_parser("compress")
    sp.add_argument("runs", nargs="+")
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--level", type=int, default=6)
    sp.set_defaults(handler=_cmd_storage)

    # verilog / digital / stability
    p = sub.add_parser("verilog", help="L2 Verilog-HDL static syntax/compile verification (8.40 iverilog)")
    vsub = p.add_subparsers(dest="verilog_cmd", required=True)
    vp = vsub.add_parser("check")
    vp.add_argument("file")
    vp.add_argument("--install")
    vp.add_argument("--standard", default="2001")
    vp.set_defaults(handler=_cmd_verilog)

    p = sub.add_parser("digital", help="Single-source digital controller generation (Verilog + DTF + SystemDesigner + TF_Z)")
    digsub = p.add_subparsers(dest="digital_cmd", required=True)
    dp = digsub.add_parser("generate")
    dp.add_argument("spec", help="DigitalControllerSpec JSON file")
    dp.add_argument("--out-dir", required=True)
    dp.set_defaults(handler=_cmd_digital)

    p = sub.add_parser("stability", help="Z/S-domain closed-loop poles, LCO check, and 3-track comparison")
    st2 = p.add_subparsers(dest="stab_cmd", required=True)
    sp = st2.add_parser("lco")
    sp.add_argument("--vin", required=True)
    sp.add_argument("--vout", required=True)
    sp.add_argument("--adc-bits", type=int, required=True)
    sp.add_argument("--adc-vref", required=True)
    sp.add_argument("--dpwm-bits", type=int, required=True)
    sp.add_argument("--eff-gain", type=float, default=1.0)
    sp.set_defaults(handler=_cmd_stability)

    sp = st2.add_parser("z-bode")
    sp.add_argument("spec", help="DigitalControllerSpec JSON")
    sp.add_argument("--plant", required=True, help="Buck plant JSON (vin, l_h, c_f, esr_ohm, r_load, delay_s)")
    sp.add_argument("--fmin")
    sp.add_argument("--fmax")
    sp.add_argument("--points", type=int, default=120)
    sp.set_defaults(handler=_cmd_stability)

    sp = st2.add_parser("compare")
    sp.add_argument("--theory", required=True)
    sp.add_argument("--pop-ac")
    sp.add_argument("--fra")
    sp.set_defaults(handler=_cmd_stability)

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except SimplisError as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False), file=sys.stderr)
        return exc.exit_code
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
