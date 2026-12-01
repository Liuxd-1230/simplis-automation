from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import stat
import sys
from typing import Any


KINDS = ("temporary", "candidate", "final", "diagnostic")
KEEP_ROLES = {"input", "log", "record", "metrics", "evidence"}
_COMPRESSIBLE_RAW_SUFFIXES = {".t2", ".f2"}
_INPUT_SUFFIXES = {".sxsch", ".sxcmp", ".yaml", ".net", ".deck", ".sxscr", ".ckt", ".v", ".inc", ".lib", ".include"}
_LOG_SUFFIXES = {".log", ".err", ".warn", ".dbg", ".lst"}
_RAW_SUFFIXES = {".t0", ".t2", ".t4", ".f2", ".tc", ".sxdat", ".sxd"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_raw_file(path: Path, relative: Path) -> bool:
    name_cf = path.name.casefold()
    suffix_cf = path.suffix.casefold()
    if "vectors" in relative.parts or "SIMPLIS_Data" in relative.parts:
        return True
    if suffix_cf in _RAW_SUFFIXES:
        return True
    if suffix_cf == ".gz":
        base_suffix = Path(name_cf[:-3]).suffix
        if base_suffix in _RAW_SUFFIXES or base_suffix == ".txt":
            return True
    return False


def fresh_directory(root: Path) -> Path:
    root = root.resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError("Execution requires a new or empty output directory; existing files are preserved")
    root.mkdir(parents=True, exist_ok=True)
    return root


def finish_run(root: Path, result: dict, kind: str = "candidate") -> dict:
    write_json(root / "run.json", result)
    roles = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        suffix_cf = path.suffix.casefold()
        if suffix_cf in _INPUT_SUFFIXES or relative.parts[0] == "inputs":
            role = "input"
        elif suffix_cf in _LOG_SUFFIXES:
            role = "log"
        elif suffix_cf == ".json":
            role = "record"
        elif _is_raw_file(path, relative):
            role = "raw"
        elif "TMP" in relative.parts:
            role = "scratch"
        else:
            role = "evidence"
        roles[relative.as_posix()] = role
    completed = bool(result.get("completed"))
    return register_run(
        root,
        roles,
        kind=kind if completed else "diagnostic",
        completed=completed,
        environment=result.get("runtime", {}),
        source=result.get("source", {}),
    )


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def register_run(
    root: Path,
    generated: dict[str, str],
    *,
    kind: str,
    completed: bool,
    environment: dict | None = None,
    source: dict | None = None,
) -> dict:
    root = root.resolve()
    if kind not in KINDS:
        raise ValueError(f"Unknown run kind: {kind}")
    manifest = root / "storage.json"
    if manifest.exists():
        raise ValueError("Run storage is already registered")
    files = []
    for name, role in generated.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"Generated file must exist inside this run: {name}")
        st = path.stat()
        files.append(
            dict(
                path=path.relative_to(root).as_posix(),
                role=role,
                bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
            )
        )
    record = dict(
        schema=1,
        root=str(root),
        kind=kind,
        completed=completed,
        protected=kind == "final",
        environment=environment or {},
        source=source or {},
        files=files,
    )
    record["registered_bytes"] = sum(f["bytes"] for f in files)
    write_json(manifest, record)
    return record


def load_run(root: Path) -> dict:
    root = root.resolve()
    record = json.loads((root / "storage.json").read_text(encoding="utf-8"))
    if record["schema"] != 1 or Path(record["root"]).resolve() != root:
        raise ValueError("Storage record belongs to another run directory")
    return record


def protect(root: Path, reason: str) -> dict:
    if not reason.strip():
        raise ValueError("Provide the reason for retaining this run")
    record = load_run(root)
    record.update(protected=True, retention_reason=reason)
    write_json(root / "storage.json", record)
    return record


def register_metrics(root: Path, metrics: dict) -> None:
    record = load_run(root)
    path = root / "metrics.json"
    # 已有人工作业的测量文件不能被覆盖
    old = next((f for f in record["files"] if f["path"] == path.name), None)
    if path.exists() and (old is None or not unchanged(path, old)):
        raise ValueError("Existing metrics were edited or are not owned by this run")
    write_json(path, metrics)
    st = path.stat()
    record["files"] = [f for f in record["files"] if f["path"] != path.name]
    record["files"].append(dict(path=path.name, role="metrics", bytes=st.st_size, mtime_ns=st.st_mtime_ns))
    record["registered_bytes"] = sum(f["bytes"] for f in record["files"])
    write_json(root / "storage.json", record)


def unchanged(path: Path, item: dict) -> bool:
    st = path.stat()
    return st.st_size == item["bytes"] and st.st_mtime_ns == item["mtime_ns"]


