"""Подготовка AI4I, базовые модели и расчёт метрик."""

from pathlib import Path
from time import perf_counter_ns

import numpy as np
import pandas as pd
import torch
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    brier_score_loss,
    f1_score,
    recall_score,
    roc_auc_score,
)
from torch import nn

ROOT = Path(__file__).resolve().parent
CLASSES = ["OK", "TWF", "HDF", "PWF", "OSF", "RNF"]
METHODS = ["Random Forest", "MLP · CE", "MLP · Weighted CE", "MLP · Focal"]


def dataset():
    df = pd.read_csv(ROOT / "ai4i2020.csv")
    flags = df[CLASSES[1:]]
    count = flags.sum(axis=1)
    # Оставляем норму и один конкретный отказ. У RNF общий флаг иногда равен нулю.
    keep = (count == 1) | ((count == 0) & (df["Machine failure"] == 0))
    data = df.loc[keep]
    # Индекс класса совпадает с номером столбца в ответе модели. Норма имеет индекс 0.
    y = np.zeros(len(data), dtype=int)
    for index, label in enumerate(CLASSES[1:], start=1):
        y[data[label].to_numpy() == 1] = index
    assert np.bincount(y).tolist() == [9643, 42, 106, 80, 78, 18]
    return data, y


SETS = ["Базовые", "Расширенные", "Инженерные"]


def features(data, level):
    """Уровни 0, 1 и 2 дают соответственно 8, 11 и 17 входов модели."""
    sensors = data.iloc[:, 3:8].to_numpy(dtype=float)
    types = data["Type"].to_numpy()[:, None] == ["L", "M", "H"]
    x = np.column_stack((types, sensors))
    if level == 0:
        return x.astype(np.float32)

    # Мощность в кВт при частоте в об/мин и моменте в Н·м.
    air, temp, rpm, torque, wear = sensors.T
    power = rpm * torque * np.pi / 30000
    load = torque * wear
    x = np.column_stack((x, power, temp - air, load))
    if level == 2:
        x = np.column_stack(
            (x, (temp - air) * rpm / 1000, power**2, load[:, None] * types, wear / (1 + torque))
        )
    return x.astype(np.float32)


def focal_loss(logits, target, weights, gamma=2):
    """При gamma=0 получаем обычную или взвешенную перекрёстную энтропию."""
    # Для каждого примера берём логарифм вероятности правильного класса.
    log_probability = logits.log_softmax(1).gather(1, target[:, None]).squeeze(1)
    difficulty = (1 - log_probability.exp()).pow(gamma)
    return -(weights[target] * difficulty * log_probability).mean()


def fit(name, x, y, seed):
    if name == METHODS[0]:
        model = RandomForestClassifier(
            n_estimators=100, n_jobs=1, random_state=seed, class_weight="balanced"
        )
        model.fit(x, y)
        return model.predict_proba, []

    torch.manual_seed(seed)
    net = nn.Sequential(
        nn.Linear(x.shape[1], 64),
        nn.ReLU(),
        nn.Dropout(0.1),
        nn.Linear(64, 32),
        nn.ReLU(),
        nn.Linear(32, 16),
        nn.ReLU(),
        nn.Linear(16, 6),
    )
    opt = torch.optim.Adam(net.parameters(), lr=0.003)
    x, y = torch.from_numpy(x), torch.tensor(y, dtype=torch.long)
    weights = y.bincount().float().rsqrt()
    weights /= weights[y].mean()
    if name == METHODS[1]:
        weights.fill_(1)
    gamma = 2 if name == METHODS[3] else 0
    history = []
    for _ in range(40):
        total = 0.0
        for idx in torch.randperm(len(y)).split(256):
            loss = focal_loss(net(x[idx]), y[idx], weights, gamma)
            opt.zero_grad()
            loss.backward()
            opt.step()
            total += loss.item() * len(idx)
        history.append(total / len(y))
    net.eval()

    @torch.inference_mode()
    def predict(batch):
        return net(torch.from_numpy(batch)).softmax(1).numpy()

    return predict, history


def measure(predict, x):
    # Время для одного готового вектора. Первые десять запусков идут на прогрев.
    times = []
    for i in range(60):
        item = x[i : i + 1]
        start = perf_counter_ns()
        predict(item)
        times.append((perf_counter_ns() - start) / 1e6)
    return times[10:]


def metrics(y, p):
    pred = p.argmax(1)
    risk = 1 - p[:, 0]
    return {
        "F1 macro": f1_score(y, pred, average="macro"),
        "ROC-AUC OvR": roc_auc_score(y, p, multi_class="ovr", average="macro"),
        "Accuracy": accuracy_score(y, pred),
        "Recall отказов": recall_score(y > 0, risk >= 0.5),
        "AP отказов": average_precision_score(y > 0, risk),
        "Brier": brier_score_loss(y > 0, risk),
    }


if __name__ == "__main__":
    from evaluate import main

    main()
