"""A bounded comparison against a verified, running Strata launch."""

from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import median
import tempfile

from desktop import QWEN, save
from engine import Cancelled, api


LABELS = {"prefill": "Prefill 2048", "draft": "Drafting off", "rdna2": "RDNA2 preset off"}


@dataclass(frozen=True)
class Score:
    rate: float
    first: float
    mixed_first: float
    spread: float
    memory: float
    workload: tuple

    def better(self, base):
        return (self.workload == base.workload and self.memory < 0.99
                and self.first <= base.first * 1.1
                and self.mixed_first <= base.mixed_first * 1.1
                and self.rate - base.rate > max(base.rate * .05, self.spread, base.spread))

    def show(self):
        memory = f", {self.memory:.0%} peak VRAM" if self.memory else ""
        return (f"{self.rate:.1f} tokens/s, {self.first:.2f} s to first token "
                f"({self.mixed_first:.2f} s mixed){memory}")


def score(report):
    rates, first, mixed_first, workload, memory = [], [], [], [], []
    if not report["successful"] or report["cancelled"]:
        raise RuntimeError("Benchmark failed or was interrupted.")
    for phase in report["phases"]:
        if not phase["passed"]:
            raise RuntimeError("A benchmark request failed.")
        if phase["kind"] == "warmup":
            continue
        for sample in phase["telemetry_samples"]:
            for d in sample["devices"]:
                if d.get("mem_total") and d.get("mem_used") is not None:
                    memory.append(d["mem_used"] / d["mem_total"])
        # Mixed requests are reported in completion order, which may change between runs.
        workload.append(sorted((r["prompt_sha256"], r["max_tokens"]) for r in phase["requests"]))
        for r in phase["requests"]:
            if not r["ok"] or not r["completion_tokens"] or not r["ttft_s"]:
                raise RuntimeError("Incomplete benchmark response.")
        rate, ttft = (phase["summary"][k] for k in ("output_tok_s", "p95_ttft_s"))
        if not all(x and math.isfinite(x) and x > 0 for x in (rate, ttft)):
            raise RuntimeError("Strata did not report valid timing data.")
        if phase["kind"] == "serial":
            rates.append(rate)
            first.append(ttft)
        elif phase["kind"] == "mixed":
            mixed_first.append(ttft)
    if len(rates) != 3 or len(mixed_first) != 3:
        raise RuntimeError("The benchmark did not finish all three rounds.")
    return Score(median(rates), median(first), median(mixed_first), max(rates) - min(rates),
                 max(memory, default=0), tuple(workload))


def measure(c):
    if not c.confirm():
        raise RuntimeError("Model stopped before benchmarking.")
    c.notify("Checking the short answer...")
    result = api(c.record, "/v1/chat/completions", c.key, {
        "model": c.record["expected"], "temperature": 0, "max_tokens": 64,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [{"role": "user", "content": "Respond with only the number that equals 17 plus 25."}]})
    if result["choices"][0]["message"]["content"].strip() != "42":
        raise RuntimeError("The model failed the short answer check. No changes applied.")
    with tempfile.TemporaryDirectory(dir=c.run) as tmp:
        out = Path(tmp) / "bench"
        progress = out / "progress.json"
        last = None

        def update():
            nonlocal last
            if not progress.exists():
                return
            record = json.loads(progress.read_text())
            kind = record["current_phase"]
            phases = record["planned_phases"]
            index = record["completed_phases"]
            if not kind or index == last or kind not in ("warmup", "serial", "mixed"):
                return
            last = index
            phase = "Warming up" if kind == "warmup" else (
                f"{kind.title()} · round {phases[:index].count(kind) + 1} of {phases.count(kind)}")
            c.notify(phase)

        c.cli("bench", "run", "--suite", "serving-smoke", "--repeat", "3", "--concurrency", "2",
              "--profile", "launch-" + c.record["preset"], "--require-managed-match",
              "--credential-env", "STRATAI_KEY", "--out", str(out), timeout=1800, tick=update)
        return score(json.loads((out / "results.json").read_text()))


def compare(c):
    name = c.active
    c.probe()
    if c.fingerprint(name) in c.cfg["tuning"]:
        raise RuntimeError("Reset the saved optimization before comparing again.")
    options = ["draft"]
    if name == QWEN:
        options.insert(0, "prefill")
        device = c.cfg["device"]
        vendor = c.info["vendor"] if device == "auto" else device.split(":")[0]
        cards = [g for g in c.info["cards"] if g.get("vendor") == vendor and g.get("usable", True)
                 and (device == "auto" or str(g["index"]) in device.split(":")[1].split(","))]
        if vendor == "amd" and cards and all(g.get("arch") == "gfx1030" for g in cards):
            options.append("rdna2")
    local = {**c.cfg, "host": "127.0.0.1"}
    best = None
    lines = []
    try:
        c.notify("Baseline")
        c.load(name, cfg=local)
        base = measure(c)
        lines.append("Baseline: " + base.show())
        c.notify(lines[-1])
        for i, option in enumerate(options, 1):
            c.notify(f"Candidate {i} of {len(options)} · " + LABELS[option])
            c.load(name, cfg=local, option=option)
            candidate = measure(c)
            lines.append(LABELS[option] + ": " + candidate.show())
            c.notify(lines[-1])
            if candidate.better(base) and (not best or candidate.rate > best[1].rate):
                best = (option, candidate)
        if c.cancel.is_set():
            raise Cancelled("Cancelled.")
    finally:
        c.notify("Restoring the original model...")
        c.cancel.clear()
        c.load(name)
    return "\n".join(lines), best[0] if best else None


def apply(c, option):
    name = c.active
    tuning = c.cfg["tuning"].copy()
    if option:
        tuning[c.fingerprint(name)] = option
    else:
        tuning.pop(c.fingerprint(name), None)
    updated = {**c.cfg, "tuning": tuning}
    try:
        c.load(name, cfg=updated)
        save(updated)
    except Exception:
        c.cancel.clear()
        c.load(name)
        raise
    c.cfg.update(updated)
