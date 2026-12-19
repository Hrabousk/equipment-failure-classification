"""Подбор параметров, калибровка риска и пороги тревоги."""

from itertools import product
from random import Random

import numpy as np
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import f1_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler
from torch import nn

TARGET = 0.80
TARGETS = (0.70, 0.80, 0.90, 0.95)
# Ширина слоя, dropout, шаг обучения, степень веса класса и параметр gamma.
CONFIGS = [
    (64, 0.1, 0.003, 0.5, 2),
    (64, 0.0, 0.005, 0.0, 0),
    (96, 0.0, 0.004, 0.15, 0.5),
    (128, 0.05, 0.003, 0.25, 1),
]
# К четырём заданным вариантам добавляем восемь случайных с фиксированным seed.
GRID = product(
    (48, 96, 128), (0.0, 0.1), (0.002, 0.006), (0.0, 0.1, 0.25, 0.4), (0.0, 0.5, 1.0, 2.0)
)
CONFIGS += Random(42).sample(list(GRID), 8)


def threshold(y, risk, target=TARGET):
    """Максимальный порог, при котором на калибровочной части достигнута целевая полнота."""
    positive = np.sort(risk[y > 0])
    required = int(np.ceil(target * len(positive)))
    return float(positive[-required])


def log_odds(p):
    fail = p[:, 1:].sum(axis=1).clip(1e-10)
    return np.log(fail / p[:, 0].clip(1e-10))[:, None]


def calibrate(p, slope, intercept):
    # Меняется общий риск. Доли причин среди отказов сохраняются.
    types = p[:, 1:].astype(float).clip(1e-30)
    types /= types.sum(axis=1, keepdims=True)
    z = slope * log_odds(p).astype(float) + intercept
    risk = 1 / (1 + np.exp(-z.clip(-60, 60)))
    return np.column_stack((1 - risk, types * risk))


def partition(y, seed):
    """65 % на обучение, 15 % на выбор модели, 20 % на калибровку и пороги."""
    indices = np.arange(len(y))
    pool, cal = train_test_split(indices, test_size=0.2, stratify=y, random_state=seed)
    fit, val = train_test_split(pool, test_size=15 / 80, stratify=y[pool], random_state=seed + 10)
    return fit, val, cal


def search(x, y, seed, loss_fn):
    fit, val, cal = partition(y, seed)
    scaler = StandardScaler()
    scaler.fit(x[fit])
    batch = torch.from_numpy(scaler.transform(x))
    labels = torch.as_tensor(y, dtype=torch.long)
    counts = labels[fit].bincount().float()
    best = -1.0
    winner = state = chosen = None
    trials = []
    for width, drop, lr, exponent, gamma in CONFIGS:
        torch.manual_seed(seed)
        model = nn.Sequential(
            nn.Linear(x.shape[1], width),
            nn.ReLU(),
            nn.Dropout(drop),
            nn.Linear(width, width // 2),
            nn.ReLU(),
            nn.Linear(width // 2, 6),
        )
        optimizer = torch.optim.AdamW(model.parameters(), lr=lr)
        weights = counts.pow(-exponent)
        weights /= weights[labels[fit]].mean()
        local_best, stale = -1.0, 0
        for epoch in range(1, 81):
            model.train()
            for ids in torch.as_tensor(fit)[torch.randperm(len(fit))].split(512):
                loss = loss_fn(model(batch[ids]), labels[ids], weights, gamma)
                optimizer.zero_grad()
                loss.backward()
                optimizer.step()
            if epoch % 10:
                continue
            model.eval()
            with torch.no_grad():
                pred = model(batch[val]).argmax(1).numpy()
            score = f1_score(y[val], pred, average="macro", zero_division=0)
            trials.append(
                dict(
                    width=width,
                    dropout=drop,
                    lr=lr,
                    exponent=exponent,
                    gamma=gamma,
                    epoch=epoch,
                    validation_f1=float(score),
                )
            )
            if score > best:
                best = score
                chosen = trials[-1]
                winner = model
                state = {k: v.clone() for k, v in model.state_dict().items()}
            if score > local_best:
                local_best, stale = score, 0
            else:
                stale += 1
                if stale == 3:
                    break
    if winner is None or state is None or chosen is None:
        raise RuntimeError("Не удалось выбрать модель на проверочной выборке")
    winner.load_state_dict(state)
    winner.eval()

    @torch.inference_mode()
    def raw(rows):
        return winner(torch.from_numpy(rows)).softmax(1).numpy().astype(float)

    p = raw(batch[cal].numpy())
    reg = LogisticRegression()
    reg.fit(log_odds(p), y[cal] > 0)
    a, b = float(reg.coef_[0, 0]), float(reg.intercept_[0])
    assert a > 0

    def predict(rows):
        return calibrate(raw(rows), a, b)

    adjusted = calibrate(p, a, b)
    cutoff = threshold(y[cal], 1 - adjusted[:, 0])
    params = dict(
        **chosen, slope=a, intercept=b, cutoff=cutoff, raw_cutoff=threshold(y[cal], 1 - p[:, 0])
    )
    return scaler, raw, predict, params, trials
