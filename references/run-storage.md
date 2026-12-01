# Run Storage, Evidence Retention & Lossless Compression

Every managed run writes to a **fresh, empty** task-owned directory and registers
all generated files in `storage.json`. Original user schematics/decks are never
modified or adopted as scratch space.

## Run Kinds

| Kind | Use | Cleanup Policy |
|---|---|---|
| `temporary` | Debugging or sweep points | Prune scratch; raw retained until explicitly marked `--discard` |
| `candidate` | Default successful run | Same explicit file-level retention rules |
| `final` | Deliverable / publication evidence | Automatically protected in full |
| `diagnostic` | Failed run (assigned automatically) | Retains input, logs, `.err`/`.dbg`, and `diagnosis` |

## Lossless Compression Archive (8×–15× Typical Savings on `.t2`/`.f2`/Show)

After metrics are verified, compress bulky ASCII waveforms in place without
losing raw evidence:

```powershell
# Preview savings first
simplis storage compress outputs/run-01
# Apply lossless gzip archival (records BOTH original_sha256 and compressed_sha256)
simplis storage compress outputs/run-01 --apply
```

All v4 streaming readers (`measure`, `bode`, `fra`) transparently read `.t2.gz`,
`.f2.gz`, and `.txt.gz`.

## Retention, Protection & Cleanup

```powershell
simplis storage protect outputs/run-01 --reason "Final verified POP+AC & Verilog FRA evidence"
simplis storage raw-retention outputs/run-02 --file input.ckt.t2 --discard --reason "Superseded sweep point"
simplis storage cleanup outputs/run-02          # preview only
simplis storage cleanup outputs/run-02 --apply  # deletes only unchanged registered disposable files
```

Cleanup never removes directories, modified files, unregistered user files, or
protected runs.
