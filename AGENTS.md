# Repository Guidelines (v4)

## Structure

- `SKILL.md`: compact v4 reference-led entry point.
- `references/`: task-scoped engineering manuals loaded on demand.
- `src/simplis_v4/`: pure Python 3.10+ stdlib core library targeting SIMetrix/SIMPLIS 8.40.
- `scripts/simplis_tools.py`: zero-dependency CLI wrapper for direct invocation without installing packages.
- `assets/device-reference/` & `assets/motifs/`: 8.40 curated device reference and composable power-electronics schematic motifs.
- `examples/native/`: editable native 8.40 reference schematics/submodules.
- `tests/`: pure unit tests (never launch a simulator) and explicit opt-in 8.40 live validation scripts.
- `evals/`: Agent behavioral regression specifications.

Historical v1 and v2 YAML/catalog implementations remain archived under git tag `v3.1.0`.

## Development

```powershell
# Dependency-free unit tests (never launches SIMetrix/SIMPLIS):
$env:PYTHONPATH="src"; python -m unittest discover -s tests -p "test_*.py"

# Optional editable install for `simplis` CLI:
python -m pip install -e . --no-build-isolation
```

- Keep `src/simplis_v4/` pure stdlib for all core capabilities.
- Gate live simulator tests explicitly; never trigger simulator launches during `unittest discover`.
- Never copy proprietary vendor `.sxslb`, `.lb`, or PDF manuals into version control.
- Keep private circuits, machine-specific paths, and raw simulation outputs in ignored `outputs/` directories.
