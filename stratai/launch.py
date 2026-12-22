"""Expose pinned Terminal progress without mixing logs into its JSON result."""

import json
import os
from pathlib import Path
import sys


def transfer(prog, job, ledger_bytes, split_bytes):
    """Count completed shards and resume ledgers, never the length of a sparse .part."""
    current = prog.get("download") or {}
    files = job.get("files")
    if not files or not all(f.get("bytes") for f in files):
        if current.get("total_gb"):
            return current["done_gb"], current["total_gb"], current["percent"]
        return None
    done = total = 0
    complete = True
    for item in files:
        path = Path(item["path"])
        size = item["bytes"]
        total += size
        partial = path.with_name(path.name + ".part")
        if partial.exists():
            complete = False
            have = ledger_bytes(partial)
            if have is None:
                have = 0
            have = min(have, partial.stat().st_size)
            name = current.get("file", "")
            if path.name in name or (item.get("role") == "vision" and name.startswith("vision encoder")):
                have = max(have, current["done_gb"] * 1e9)
        elif path.is_file():
            have = path.stat().st_size
        else:
            complete = False
            have = split_bytes(path)
        done += min(size, have)
    pct = 100 if complete and done == total else min(99, int(100 * done / total))
    return done / 1e9, total / 1e9, pct


def main():
    sys.path.insert(0, os.getcwd())
    from strata_cli import cli
    from strata_cli.launch import cmd
    from strata_cli.launch.catalog import Catalog

    target = Path(sys.argv.pop(1))
    tmp = target.with_suffix(".tmp")

    def report(text, percent=None):
        tmp.write_text(json.dumps([text, percent]))
        tmp.replace(target)

    # Terminal disables its printer in JSON mode. Keep its normal launch, cancellation
    # and output paths; only forward known phases and numbers, never child log text.
    def emit(event):
        if event.stage == "engine" and event.text.startswith("Downloading"):
            report("Downloading engine", event.pct)
        elif event.stage == "model" and event.data.get("step"):
            return  # combined_progress below has the unrounded transfer data
        else:
            label = {"engine": "Checking engine", "model": "Preparing model", "config": "Saving settings",
                     "start": "Loading model", "tune": "Tuning engine", "done": "Checking model readiness"}
            if event.stage in label:
                report(label[event.stage])

    mcp = Catalog().mcp
    combine = mcp.combined_progress
    phases = {"verify": "Verifying files", "draft": "Preparing draft layer", "pack": "Packing model",
              "tokenizer": "Preparing tokenizer", "waiting": "Waiting for download server",
              "repair": "Repairing model files", "engine": "Preparing engine", "settings": "Saving settings"}

    def progress(prog, job):
        phase = prog.get("phase")
        current = prog.get("download") or {}
        filename = current.get("file", "")
        if filename.startswith("checking "):
            report("Verifying files")
        elif current.get("total_gb") and phase in ("settings", "draft_download", "engine"):
            # Glimmer can fetch its picture reader and DFlash files during final setup.
            part = "engine" if phase == "engine" else "picture reader" if "mmproj" in filename else "draft layer"
            report(f"Downloading {part} · {current['done_gb']:.2f} of {current['total_gb']:.2f} GB",
                   current["percent"])
        elif phase in ("download", "pictures"):
            try:
                data = transfer(prog, job, mcp._ledger_bytes, mcp.split_file_bytes)
            except FileNotFoundError:  # setup atomically renames a finished file
                data = None
            if data:
                done, total, pct = data
                report(f"Downloading model · {done:.2f} of {total:.2f} GB", pct)
            else:
                report("Downloading model")
        else:
            report(phases.get(phase, "Preparing model"))
        return combine(prog, job)

    mcp.combined_progress = progress
    cmd._printer = lambda quiet: emit
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
