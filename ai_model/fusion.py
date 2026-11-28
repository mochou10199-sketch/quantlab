"""Fusion strategy combining Kronos-small K-line foundation model and Qlib Alpha158 LightGBM."""
import math


def _return_to_score(ret, scale=0.045):
    return round(max(0.0, min(100.0, 50.0 + math.tanh(ret / scale) * 45.0)), 2)


def _adaptive_fusion(base_w, oos_metrics, l_ret, k_ret):
    """ICIR-calibrated model weight + directional agreement conviction multiplier."""
    w = max(0.0, min(1.0, float(base_w)))
    if oos_metrics and isinstance(oos_metrics, dict):
        icir = oos_metrics.get('rankIcir')
        if isinstance(icir, (int, float)) and math.isfinite(icir):
            if icir >= 1.2:
                w = min(0.78, w + 0.12)
            elif icir >= 0.8:
                w = min(0.72, w + 0.06)
            elif icir < 0.35:
                w = max(0.40, w - 0.12)
    raw = w * l_ret + (1.0 - w) * k_ret
    if l_ret * k_ret > 0 and abs(l_ret) >= 0.0025 and abs(k_ret) >= 0.0025:
        agreement = 'aligned'
        mult = 1.08
    elif l_ret * k_ret < 0 and abs(l_ret) >= 0.004 and abs(k_ret) >= 0.004:
        agreement = 'divergent'
        mult = 0.72
    else:
        agreement = 'neutral'
        mult = 1.0
    return round(w, 3), raw * mult, agreement


class FusionEngine:
    def __init__(self, kronos, lgbm):
        self.kronos = kronos
        self.lgbm = lgbm

    def predict(self, market, symbol, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008):
        market = market.upper()
        lgbm_res = None
        kronos_res = None
        warnings = []

        if len(bars) >= 65:
            try:
                lgbm_res = self.lgbm.predict_latest(market, bars)
                if lgbm_res is None:
                    warnings.append(f'{market} 市场 LightGBM 模型尚未训练，当前仅使用可用模型')
            except Exception as exc:
                warnings.append(f'LightGBM 推理异常：{exc}')
        else:
            warnings.append('历史日线不足 65 根，LightGBM Alpha158 因子暂未参与')

        if use_kronos:
            try:
                kronos_res = self.kronos.predict_bars(bars, pred_len=horizon, sample_count=2)
            except Exception as exc:
                warnings.append(f'Kronos 推理异常：{exc}')

        if lgbm_res is None and kronos_res is None:
            raise RuntimeError('LightGBM 与 Kronos 均未能生成预测：' + '；'.join(warnings))

        agreement = 'single_model'
        if lgbm_res is not None and kronos_res is not None:
            meta = getattr(self.lgbm, '_meta', {}).get(market) or {}
            eff_w, fused_ret, agreement = _adaptive_fusion(
                lgbm_weight, meta.get('oosMetrics'),
                lgbm_res['expectedReturn'], kronos_res['expectedReturn'],
            )
            mode = 'fusion'
            weights = {'lgbm': round(eff_w, 2), 'kronos': round(1.0 - eff_w, 2)}
            if agreement == 'divergent':
                warnings.append('LightGBM 与 Kronos 多空方向存在分歧，已自动下调融合预期幅度以控制误判风险')
        elif lgbm_res is not None:
            fused_ret = lgbm_res['expectedReturn']
            mode = 'lgbm_only'
            weights = {'lgbm': 1.0, 'kronos': 0.0}
        else:
            fused_ret = kronos_res['expectedReturn']
            mode = 'kronos_only'
            weights = {'lgbm': 0.0, 'kronos': 1.0}

        score = _return_to_score(fused_ret)
        if fused_ret >= buy_threshold:
            direction, label = 'up', 'AI 偏多信号'
        elif fused_ret <= sell_threshold:
            direction, label = 'down', 'AI 偏空 / 离场信号'
        else:
            direction, label = 'neutral', 'AI 中性观望'

        return {
            'market': market,
            'symbol': symbol,
            'mode': mode,
            'agreement': agreement,
            'horizon': horizon,
            'weights': weights,
            'fusedReturn': round(fused_ret, 6),
            'score': score,
            'direction': direction,
            'label': label,
            'thresholds': {'buy': buy_threshold, 'sell': sell_threshold},
            'lgbm': lgbm_res,
            'kronos': kronos_res,
            'warnings': warnings,
            'disclaimer': 'AI 模型预测为统计与序列模型输出，不构成收益保证或投资建议；所有交易仍受交易所规则与风控约束。',
        }

    def backtest_signals(self, market, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008, kronos_stride=5):
        """Produce strictly causal per-bar trading signals for QuantLab's backtest engine.

        Index i signal only sees bars[0..i]. Execution happens on bar i+1 open in app/quant.py.
        """
        market = market.upper()
        n = len(bars)
        if n < 65:
            raise ValueError('AI 策略回测至少需要 65 根日线（60 日 Alpha158 因子预热）')

        lgbm_preds, _, meta = self.lgbm.predict_series(market, bars)
        kronos_map = {}
        if use_kronos:
            try:
                kronos_map = self.kronos.rolling_returns(bars, start_idx=60, pred_len=horizon, stride=kronos_stride, lookback=160, max_windows=28)
            except Exception:
                kronos_map = {}

        if lgbm_preds is None and not kronos_map:
            raise RuntimeError(f'{market} 市场 LightGBM 模型尚未训练且 Kronos 不可用，请先在「AI 策略模型」页面训练模型')

        w = max(0.0, min(1.0, float(lgbm_weight)))
        signals = [None] * n  # None=warmup/hold, 'buy', 'sell'
        scores = [None] * n
        last_kronos = None
        active_mode = 'fusion' if (lgbm_preds is not None and kronos_map) else ('lgbm_only' if lgbm_preds is not None else 'kronos_only')

        oos_m = meta.get('oosMetrics') if meta else None
        for i in range(60, n):
            if i in kronos_map:
                last_kronos = kronos_map[i]
            l_val = float(lgbm_preds[i]) if lgbm_preds is not None and math.isfinite(float(lgbm_preds[i])) else None
            if l_val is not None and last_kronos is not None:
                _, fused, _ = _adaptive_fusion(w, oos_m, l_val, last_kronos)
            elif l_val is not None:
                fused = l_val
            elif last_kronos is not None:
                fused = last_kronos
            else:
                continue
            scores[i] = _return_to_score(fused)
            if fused >= buy_threshold:
                signals[i] = 'buy'
            elif fused <= sell_threshold:
                signals[i] = 'sell'
            else:
                signals[i] = 'hold'

        return {
            'market': market,
            'mode': active_mode,
            'horizon': horizon,
            'weights': {'lgbm': round(w, 2), 'kronos': round(1.0 - w, 2)},
            'buyThreshold': buy_threshold,
            'sellThreshold': sell_threshold,
            'kronosCheckpoints': len(kronos_map),
            'lgbmTrainedAt': meta.get('trainedAt') if meta else None,
            'lgbmOosMetrics': meta.get('oosMetrics') if meta else None,
            'signals': signals,
            'scores': scores,
        }
