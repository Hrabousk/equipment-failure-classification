"""Reproducible demo trajectories. Only the six inputs are passed to inference."""

import json
import random
from pathlib import Path

from services.diagnostics import CLASSES

SAMPLES = json.loads((Path(__file__).parent / "ml" / "samples.json").read_text())
BY_ID = {s[0]: s for s in SAMPLES}
BASE = {
    typ: [
        s
        for s in SAMPLES
        if s[1] == typ and s[7] == 0 and max(s[8:]) < 0.0005 and 1400 < s[4] < 1600 and s[6] < 110
    ]
    for typ in "LMH"
}


def plan(scenario, model, eid):
    seed = random.randrange(2**31)
    rng = random.Random(seed)
    if scenario == "random":
        scenario = rng.choice(["temporary", "failure"])
    if scenario == "temporary":
        # Deliberately demonstrate a false alarm on a normal held-out row.
        idx = 8 if model == "RF" else 9
        target = rng.choice(
            [s for s in SAMPLES if s[7] == 0 and s[idx] >= (0.5 if idx == 8 else 0.90)]
        )
    else:
        label = rng.randint(1, 4)
        target = rng.choice([s for s in SAMPLES if s[7] == label])
    start = BASE[target[1]][eid % len(BASE[target[1]])]
    return scenario, CLASSES[target[7]], start[0], target[0], seed


def sample(eid, product, run, tick):
    rng = random.Random((run["seed"] if run else eid) * 1000 + tick)
    if run:
        a, b = BY_ID[run["start_sample_id"]], BY_ID[run["target_sample_id"]]
        ratio = (
            tick / 120
            if run["scenario"] == "failure"
            else max(0, min(1, tick / 50, (105 - tick) / 35))
        )
    else:
        a = b = BASE[product][eid % len(BASE[product])]
        ratio = 0
    values = []
    for x, z, noise in zip(a[2:7], b[2:7], [0.008, 0.01, 1, 0.025, 0]):
        v = x + (z - x) * ratio
        if not run or 0 < ratio < 1:
            v += rng.uniform(-noise, noise)
        values.append(round(v, 4))
    return a[1], values
