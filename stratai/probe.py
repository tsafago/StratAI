"""Run with the pinned Terminal's private Python, not desktop Python."""

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

sys.path.insert(0, os.getcwd())
from strata_cli.launch.catalog import Catalog
from strata_cli.launch import settings as launch
from strata_control import glimmer_family, gpu_fit, qwen4_family, qwen4_fit, shape_engine


def memory_free():
    free = {}
    if shutil.which("nvidia-smi"):
        result = subprocess.run(["nvidia-smi", "--query-gpu=index,memory.free",
                                 "--format=csv,noheader,nounits"], text=True, capture_output=True, timeout=15)
        for line in result.stdout.splitlines():
            index, _, mib = line.partition(",")
            if index.isdigit() and mib.strip().isdigit():
                free["nvidia", int(index)] = round(int(mib) / 1024, 1)
    nodes = Path("/sys/class/kfd/kfd/topology/nodes").glob("*/properties")
    index = -1
    for node in sorted(nodes, key=lambda p: int(p.parent.name)):
        try:
            props = dict(line.split(maxsplit=1) for line in node.read_text().splitlines() if " " in line)
            if int(props.get("gfx_target_version", 0)) > 0 and int(props.get("simd_count", 0)) > 0:
                index += 1
                device = Path("/sys/class/drm") / ("renderD" + props["drm_render_minor"]) / "device"
                total, used = (int((device / ("mem_info_vram_" + k)).read_text()) for k in ("total", "used"))
                free["amd", index] = round((total - used) / 2**30, 1)
        except (OSError, ValueError, KeyError):
            continue  # Optional live counters; never infer free VRAM from total capacity.
    return free


def inventory():
    catalog = Catalog()
    comp = catalog.computer(fresh=True)
    free = memory_free()
    choices = {}
    for vendor in ("nvidia", "amd", "intel"):
        cards = [g for g in comp.gpus if g.get("vendor") == vendor]
        for opt in gpu_fit.options(0, comp.ram_gb, cards, vendor)["options"]:
            indices = opt["cards"]
            key = vendor + ":" + ",".join(map(str, indices))
            choices[key] = opt["label"]
    for g in comp.gpus:
        g["free"] = free.get((g.get("vendor"), g.get("index")))
        if g.get("vendor") == "amd" and not os.access("/dev/kfd", os.R_OK | os.W_OK):
            g["problem"] = "Check /dev/kfd access and render/video group membership."
    models = {}
    efforts = {launch.QWEN4_FAMILY: qwen4_family.EFFORTS, "ling-3.2-air": launch.THINKING_MODES,
               "nemochonk": ("off", "low", "high", "xhigh"), "glimmer": glimmer_family.REASONING_LEVELS}
    for row in catalog.rows(comp.raw):
        family, build = row.family, row.model
        quant = qwen4_family.GGUF_QUANTS.get(build, {}) if family == "qwen4-35b-a3b" else {}
        models[row.id] = dict(family=family, build=build, label=f"{row.family_title} {build}",
                              contexts=catalog.contexts_for(family, build), efforts=efforts.get(family, ()),
                              installed=row.installed, expected=catalog.model_name_of(family, build),
                              path=str(catalog.data_dir_for(family, build)), extra=quant.get("extra_gb", 0))
    fit = {}
    for g in comp.gpus:
        if g.get("usable", True):
            fit[f"{g['vendor']}:{g['index']}"] = {
                ctx: qwen4_fit.gguf_plan(g.get("vram_gb"), comp.ram_gb, ctx=ctx,
                                         build="GSQ-RCO-Q4_K_S", unified=g.get("uma", False))
                for ctx in catalog.contexts_for(launch.QWEN4_FAMILY, "GSQ-RCO-Q4_K_S")}
    engines = {shape: shape_engine.newest_version(shape) for shape in shape_engine.installed_shapes()}
    return dict(models=models, devices=choices, cards=comp.gpus, vendor=comp.engine_vendor, engines=engines,
                ram=comp.ram_gb, available=comp.raw.get("ram_available_gb"), fit=fit,
                cpu=comp.raw["cpu"], kernel=platform.release(), data=str(catalog.data_dir()))


if __name__ == "__main__":
    print(json.dumps(inventory()))
