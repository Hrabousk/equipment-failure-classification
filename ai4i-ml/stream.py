"""Обучение на четырёх частях и последовательный расчёт ответов для пятой."""

import time

import torch
from cascade import CONTROL, NAME
from evaluate import FOREST, cutoffs, models
from sklearn.model_selection import StratifiedKFold
from train import CLASSES, SETS, dataset, features
from tuning import TARGET, TARGETS, partition


def stream():
    torch.set_num_threads(1)
    data, y = dataset()
    splits = StratifiedKFold(5, shuffle=True, random_state=42)
    # Обучаем модели один раз на каждую часть. Затем подаём по одному замеру.
    for fold, (train, test) in enumerate(splits.split(data, y)):
        print(f"Часть {fold + 1}/5. Обучение и подбор порогов…", flush=True)
        seed = 42 + fold
        cal = partition(y[train], seed)[2]
        variants = []
        for name, level, scaler, predict, p in models(data.iloc[train], y[train], seed, [], []):
            limit = cutoffs(y[train][cal], p)[1 + TARGETS.index(TARGET)]
            variants.append((name, level, scaler, predict, limit))

        for i in test:
            sample = data.iloc[[i]]
            print(f"\nЗамер {sample.iat[0, 0]}    По разметке {CLASSES[y[i]]}    Цель {TARGET:.0%}")
            print("Модель                     Признаки        Класс    Риск     Порог")
            inputs = [features(sample, k) for k in range(len(SETS))]
            for name, level, scale, predict, limit in variants:
                p = predict(scale.transform(inputs[level]))[0]
                risk = 1 - float(p[0])
                inputs_name = "С границами" if name in (NAME, CONTROL, FOREST) else SETS[level]
                print(
                    f"{name:27}{inputs_name:16}{CLASSES[p.argmax()]:5} "
                    f"{risk:8.2%} {limit:8.2%}  {'Тревога' if risk >= limit else ''}"
                )
            time.sleep(1)


if __name__ == "__main__":
    try:
        stream()
    except KeyboardInterrupt:
        pass
