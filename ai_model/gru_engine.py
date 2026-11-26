"""Lightweight 2-layer PyTorch GRU sequence alpha model (Apple Silicon MPS / CPU).

Trains on trailing `seq_len`-day windows of cross-sectionally normalized features
to predict cross-sectional excess return, complementing tree-based LightGBM and
foundation model Kronos in a 3-family ensemble.
"""
import numpy as np
import torch
import torch.nn as nn


def _select_device():
    if hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
        return torch.device('mps')
    if torch.cuda.is_available():
        return torch.device('cuda')
    return torch.device('cpu')


class AlphaGRU(nn.Module):
    def __init__(self, input_dim, hidden_dim=48, num_layers=2, dropout=0.15):
        super().__init__()
        self.gru = nn.GRU(
            input_size=input_dim,
            hidden_size=hidden_dim,
            num_layers=num_layers,
            batch_first=True,
            dropout=dropout if num_layers > 1 else 0.0,
        )
        self.norm = nn.LayerNorm(hidden_dim)
        self.head = nn.Sequential(
            nn.Linear(hidden_dim, hidden_dim // 2),
            nn.SiLU(),
            nn.Linear(hidden_dim // 2, 1),
        )

    def forward(self, x):
        out, _ = self.gru(x)
        h = self.norm(out[:, -1, :])
        return self.head(h).squeeze(-1)


def build_sequences(panel, feature_cols, seq_len=15):
    """Build strictly causal sliding sequences per stock aligned with panel row indices.

    Returns (X_seq [N, seq_len, F], valid_mask [N]).
    """
    n = len(panel)
    f = len(feature_cols)
    X_seq = np.zeros((n, seq_len, f), dtype=np.float32)
    valid = np.zeros(n, dtype=bool)
    vals = np.nan_to_num(panel[feature_cols].values.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
    # Group row positions by symbol (panel is already sorted chronologically per symbol)
    for _, idx in panel.groupby('__symbol__', sort=False).indices.items():
        m = len(idx)
        if m < seq_len:
            continue
        sym_vals = vals[idx]
        for k in range(seq_len - 1, m):
            pos = idx[k]
            X_seq[pos] = sym_vals[k - seq_len + 1:k + 1]
            valid[pos] = True
    return X_seq, valid


def train_and_predict_gru(X_train, y_train, X_eval, epochs=6, batch_size=512, lr=2e-3, seed=42):
    """Train a fresh AlphaGRU on (X_train, y_train) and return predictions on X_eval."""
    if len(X_train) < 64 or len(X_eval) == 0:
        return np.zeros(len(X_eval), dtype=np.float32)
    torch.manual_seed(seed)
    np.random.seed(seed)
    device = _select_device()
    model = AlphaGRU(input_dim=X_train.shape[-1], hidden_dim=32, num_layers=2, dropout=0.15).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-3)
    loss_fn = nn.SmoothL1Loss(beta=0.05)

    # Normalize target scale for stable gradients
    y_std = float(np.std(y_train)) + 1e-6
    y_norm = (y_train / y_std).astype(np.float32)

    X_t = torch.from_numpy(X_train)
    y_t = torch.from_numpy(y_norm)
    n = len(X_train)

    model.train()
    for _ in range(epochs):
        perm = torch.randperm(n)
        for start in range(0, n, batch_size):
            idx = perm[start:start + batch_size]
            bx = X_t[idx].to(device)
            by = y_t[idx].to(device)
            opt.zero_grad(set_to_none=True)
            pred = model(bx)
            loss = loss_fn(pred, by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()

    model.eval()
    preds = []
    with torch.no_grad():
        for start in range(0, len(X_eval), 512):
            bx = torch.from_numpy(X_eval[start:start + 512]).to(device)
            preds.append(model(bx).cpu().numpy())
    return (np.concatenate(preds) * y_std).astype(np.float32)
