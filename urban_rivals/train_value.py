"""Train the win-probability network on self-play positions (GPU if present).

Needs PyTorch (`pip install torch --index-url https://download.pytorch.org/whl/cu124`
for an NVIDIA card). Saves numpy weights to local/value_model.npz, which the
planner picks up automatically; PyTorch is not needed at play time.
"""
from __future__ import annotations

import time

from .value_model import FEATURE_VERSION, WIDTH


def train(data: str, out: str, epochs: int = 8, hidden: int = 256, batch: int = 4096,
          lr: float = 2e-3, device: str | None = None) -> dict:
    import numpy as np
    import torch
    from torch import nn

    from pathlib import Path
    if isinstance(data, (list, tuple)) or Path(data).is_dir():
        return train_shards(data, out, epochs, hidden, batch, lr, device)
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    loaded = np.load(data)
    x, y = loaded["x"].astype(np.float32), loaded["y"].astype(np.float32)
    if x.shape[1] != WIDTH:
        raise ValueError("Data was generated with a different feature layout")
    mean = x.mean(axis=0)
    std = x.std(axis=0) + 1e-6
    x = (x - mean) / std
    rng = np.random.default_rng(0)
    order = rng.permutation(len(y))
    split = int(len(y) * .95)
    train_idx, val_idx = order[:split], order[split:]
    # Data stays in system memory; each batch is copied to the GPU, so cards
    # with little video memory still work.
    xt = torch.from_numpy(x)
    yt = torch.from_numpy(y)

    model = nn.Sequential(nn.Linear(WIDTH, hidden), nn.ReLU(),
                          nn.Linear(hidden, hidden), nn.ReLU(),
                          nn.Linear(hidden, 1)).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)
    loss_fn = nn.BCEWithLogitsLoss()
    started = time.time()
    history = []
    val_t = torch.from_numpy(val_idx)
    xv, yv = xt[val_t].to(device), yt[val_t].to(device)
    for epoch in range(epochs):
        model.train()
        perm = torch.from_numpy(rng.permutation(train_idx))
        for i in range(0, len(perm), batch):
            idx = perm[i:i + batch]
            opt.zero_grad()
            loss = loss_fn(model(xt[idx].to(device)).squeeze(1), yt[idx].to(device))
            loss.backward()
            opt.step()
        sched.step()
        model.eval()
        with torch.no_grad():
            logits = model(xv).squeeze(1)
            val_loss = float(loss_fn(logits, yv))
            # Brier score: mean squared error of the predicted win chance.
            brier = float(((torch.sigmoid(logits) - yv) ** 2).mean())
        history.append({"epoch": epoch + 1, "val_loss": round(val_loss, 4), "brier": round(brier, 4)})
        print(history[-1], flush=True)
    linears = [m for m in model if isinstance(m, nn.Linear)]
    weights = {}
    for i, layer in enumerate(linears):
        weights[f"w{i}"] = layer.weight.detach().cpu().numpy().T.astype(np.float32)
        weights[f"b{i}"] = layer.bias.detach().cpu().numpy().astype(np.float32)
    np.savez(out, mean=mean.astype(np.float32), std=std.astype(np.float32), layers=len(linears),
             feature_version=FEATURE_VERSION, width=WIDTH, **weights)
    return {"device": device, "positions": int(len(y)), "seconds": round(time.time() - started, 1),
            "final": history[-1], "out": out}


def train_shards(folder, out: str, epochs: int = 8, hidden: int = 256, batch: int = 4096,
                 lr: float = 2e-3, device: str | None = None) -> dict:
    """train() over a folder of self-play shards (shard-*.npz) too big to
    hold in memory together: one shard is loaded at a time, the last one is
    held out for validation, and the epoch with the lowest validation loss
    is the one saved."""
    from pathlib import Path
    import numpy as np
    import torch
    from torch import nn

    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    # Several folders (e.g. earlier rounds' games kept for training): the
    # validation shard is always the last one of the last (newest) folder.
    folders = [folder] if isinstance(folder, (str, Path)) else list(folder)
    shards = [s for f in folders for s in sorted(Path(f).glob("*.npz"))]
    if len(shards) < 2:
        raise ValueError(f"Need at least two shards in {folder}")
    train_shards_, val_shard = shards[:-1], shards[-1]
    # Normalisation from every training shard, summed in float64.
    total, sq, count = np.zeros(WIDTH), np.zeros(WIDTH), 0
    for shard in train_shards_:
        x = np.load(shard)["x"]
        if x.shape[1] != WIDTH:
            raise ValueError("Data was generated with a different feature layout")
        total += x.sum(axis=0, dtype=np.float64)
        sq += np.square(x, dtype=np.float64).sum(axis=0)
        count += len(x)
    mean = total / count
    std = np.sqrt(np.maximum(sq / count - mean ** 2, 0)) + 1e-6
    mean32, std32 = mean.astype(np.float32), std.astype(np.float32)

    def load(shard):
        loaded = np.load(shard)
        x = loaded["x"].astype(np.float32, copy=False)
        x -= mean32
        x /= std32
        return torch.from_numpy(x), torch.from_numpy(loaded["y"].astype(np.float32, copy=False))

    xv, yv = load(val_shard)
    model = nn.Sequential(nn.Linear(WIDTH, hidden), nn.ReLU(),
                          nn.Linear(hidden, hidden), nn.ReLU(),
                          nn.Linear(hidden, 1)).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)
    loss_fn = nn.BCEWithLogitsLoss()
    rng = np.random.default_rng(0)
    started = time.time()
    history, best, best_state = [], None, None
    for epoch in range(epochs):
        model.train()
        for k in rng.permutation(len(train_shards_)):
            xt, yt = load(train_shards_[k])
            perm = torch.from_numpy(rng.permutation(len(yt)))
            for i in range(0, len(perm), batch):
                idx = perm[i:i + batch]
                opt.zero_grad()
                loss = loss_fn(model(xt[idx].to(device)).squeeze(1), yt[idx].to(device))
                loss.backward()
                opt.step()
            del xt, yt
        sched.step()
        model.eval()
        with torch.no_grad():
            logits = torch.cat([model(xv[i:i + 65536].to(device)).squeeze(1).cpu()
                                for i in range(0, len(yv), 65536)])
            val_loss = float(loss_fn(logits, yv))
            brier = float(((torch.sigmoid(logits) - yv) ** 2).mean())
        history.append({"epoch": epoch + 1, "val_loss": round(val_loss, 4), "brier": round(brier, 4)})
        print(history[-1], flush=True)
        if best is None or val_loss < best["val_loss"]:
            best = history[-1]
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_state)
    linears = [m for m in model if isinstance(m, nn.Linear)]
    weights = {}
    for i, layer in enumerate(linears):
        weights[f"w{i}"] = layer.weight.detach().cpu().numpy().T.astype(np.float32)
        weights[f"b{i}"] = layer.bias.detach().cpu().numpy().astype(np.float32)
    np.savez(out, mean=mean32, std=std32, layers=len(linears),
             feature_version=FEATURE_VERSION, width=WIDTH, **weights)
    return {"device": device, "positions": count + len(yv), "shards": len(shards),
            "seconds": round(time.time() - started, 1), "best": best, "history": history, "out": out}
