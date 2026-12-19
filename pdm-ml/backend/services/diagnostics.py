"""Расчёт на сервере по весам, сохранённым в training/export.py."""

from pathlib import Path

import numpy as np

CLASSES = ("OK", "TWF", "HDF", "PWF", "OSF", "RNF")


class Predictor:
    model: dict[str, np.ndarray] | None = None

    def load(self):
        with np.load(Path(__file__).parents[1] / "ml" / "weights.npz") as archive:
            self.model = {key: archive[key] for key in archive.files}

    def cutoff(self, model, target):
        targets = (70, 80, 90, 95) if model == "MLP" else (70, 80, 90)
        return float(self.model[model][targets.index(target)])

    def network(self, name, x):
        # На каждом слое используем пару массивов — веса и смещения.
        for i in (0, 2, 4):
            x = x @ self.model[name + str(i)].T + self.model[name + str(i + 1)]
            if i < 4:
                x = np.maximum(0, x)
        # Softmax. Вычитаем максимум, чтобы избежать переполнения.
        z = np.exp(x.astype(float) - x.max())
        return z / z.sum()

    def forest(self, x):
        """В каждом дереве идём от корня до листа, затем усредняем оценки классов."""
        w = self.model
        x = ((x - w["center"]).astype("f") / w["scale"]).astype("f")
        nodes = w["roots"].copy()
        while True:
            cols = w["feature"][nodes]
            mask = np.greater_equal(cols, 0)
            if not np.any(mask):
                break
            ids = nodes[mask]
            nodes[mask] = np.where(
                x[cols[mask]] <= w["threshold"][ids],
                w["children_left"][ids],
                w["children_right"][ids],
            )
        return np.mean(w["leaves"][nodes], axis=0)

    def predict(self, model, product, values):
        air, temp, rpm, torque, wear = values
        typ = np.array([product == v for v in "LMH"])
        power, load = rpm * torque * np.pi / 30000, wear * torque
        x = np.array([*typ, *values, power, temp - air, load], dtype=np.float32)
        w = self.model
        if model == "RF":
            return self.forest(x)

        x = np.array(
            [*x, (temp - air) * rpm / 1000, power**2, *(load * typ), wear / (1 + torque)], dtype="f"
        )
        col, sign, edge = w["splits"].T
        flags = sign * x[col.astype(int)] < edge
        normalized = ((x - w["mean"]).astype("f") / w["std"]).astype("f")
        inputs = np.concatenate((0.02 * normalized, flags)).astype("f")
        # Как в cascade.py, объединяем риск отказа и условные оценки пяти причин.
        risk = self.network("det", inputs)[1]
        return np.r_[1 - risk, risk * self.network("cls", inputs)]


predictor = Predictor()
