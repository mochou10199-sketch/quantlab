"""Lightweight 2-layer PyTorch GRU sequence alpha model (Apple Silicon MPS / CPU).

Supports both Walk-Forward cross-sectional portfolio ranking AND persisted real-time
single-stock sequence inference (`GRUAlphaEngine`) to form a 3-family ensemble:
LightGBM (GBDT) + AlphaGRU (RNN) + Kronos (Foundation Transformer).
"""
import json
import math
import threading
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / 'runtime' / 'ai_models'

SEQ_FEATURES = [
    'KMID', 'KLEN', 'KMID2', 'KUP', 'KLOW', 'KSFT',
    'ROC5', 'ROC10', 'ROC20', 'MA5', 'MA10', 'MA20', 'MA60',
    'STD5', 'STD20', 'BETA5', 'BETA20', 'RSQR20', 'RSV20',
    'CORR5', 'CORR20', 'CNTD5', 'CNTD20', 'VMA5',
]


def _select_device():
    if hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
        return torch.device('mps')
    if torch.cuda.is_available():
        return torch.device('cuda')
    return torch.device('cpu')


class AlphaGRU(nn.Module):
    def __init__(self, input_dim, hidden_dim=32, num_layers=2, dropout=0.15):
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
    """Build strictly causal sliding sequences per stock aligned with panel row indices."""
    n = len(panel)
    f = len(feature_cols)
    X_seq = np.zeros((n, seq_len, f), dtype=np.float32)
    valid = np.zeros(n, dtype=bool)
    vals = np.nan_to_num(panel[feature_cols].values.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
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
        for start in range(0, len(X_eval), batch_size):
            bx = torch.from_numpy(X_eval[start:start + batch_size]).to(device)
            preds.append(model(bx).cpu().numpy())
    return (np.concatenate(preds, axis=0) * y_std).astype(np.float32)


class GRUAlphaEngine:
    """Persisted real-time PyTorch AlphaGRU sequence predictor per market (CN/HK/US)."""

    def __init__(self, model_dir=MODEL_DIR, seq_len=15):
        self.model_dir = Path(model_dir)
        self.model_dir.mkdir(parents=True, exist_ok=True)
        self.seq_len = seq_len
        self._lock = threading.Lock()
        self._models = {}  # market -> dict(model, mean, std, y_std, meta)
        for m in ('CN', 'HK', 'US'):
            self._load_if_exists(m)

    def _pt_path(self, market):
        return self.model_dir / f'gru_{market.upper()}.pt'

    def _load_if_exists(self, market):
        p = self._pt_path(market)
        if not p.exists():
            return False
        try:
            ckpt = torch.load(str(p), map_location='cpu', weights_only=False)
            mdl = AlphaGRU(input_dim=len(SEQ_FEATURES), hidden_dim=32, num_layers=2, dropout=0.0)
            mdl.load_state_dict(ckpt['state_dict'])
            mdl.eval()
            with self._lock:
                self._models[market.upper()] = {
                    'model': mdl,
                    'mean': np.asarray(ckpt['feat_mean'], dtype=np.float32),
                    'std': np.asarray(ckpt['feat_std'], dtype=np.float32),
                    'y_std': float(ckpt.get('y_std', 0.03)),
                    'trainedAt': ckpt.get('trainedAt'),
                }
            return True
        except Exception:
            return False

    def fit_and_save_from_panel(self, market, panel_df, horizon=5):
        """Train persisted AlphaGRU from causal panel DataFrame and save checkpoint."""
        market = market.upper()
        if panel_df is None or len(panel_df) < 200:
            return False
        raw_x = np.nan_to_num(panel_df[SEQ_FEATURES].values.astype(np.float32), nan=0.0, posinf=0.0, neginf=0.0)
        feat_mean = np.mean(raw_x, axis=0)
        feat_std = np.maximum(1e-5, np.std(raw_x, axis=0))
        norm_df = panel_df[['__symbol__', '__y__']].copy()
        for idx_c, col in enumerate(SEQ_FEATURES):
            norm_df[col] = np.clip((raw_x[:, idx_c] - feat_mean[idx_c]) / feat_std[idx_c], -5.0, 5.0)
        X_seq, valid = build_sequences(norm_df, SEQ_FEATURES, seq_len=self.seq_len)
        y_all = np.nan_to_num(panel_df['__y__'].values.astype(np.float32), nan=0.0)
        mask = valid & np.isfinite(panel_df['__y__'].values)
        X_tr = X_seq[mask]
        y_tr = y_all[mask]
        if len(X_tr) < 120:
            return False
        if len(X_tr) > 18000:
            X_tr = X_tr[-18000:]
            y_tr = y_tr[-18000:]

        torch.manual_seed(42)
        device = _select_device()
        mdl = AlphaGRU(input_dim=len(SEQ_FEATURES), hidden_dim=32, num_layers=2, dropout=0.15).to(device)
        opt = torch.optim.AdamW(mdl.parameters(), lr=2e-3, weight_decay=1e-3)
        loss_fn = nn.SmoothL1Loss(beta=0.05)
        y_std = float(np.std(y_tr)) + 1e-6
        y_norm = (y_tr / y_std).astype(np.float32)
        X_t = torch.from_numpy(X_tr)
        y_t = torch.from_numpy(y_norm)
        mdl.train()
        for _ in range(5):
            perm = torch.randperm(len(X_tr))
            for st in range(0, len(X_tr), 512):
                idx = perm[st:st + 512]
                opt.zero_grad(set_to_none=True)
                loss = loss_fn(mdl(X_t[idx].to(device)), y_t[idx].to(device))
                loss.backward()
                torch.nn.utils.clip_grad_norm_(mdl.parameters(), 1.0)
                opt.step()

        mdl_cpu = mdl.to('cpu')
        mdl_cpu.eval()
        trained_at = datetime.now(timezone.utc).isoformat()
        ckpt = {
            'market': market,
            'horizon': horizon,
            'state_dict': mdl_cpu.state_dict(),
            'feat_mean': feat_mean.tolist(),
            'feat_std': feat_std.tolist(),
            'y_std': y_std,
            'trainedAt': trained_at,
        }
        torch.save(ckpt, str(self._pt_path(market)))
        with self._lock:
            self._models[market] = {
                'model': mdl_cpu,
                'mean': feat_mean,
                'std': feat_std,
                'y_std': y_std,
                'trainedAt': trained_at,
            }
        return True

    def ensure_ready(self, market):
        market = market.upper()
        with self._lock:
            if market in self._models:
                return True
        if self._load_if_exists(market):
            return True
        # Fast lazy bootstrap from cached 5y panel if available (~2s on MPS/CPU)
        panel_file = self.model_dir / 'panels' / f'{market}_5y.json'
        if not panel_file.exists():
            return False
        try:
            import pandas as pd
            from features import alpha158, bars_frame
            raw = json.loads(panel_file.read_text(encoding='utf-8'))
            stocks_map = raw.get('stocks') or {}
            frames = []
            for sym, bars in list(stocks_map.items())[:45]:
                if not bars or len(bars) < 85:
                    continue
                df = bars_frame(bars[-260:])
                feats = alpha158(df)[SEQ_FEATURES].copy()
                feats['__symbol__'] = sym
                feats['__y__'] = df['close'].shift(-5) / df['close'] - 1.0
                frames.append(feats.iloc[60:-5])
            if not frames:
                return False
            panel_df = pd.concat(frames, axis=0, ignore_index=True)
            return self.fit_and_save_from_panel(market, panel_df, horizon=5)
        except Exception:
            return False

    def predict_latest_from_features(self, market, feats_df):
        """Predict 5-day excess return from precomputed Alpha158 DataFrame (>= seq_len valid rows)."""
        market = market.upper()
        if feats_df is None or len(feats_df) < self.seq_len + 20:
            return None
        if not self.ensure_ready(market):
            return None
        with self._lock:
            entry = self._models.get(market)
        if not entry:
            return None
        tail = feats_df[SEQ_FEATURES].iloc[-self.seq_len:].values.astype(np.float32)
        tail = np.nan_to_num(tail, nan=0.0, posinf=0.0, neginf=0.0)
        norm_seq = np.clip((tail - entry['mean']) / entry['std'], -5.0, 5.0)
        with torch.no_grad():
            x_tensor = torch.from_numpy(norm_seq[None, :, :])
            raw_out = float(entry['model'](x_tensor).item()) * entry['y_std']
        pred_ret = max(-0.30, min(0.30, raw_out))
        score = round(max(0.0, min(100.0, 50.0 + math.tanh(pred_ret / 0.04) * 45.0)), 2)
        return {
            'model': f'PyTorch-AlphaGRU-{market}',
            'seqLen': self.seq_len,
            'expectedReturn': round(pred_ret, 6),
            'score': score,
            'trainedAt': entry.get('trainedAt'),
        }

    def status(self):
        with self._lock:
            loaded = {m: {'ready': True, 'trainedAt': v.get('trainedAt')} for m, v in self._models.items()}
        for m in ('CN', 'HK', 'US'):
            if m not in loaded:
                loaded[m] = {'ready': self._pt_path(m).exists(), 'trainedAt': None}
        return loaded
