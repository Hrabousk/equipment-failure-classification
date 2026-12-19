"""Reproduce the first held-out fold; export numeric weights for CPU inference."""

import json
from pathlib import Path

import numpy as np
import torch
from cascade import cascades
from sklearn.model_selection import StratifiedKFold
from sklearn.preprocessing import StandardScaler
from train import METHODS, dataset, features, fit
from tuning import TARGETS, partition, threshold

torch.set_num_threads(1)
root = Path(__file__).resolve().parents[1] / "backend" / "ml"
root.mkdir(exist_ok=True)
data, labels = dataset()
outer, test = next(StratifiedKFold(5, shuffle=True, random_state=42).split(data, labels))
df, y = data.iloc[outer], labels[outer]
train, _, cal = partition(y, 42)
x = features(df, 1)
scale = StandardScaler()
scale.fit(x[train])
forest, _ = fit(METHODS[0], scale.transform(x[train]), y[train], 42)
trees = [e.tree_ for e in forest.__self__.estimators_]
counts = np.concatenate([t.value[:, 0] for t in trees])
offset = np.cumsum([0] + [t.node_count for t in trees[:-1]])
_, _, bands, mlp, pc = list(cascades(df, y, 42))[-1]
params = dict(
    splits=np.array(bands.splits),
    mean=bands.scale.mean_,
    std=bands.scale.scale_,
    center=scale.mean_,
    scale=scale.scale_,
    roots=offset,
    leaves=counts / counts.sum(axis=1, keepdims=True),
)
for key in ["children_left", "children_right", "feature", "threshold"]:
    params[key] = np.concatenate(
        [
            getattr(t, key) + (off if key.startswith("children") else 0)
            for t, off in zip(trees, offset)
        ]
    )
for name, net in [("det", mlp.detector), ("cls", mlp.classifier)]:
    for i, w in enumerate(net.parameters()):
        params[name + str(i)] = w.detach().numpy()
for name, probs in [("MLP", pc), ("RF", forest(scale.transform(x[cal])))]:
    params[name] = [threshold(y[cal], 1 - probs[:, 0], t) for t in TARGETS]
    print(name, params[name])
np.savez_compressed(root / "weights.npz", **params)
held = data.iloc[test]
rows = held.iloc[:, [0, 2, 3, 4, 5, 6, 7]].values.tolist()
rf = forest(scale.transform(features(held, 1)))
nn = mlp(bands.transform(features(held, 2)))
samples = [
    row + [int(labels[idx]), float(1 - a[0]), float(1 - b[0])]
    for row, idx, a, b in zip(rows, test, rf, nn)
]
(root / "samples.json").write_text(json.dumps(samples), encoding="utf8")
np.savez(Path(__file__).with_name("reference.npz"), RF=rf, MLP=nn)
