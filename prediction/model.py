"""Direct ridge forecasts of RGB features; no temperature or fire probability inference."""
from __future__ import annotations

import numpy as np

STEP = 5
LAGS = 6
HORIZON = 6


def window(x, seconds, end):
    if end < LAGS - 1:
        return None
    if not np.all(np.diff(seconds[end - LAGS + 1:end + 1]) == STEP):
        return None
    return x[end - LAGS + 1:end + 1]


def fit(x, seconds, train_end):
    """Use targets and all lags strictly inside the training period."""
    mask = seconds <= train_end
    center = np.median(x[mask], axis=0)
    scale = np.maximum(1.4826 * np.median(abs(x[mask] - center), axis=0), .02)
    z = (x - center) / scale
    inputs, targets = [], []
    for i in range(LAGS - 1, len(x) - HORIZON):
        if seconds[i + HORIZON] > train_end:
            continue
        w = window(z, seconds, i)
        if w is None or not np.all(np.diff(seconds[i:i + HORIZON + 1]) == STEP):
            continue
        inputs.append(np.r_[w.reshape(-1), 1.])
        targets.append((z[i + 1:i + HORIZON + 1] - z[i]).reshape(-1))
    if len(inputs) < 60:
        raise ValueError("At least 60 complete training windows are required")
    a, b = np.array(inputs), np.array(targets)
    penalty = np.eye(a.shape[1]) * 50.
    penalty[-1, -1] = 0
    coef = np.linalg.solve(a.T @ a + penalty, a.T @ b)
    return {"center": center, "scale": scale, "coef": coef}, len(a)


def forecast(model, x, seconds, end):
    w = window(x, seconds, end)
    if w is None:
        return None
    z = (w - model["center"]) / model["scale"]
    delta = (np.r_[z.reshape(-1), 1.] @ model["coef"]).reshape(HORIZON, -1)
    return np.clip((z[-1] + delta) * model["scale"] + model["center"], 0, 1)


def ewma(values, seconds, alpha=.3):
    out = np.full(len(values), np.nan)
    previous = None
    for i, value in enumerate(values):
        if not np.isfinite(value):
            previous = None
            continue
        if i == 0 or seconds[i] - seconds[i-1] != STEP:
            previous = None
        previous = value if previous is None else alpha * value + (1-alpha) * previous
        out[i] = previous
    return out


def sustained(ratios, seconds, enabled):
    flags = np.zeros(len(ratios), dtype=bool)
    run = 0
    for i, value in enumerate(ratios):
        if i and seconds[i] - seconds[i-1] != STEP:
            run = 0
        run = run + 1 if enabled[i] and np.isfinite(value) and value > 1 else 0
        flags[i] = run >= 3
    return flags


def evaluate(model, x, seconds, cal_start, cal_end, test_start):
    predictions = np.full((len(x), HORIZON, x.shape[1]), np.nan)
    residual = np.full(len(x), np.nan)
    persistence_error = np.full(len(x), np.nan)
    forecast_error = np.full(len(x), np.nan)
    origin_seconds = np.full(len(x), np.nan)
    bands = [[] for _ in range(HORIZON)]
    lookup = {int(t): i for i, t in enumerate(seconds)}
    for i in range(len(x)):
        p = forecast(model, x, seconds, i)
        if p is None:
            continue
        predictions[i] = p
        for h in range(HORIZON):
            j = lookup.get(int(seconds[i] + (h+1)*STEP))
            if j is None or j-i != h+1:
                continue
            if seconds[i] >= cal_start and seconds[j] <= cal_end:
                bands[h].append(abs(float(p[h].mean() - x[j].mean())) * 255)
            if h == HORIZON-1:
                residual[j] = np.sqrt(np.mean(((p[h]-x[j])/model['scale'])**2))
                forecast_error[j] = np.mean((p[h]-x[j])**2)
                persistence_error[j] = np.mean((x[i]-x[j])**2)
                origin_seconds[j] = seconds[i]
    # Reset at calibration and evaluation boundaries, never carry a training EWMA forward.
    cal_mask = (origin_seconds >= cal_start) & (seconds <= cal_end)
    test_mask = origin_seconds >= test_start
    cal_ewma = ewma(np.where(cal_mask, residual, np.nan), seconds)
    if np.isfinite(cal_ewma).sum() < 30 or any(len(b) < 30 for b in bands):
        raise ValueError('Insufficient calibration windows')
    threshold = max(float(np.nanquantile(cal_ewma, .99)), 1e-6)
    score = ewma(np.where(test_mask, residual, np.nan), seconds) / threshold
    flags = sustained(score, seconds, test_mask)
    metrics = {}
    for name, mask in [('calibration', cal_mask), ('evaluation', test_mask)]:
        valid = mask & np.isfinite(forecast_error)
        metrics[name] = {'samples': int(valid.sum()),
                         'ridge_rmse': float(np.sqrt(np.mean(forecast_error[valid]))*255),
                         'persistence_rmse': float(np.sqrt(np.mean(persistence_error[valid]))*255)}
    return dict(predictions=predictions, residual=residual, score=score, flags=flags,
                threshold=threshold, band=np.array([np.quantile(b, .9) for b in bands]),
                metrics=metrics)
