"""Сравнение моделей на пяти одинаковых для всех вариантов разбиениях."""

import json

import numpy as np
import pandas as pd
import torch
from cascade import CONTROL, NAME, WEAR_WEIGHT, Bands, cascades
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support
from sklearn.model_selection import StratifiedKFold
from sklearn.preprocessing import StandardScaler
from train import (
    CLASSES,
    METHODS,
    ROOT,
    SETS,
    dataset,
    features,
    fit,
    focal_loss,
    measure,
    metrics,
)
from tuning import TARGETS, partition, search, threshold

FOREST = "Random Forest · Подбор"


def tuned_forest(data, y, seed, log):
    """Выбираем один из 12 лесов по F1-macro на внутренней проверке."""
    fit_ids, val, cal = partition(y, seed)
    x = features(data, 2)
    scale = Bands().fit(x[fit_ids], y[fit_ids])
    batch = scale.transform(x)
    settings = [
        (100, None, 1, "sqrt"),
        (150, None, 1, 0.65),
        (100, 12, 3, "sqrt"),
        (150, 8, 6, 0.65),
    ]
    wear = {i: WEAR_WEIGHT if i == 1 else 1 for i in range(6)}
    candidates = []
    winner = chosen = None
    best = -1
    for trees, depth, leaf, fraction in settings:
        for weight in ("balanced", None, wear):
            model = RandomForestClassifier(
                n_estimators=trees,
                max_depth=depth,
                min_samples_leaf=leaf,
                max_features=fraction,
                class_weight=weight,
                random_state=seed,
                n_jobs=1,
            )
            model.fit(batch[fit_ids], y[fit_ids])
            score = f1_score(
                y[val], model.predict(batch[val]), average="macro", labels=range(6), zero_division=0
            )
            candidates.append(
                dict(
                    fold=seed - 41,
                    trees=trees,
                    depth=depth or "unlimited",
                    min_leaf=leaf,
                    max_features=fraction,
                    weights="TWF x16" if weight == wear else str(weight),
                    validation_f1=score,
                    selected=False,
                )
            )
            if score > best:
                best, winner, chosen = score, model, candidates[-1]
    if winner is None or chosen is None:
        raise RuntimeError("Не удалось выбрать случайный лес")
    chosen["selected"] = True
    log.extend(candidates)
    yield FOREST, 2, scale, winner.predict_proba, winner.predict_proba(batch[cal])


def models(data, y, seed, trials, params, forest_log=None):
    train, _, cal = partition(y, seed)
    for level in range(len(SETS)):
        x = features(data, level)
        scaler = StandardScaler()
        scaler.fit(x[train])
        batch = scaler.transform(x[train])
        for name in METHODS:
            predict, _ = fit(name, batch, y[train], seed)
            yield name, level, scaler, predict, predict(scaler.transform(x[cal]))
    # Для подбора параметров сети используем инженерные признаки.
    level = len(SETS) - 1
    x = features(data, level)
    scaler, raw, calibrated, config, history = search(x, y, seed, focal_loss)
    params.append(config)
    trials.extend(dict(fold=len(params), **r) for r in history)
    for name, predict in [("MLP · Настройка", raw), ("MLP · Калибровка", calibrated)]:
        yield name, level, scaler, predict, predict(scaler.transform(x[cal]))

    yield from tuned_forest(data, y, seed, [] if forest_log is None else forest_log)
    yield from cascades(data, y, seed)


def cutoffs(y, p):
    return [0.5] + [threshold(y, 1 - p[:, 0], t) for t in TARGETS]