def check_budget(estimated_bytes: int, max_raw_mb: float | None) -> dict[str, Any]:
    """Evaluate a pre-run raw waveform size estimate against a max_raw_mb budget."""

    est_bytes = int(estimated_bytes)
    if est_bytes < 0:
        raise ValueError("estimated_bytes must be non-negative")
    est_mb = est_bytes / (1024.0 * 1024.0)
    if max_raw_mb is None:
        return {
            "estimated_bytes": est_bytes,
            "estimated_mb": est_mb,
            "max_raw_mb": None,
            "max_raw_bytes": None,
            "within_budget": True,
            "exceeded": False,
            "ratio": None,
        }
    limit_mb = float(max_raw_mb)
    if limit_mb <= 0.0:
        raise ValueError("max_raw_mb must be positive")
    limit_bytes = int(limit_mb * 1024.0 * 1024.0)
    exceeded = est_bytes > limit_bytes
    return {
        "estimated_bytes": est_bytes,
        "estimated_mb": est_mb,
        "max_raw_mb": limit_mb,
        "max_raw_bytes": limit_bytes,
        "within_budget": not exceeded,
        "exceeded": exceeded,
        "ratio": est_mb / limit_mb,
    }


def _is_eligible_for_compression(item: dict[str, Any]) -> bool:
    if item.get("role") != "raw":
        return False
    rel = Path(item["path"])
    suffix_cf = rel.suffix.casefold()
    if suffix_cf == ".gz":
        return False
    if suffix_cf in _COMPRESSIBLE_RAW_SUFFIXES:
        return True
    if suffix_cf == ".txt" and "vectors" in rel.parts:
        return True
    return False


def compress_run(root: Path, *, apply: bool = False, level: int = 6) -> dict[str, Any]:
    """Losslessly gzip eligible registered raw text files (.t2, .f2, vectors/*.txt).

    Previews by default unless ``apply=True``. Respects ``unchanged()`` and
    refuses modified files. Stores both ``original_sha256`` and
    ``compressed_sha256`` in ``storage.json`` when applied.
    """

    if not (1 <= int(level) <= 9):
        raise ValueError("gzip compression level must be between 1 and 9")
    root = Path(root).resolve()
    record = load_run(root)
    if any(not (root / f["path"]).resolve().is_relative_to(root) for f in record["files"]):
        raise ValueError("Storage entry points outside this run")

    entries: list[dict[str, Any]] = []
    modified_record = False
    original_total = 0
    compressed_total = 0

    for item in record["files"]:
        if not _is_eligible_for_compression(item):
            continue
        path = (root / item["path"]).resolve()
        if not path.is_file():
            entries.append(dict(path=item["path"], action="absent", reason="file missing on disk", bytes=0))
            continue
        if not unchanged(path, item):
            entries.append(
                dict(
                    path=item["path"],
                    action="refused",
                    reason="file changed after registration",
                    bytes=path.stat().st_size,
                )
            )
            continue
        gz_path = Path(str(path) + ".gz")
        if gz_path.exists():
            entries.append(
                dict(
                    path=item["path"],
                    action="refused",
                    reason="compressed target already exists",
                    bytes=path.stat().st_size,
                )
            )
            continue

        orig_size = path.stat().st_size
        original_total += orig_size
        if not apply:
            entries.append(
                dict(
                    path=item["path"],
                    target=item["path"] + ".gz",
                    action="would_compress",
                    original_bytes=orig_size,
                )
            )
            continue

        orig_sha = _sha256_file(path)
        with path.open("rb") as src_f, gz_path.open("wb") as raw_out:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, compresslevel=int(level), mtime=0) as gz_out:
                for chunk in iter(lambda: src_f.read(1024 * 1024), b""):
                    gz_out.write(chunk)
        comp_sha = _sha256_file(gz_path)
        comp_stat = gz_path.stat()
        comp_size = comp_stat.st_size
        compressed_total += comp_size

        if not path.stat().st_mode & stat.S_IWRITE:
            path.chmod(path.stat().st_mode | stat.S_IWRITE)
        path.unlink()

        orig_rel = item["path"]
        gz_rel = gz_path.relative_to(root).as_posix()
        item.update(
            path=gz_rel,
            bytes=comp_size,
            mtime_ns=comp_stat.st_mtime_ns,
            compressed=True,
            compression="gzip",
            compression_level=int(level),
            original_path=orig_rel,
            original_bytes=orig_size,
            original_sha256=orig_sha,
            compressed_sha256=comp_sha,
        )
        modified_record = True
        entries.append(
            dict(
                path=orig_rel,
                target=gz_rel,
                action="compressed",
                original_bytes=orig_size,
                compressed_bytes=comp_size,
                ratio=(orig_size / comp_size) if comp_size > 0 else None,
                original_sha256=orig_sha,
                compressed_sha256=comp_sha,
            )
        )

    if apply and modified_record:
        record["registered_bytes"] = sum(f["bytes"] for f in record["files"])
        write_json(root / "storage.json", record)

    refused_count = sum(1 for e in entries if e["action"] == "refused")
    return {
        "run": str(root),
        "dry_run": not apply,
        "level": int(level),
        "files": entries,
        "eligible_count": len(entries),
        "compressed_count": sum(1 for e in entries if e["action"] == "compressed"),
        "refused_count": refused_count,
        "original_bytes": original_total,
        "compressed_bytes": compressed_total if apply else None,
        "saved_bytes": (original_total - compressed_total) if apply else None,
        "compression_ratio": (original_total / compressed_total) if (apply and compressed_total > 0) else None,
    }


