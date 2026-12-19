"""Первая сеть оценивает риск отказа, вторая различает пять причин."""

import numpy as np
import torch
from sklearn.preprocessing import StandardScaler
from torch import nn
from train import METHODS, features, fit
from tuning import partition

NAME = "MLP · Два этапа"
CONTROL = "Random Forest · Контроль"
WEAR_WEIGHT = 16


class Bands:
    """Двоичные признаки попадания в характерные диапазоны."""

    def __init__(self):
        self.splits = []
        self.scale = StandardScaler()

    def fit(self, x, y):
        """Ищем верхние и нижние границы по обучающим строкам."""
        self.splits.clear()
        self.scale.fit(x)
        for col in range(x.shape[1]):
            # Смена знака позволяет одинаково проверить оба края диапазона.
            for sign in (1, -1):
                values = sign * x[:, col]
                idx = values.argsort()
                sorted_x = values[idx]
                ends = np.flatnonzero(np.diff(sorted_x) > 0)
                ends = ends[ends >= 4]
                if not len(ends):
                    continue
                for label in range(1, 6):
                    hit = y[idx] == label
                    tp = np.cumsum(hit)[ends]
                    # F2 сильнее штрафует за пропуски. ends — индексы с нуля.
                    selected_count = ends + 1
                    score = 5 * tp / (4 * np.sum(hit) + selected_count)
                    best = score.argmax()
                    if score[best] >= 0.18:
                        k = ends[best]
                        split = (col, sign, float((sorted_x[k] + sorted_x[k + 1]) / 2))
                        if split not in self.splits:
                            self.splits.append(split)
        return self

    def transform(self, x):
        # Уменьшаем масштаб непрерывных признаков относительно индикаторов 0 и 1.
        flags = [sign * x[:, col] < edge for col, sign, edge in self.splits]
        return np.column_stack([0.02 * self.scale.transform(x), *flags]).astype(np.float32)


def learn(x, y, outputs, seed, weight=None):
    torch.manual_seed(seed)
    model = nn.Sequential(
        nn.Linear(x.shape[1], 48), nn.ReLU(), nn.Linear(48, 24), nn.ReLU(), nn.Linear(24, outputs)
    )
    opt = torch.optim.Adam(model.parameters(), lr=0.006)
    for epoch in range(100):
        if epoch == 75:
            opt.param_groups[0]["lr"] = 0.001
        for ids in torch.randperm(len(y)).split(512):
            loss = nn.functional.cross_entropy(model(x[ids]), y[ids], reduction="none")
            loss = loss.mean() if weight is None else (loss * weight[ids]).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
    return model.eval()


def cascades(data, y, seed):
    train, _, cal = partition(y, seed)
    level = 2
    x = features(data, level)
    scale = Bands().fit(x[train], y[train])
    batch = torch.from_numpy(scale.transform(x[train]))
    labels = torch.tensor(y[train], dtype=torch.long)
    calibration = scale.transform(x[cal])
    forest, _ = fit(METHODS[0], batch.numpy(), y[train], seed)
    yield CONTROL, level, scale, forest, forest(calibration)
    failure = labels > 0
    # Усиливаем вклад износа только при обучении первой сети.
    weights = torch.where(labels == 1, float(WEAR_WEIGHT), 1.0)
    detector = learn(batch, failure.long(), 2, seed, weights)
    # Второй сети нужны только отказы. Перенумеровываем классы 1…5 в 0…4.
    classifier = learn(batch[failure], labels[failure] - 1, 5, seed + 100)

    @torch.inference_mode()
    def predict(rows):
        inputs = torch.from_numpy(rows)
        risk = detector(inputs).softmax(1)[:, 1:].double()
        types = classifier(inputs).double().softmax(1)
        # Например, при риске 80 % и доле HDF 75 % итоговая оценка HDF равна 60 %.
        normal = 1 - risk
        failures = risk * types
        return torch.cat((normal, failures), dim=1).numpy()

    predict.detector, predict.classifier = detector, classifier
    yield NAME, level, scale, predict, predict(calibration)