def main(only_cascade=False, only_forest=False):
    torch.set_num_threads(1)
    data, y = dataset()
    folds = np.full(len(y), -1)
    params, trials, variants = [], [], {}
    forest_log = []
    old = None
    if only_cascade or only_forest:
        old = json.loads((ROOT / "results.js").read_text(encoding="utf8").split(" = ", 1)[1])
        assert (
            old["y"] == y.tolist()
            and old["samples"] == data.iloc[:, [0, 2, 3, 4, 5, 6, 7]].values.tolist()
        )
        params = old["params"]
        for r in old["results"]:
            row = r["row"]
            if row["Модель"] not in ((FOREST,) if only_forest else (NAME, CONTROL)):
                variants[row["Модель"], row["Признаки"]] = dict(
                    values=np.array(r["values"]), cuts=r["cuts"], timing=(row["мс"], row["p95 мс"])
                )
    splits = StratifiedKFold(5, shuffle=True, random_state=42)
    for i, (train, test) in enumerate(splits.split(data, y)):
        print("Fold", i + 1, flush=True)
        seed = 42 + i
        assert np.all(folds[test] == -1)
        folds[test] = i
        cal = partition(y[train], seed)[2]
        if only_cascade or only_forest:
            assert old is not None
            assert np.all(np.array(old["folds"])[test] == i)
            runs = (
                tuned_forest(data.iloc[train], y[train], seed, forest_log)
                if only_forest
                else cascades(data.iloc[train], y[train], seed)
            )
        else:
            runs = models(data.iloc[train], y[train], seed, trials, params, forest_log)
        for name, level, scale, predict, pcal in runs:
            key = (name, "С границами" if name in (NAME, CONTROL, FOREST) else SETS[level])
            if key not in variants:
                variants[key] = dict(values=np.zeros((len(y), 6)), cuts=[], times=[])
            variant = variants[key]
            batch = scale.transform(features(data.iloc[test], level))
            # Сохраняем ответ на исходном месте строки, только когда она отложена.
            variant["values"][test] = predict(batch)
            variant["cuts"].append(cutoffs(y[train][cal], pcal))
            variant["times"].extend(measure(predict, batch))

    assert folds.min() == 0
    save_results(data, y, folds, variants, forest_log, trials, params)


def save_results(data, y, folds, variants, forest_log, trials, params):
    """Сводим ответы отложенных частей в таблицы и данные для index.html."""
    results, alarms, classes, cuts = [], [], [], []
    for (name, inputs), v in sorted(variants.items(), key=lambda pair: pair[0][0] == NAME):
        p = v["values"]
        assert np.allclose(p.sum(1), 1)
        scores = pd.DataFrame([metrics(y[folds == i], p[folds == i]) for i in range(5)])
        key = {"Модель": name, "Признаки": inputs}
        median, p95 = v["timing"] if "timing" in v else np.percentile(v["times"], [50, 95])
        row = {
            **key,
            **scores.mean().to_dict(),
            "σ F1": scores["F1 macro"].std(),
            "мс": median,
            "p95 мс": p95,
        }
        pred = p.argmax(1)
        prec, rec, f1, n = precision_recall_fscore_support(y, pred, zero_division=0)
        row["F1 OK/HDF/PWF/OSF"] = float(f1[[0, 2, 3, 4]].mean())
        for j, label in enumerate(CLASSES):
            classes.append(
                dict(**key, label=label, precision=prec[j], recall=rec[j], f1=f1[j], support=n[j])
            )
        results.append(
            dict(
                row=row,
                matrix=confusion_matrix(y, pred).tolist(),
                values=p.tolist(),
                cuts=v["cuts"],
            )
        )
        for j, mode in enumerate(["fixed", *TARGETS]):
            limits = np.array(v["cuts"])[:, j]
            for k, cutoff in enumerate(limits):
                cuts.append(dict(**key, fold=k + 1, mode=mode, cutoff=cutoff))
            alarm = 1 - p[:, 0] >= limits[folds]
            tp = int(sum(alarm & (y > 0)))
            fp = int(sum(alarm & (y == 0)))
            alarms.append(
                dict(
                    **key,
                    mode=mode,
                    tp=tp,
                    fp=fp,
                    fn=sum(y > 0) - tp,
                    recall=tp / sum(y > 0),
                    precision=tp / max(tp + fp, 1),
                )
            )
    for file, rows in [
        ("forest_search", forest_log),
        ("metrics", [r["row"] for r in results]),
        ("search", trials),
        ("thresholds", cuts),
        ("alarms", alarms),
        ("classes", classes),
    ]:
        if not rows:
            continue
        pd.DataFrame(rows).to_csv(ROOT / (file + ".csv"), index=False, encoding="utf-8-sig")
    report = dict(
        classes=CLASSES,
        samples=data.iloc[:, [0, 2, 3, 4, 5, 6, 7]].values.tolist(),
        y=y.tolist(),
        folds=folds.tolist(),
        params=params,
        results=results,
    )
    (ROOT / "results.js").write_text(
        "const report = "
        + json.dumps(report, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf8",
    )
    print("Saved", len(results), "variants", flush=True)


if __name__ == "__main__":
    import sys

    main("--cascade" in sys.argv, "--forest" in sys.argv)