def raw_retention(root: Path, files: list[str], *, discard: bool, reason: str) -> dict:
    root = root.resolve()
    record = load_run(root)
    if not reason.strip() or not files:
        raise ValueError("Name specific raw files and explain their evidence/cleanup purpose")
    if discard and (record["protected"] or record["kind"] == "final"):
        raise ValueError("Protected evidence cannot be marked disposable")
    selected = []
    for name in files:
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Raw retention path points outside this run")
        relative = path.relative_to(root).as_posix()
        item = next((f for f in record["files"] if f["path"] == relative), None)
        if item is None or item["role"] != "raw" or not path.is_file() or not unchanged(path, item):
            raise ValueError(f"Select an unchanged registered raw file: {name}")
        selected.append(item)
    for item in selected:
        item["retention"] = "discard" if discard else "retain"
        item["retention_reason"] = reason
    write_json(root / "storage.json", record)
    return record


def cleanup(root: Path, *, apply: bool = False) -> dict:
    root = root.resolve()
    record = load_run(root)
    if any(not (root / f["path"]).resolve().is_relative_to(root) for f in record["files"]):
        raise ValueError("Storage entry points outside this run")
    entries = []
    for item in record["files"]:
        path = (root / item["path"]).resolve()
        if not path.is_file():
            entries.append(dict(path=item["path"], action="absent", bytes=0))
            continue
        reason = None
        if record["protected"] or record["kind"] == "final":
            reason = "protected run"
        elif item["role"] in KEEP_ROLES:
            reason = "input, diagnostics or extracted evidence"
        elif not unchanged(path, item):
            reason = "file changed after registration"
        elif item["role"] == "raw" and item.get("retention") != "discard":
            reason = item.get("retention_reason", "raw evidence retained; no explicit file-level discard decision")
        elif item["role"] not in {"raw", "scratch"}:
            reason = "unrecognized role"
        size = path.stat().st_size
        action = "keep" if reason else "delete" if apply else "would_delete"
        if action == "delete":
            # SIMPLIS 8.40 会将部分状态输出设成只读；仅处理已登记且没有改动的生成文件
            if not path.stat().st_mode & stat.S_IWRITE:
                path.chmod(path.stat().st_mode | stat.S_IWRITE)
            path.unlink()
        entries.append(dict(path=item["path"], action=action, reason=reason, bytes=size))
    result = dict(
        run=str(root),
        dry_run=not apply,
        files=entries,
        total_remaining_bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
        reclaimable_bytes=sum(e["bytes"] for e in entries if e["action"] in {"delete", "would_delete"}),
        registered_remaining_bytes=sum(e["bytes"] for e in entries if e["action"] not in {"delete", "absent"}),
        unregistered_files=[
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file()
            and p.relative_to(root).as_posix()
            not in {f["path"] for f in record["files"]} | {"storage.json", "cleanup.json"}
        ],
    )
    if apply:
        write_json(root / "cleanup.json", result)
    return result


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Manage registered task-generated run files; preview by default")
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("protect")
    p.add_argument("run", type=Path)
    p.add_argument("--reason", required=True)
    p = commands.add_parser("cleanup")
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--apply", action="store_true")
    p = commands.add_parser("compress")
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--level", type=int, default=6)
    p = commands.add_parser("raw-retention")
    p.add_argument("run", type=Path)
    p.add_argument("--file", nargs="+", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--discard", action="store_true")
    group.add_argument("--retain", action="store_true")
    p.add_argument("--reason", required=True)
    args = parser.parse_args()
    if args.command == "protect":
        result = protect(args.run.resolve(), args.reason)
    elif args.command == "raw-retention":
        result = raw_retention(args.run, args.file, discard=args.discard, reason=args.reason)
    elif args.command == "compress":
        reports = [compress_run(p, apply=args.apply, level=args.level) for p in args.runs]
        result = dict(runs=reports, dry_run=not args.apply)
    else:
        reports = [cleanup(p) for p in args.runs]
        if args.apply:
            reports = [cleanup(p, apply=True) for p in args.runs]
        result = dict(runs=reports, reclaimable_bytes=sum(r["reclaimable_bytes"] for r in reports))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
