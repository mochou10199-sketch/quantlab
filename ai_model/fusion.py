"""3-Family AI Fusion Engine: LightGBM (GBDT) + AlphaGRU (RNN) + Kronos-small (Foundation Model)
with ICIR-adaptive weighting, TreeSHAP factor attribution, and Probabilistic Cone skewness filtering.
"""
import math


def _return_to_score(ret, scale=0.045):
    return round(max(0.0, min(100.0, 50.0 + math.tanh(ret / scale) * 45.0)), 2)


def _adaptive_fusion(base_w, oos_metrics, l_ret, k_ret):
    """ICIR-calibrated 2-model weight + directional agreement conviction multiplier."""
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


def _three_family_fusion(lgbm_weight, oos_metrics, l_ret=None, g_ret=None, k_ret=None, cone=None):
    """Fuse GBDT (LightGBM), Sequence RNN (AlphaGRU), and Foundation Transformer (Kronos) + Skew filter."""
    active = []
    if l_ret is not None:
        active.append(('lgbm', float(l_ret)))
    if g_ret is not None:
        active.append(('gru', float(g_ret)))
    if k_ret is not None:
        active.append(('kronos', float(k_ret)))
    if not active:
        return 0.0, {}, 'none', {'up': 0, 'down': 0, 'total': 0, 'summary': '无模型输出'}, 1.0

    if l_ret is not None and k_ret is not None and g_ret is not None:
        w_l_base = max(0.25, min(0.65, float(lgbm_weight) * 0.78))
        if oos_metrics and isinstance(oos_metrics.get('rankIcir'), (int, float)):
            if oos_metrics['rankIcir'] >= 1.0:
                w_l_base = min(0.62, w_l_base + 0.06)
        w_g = 0.22
        w_k = max(0.15, 1.0 - w_l_base - w_g)
        tot = w_l_base + w_g + w_k
        weights = {'lgbm': round(w_l_base / tot, 2), 'gru': round(w_g / tot, 2), 'kronos': round(w_k / tot, 2)}
        raw = weights['lgbm'] * l_ret + weights['gru'] * g_ret + weights['kronos'] * k_ret
    elif l_ret is not None and k_ret is not None:
        eff_w, raw, agr2 = _adaptive_fusion(lgbm_weight, oos_metrics, l_ret, k_ret)
        weights = {'lgbm': round(eff_w, 2), 'gru': 0.0, 'kronos': round(1.0 - eff_w, 2)}
    elif l_ret is not None and g_ret is not None:
        weights = {'lgbm': 0.72, 'gru': 0.28, 'kronos': 0.0}
        raw = 0.72 * l_ret + 0.28 * g_ret
    elif g_ret is not None and k_ret is not None:
        # LightGBM may be unavailable before a market checkpoint is trained;
        # retain both remaining families instead of silently collapsing to GRU.
        weights = {'lgbm': 0.0, 'gru': 0.50, 'kronos': 0.50}
        raw = 0.50 * g_ret + 0.50 * k_ret
    else:
        only_name, only_val = active[0]
        weights = {'lgbm': 1.0 if only_name == 'lgbm' else 0.0, 'gru': 1.0 if only_name == 'gru' else 0.0, 'kronos': 1.0 if only_name == 'kronos' else 0.0}
        raw = only_val

    votes_up = sum(1 for _, v in active if v >= 0.002)
    votes_dn = sum(1 for _, v in active if v <= -0.002)
    total_m = len(active)
    mult = 1.0
    if total_m >= 3 and (votes_up == 3 or votes_dn == 3):
        agreement = 'unanimous_3of3'
        mult = 1.12
        vote_summary = f'🔥 3/3 三大家族模型全票{"看多" if votes_up == 3 else "看空"}'
    elif total_m >= 2 and votes_up >= 2 and votes_dn == 0:
        agreement = 'aligned'
        mult = 1.06
        vote_summary = f'✓ {votes_up}/{total_m} 主力模型同向看多'
    elif total_m >= 2 and votes_dn >= 2 and votes_up == 0:
        agreement = 'aligned'
        mult = 1.06
        vote_summary = f'✓ {votes_dn}/{total_m} 主力模型同向看空'
    elif votes_up >= 1 and votes_dn >= 1:
        agreement = 'divergent'
        mult = 0.72
        vote_summary = f'⚠️ 模型方向分歧（{votes_up}多 vs {votes_dn}空 · 自动降权）'
    else:
        agreement = 'neutral'
        vote_summary = f'{total_m} 模型温和震荡'

    # Probabilistic Cone Asymmetric Skewness Filter
    skew_mult = 1.0
    if cone and isinstance(cone, dict):
        skew = float(cone.get('upsideDownsideSkew') or 1.0)
        if raw > 0:
            if skew >= 1.85:
                skew_mult = 1.08
            elif skew < 0.75:
                skew_mult = 0.70

    fused = raw * mult * skew_mult
    return fused, weights, agreement, {'up': votes_up, 'down': votes_dn, 'total': total_m, 'summary': vote_summary}, round(skew_mult, 3)


class FusionEngine:
    def __init__(self, kronos, lgbm, gru=None):
        self.kronos = kronos
        self.lgbm = lgbm
        if gru is None:
            try:
                from gru_engine import GRUAlphaEngine
                gru = GRUAlphaEngine()
            except Exception:
                gru = None
        self.gru = gru

    def predict(self, market, symbol, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008):
        market = market.upper()
        lgbm_res = None
        gru_res = None
        kronos_res = None
        feats_df = None
        warnings = []

        if len(bars) >= 65:
            try:
                lgbm_res = self.lgbm.predict_latest(market, bars)
                if lgbm_res is None:
                    warnings.append(f'{market} 市场 LightGBM 模型尚未训练，当前仅使用可用模型')
                else:
                    feats_df = lgbm_res.pop('_feats', None)
            except Exception as exc:
                warnings.append(f'LightGBM 推理异常：{exc}')
        else:
            warnings.append('历史日线不足 65 根，LightGBM 与 AlphaGRU 因子暂未参与')

        if self.gru is not None and len(bars) >= 65:
            try:
                if feats_df is None:
                    from features import alpha158, bars_frame
                    feats_df = alpha158(bars_frame(bars))
                gru_res = self.gru.predict_latest_from_features(market, feats_df)
            except Exception:
                gru_res = None

        if use_kronos:
            try:
                kronos_res = self.kronos.predict_bars(bars, pred_len=horizon, sample_count=5)
            except Exception as exc:
                warnings.append(f'Kronos 推理异常：{exc}')

        if lgbm_res is None and gru_res is None and kronos_res is None:
            raise RuntimeError('AI 三模型均未能生成预测：' + '；'.join(warnings))

        meta = getattr(self.lgbm, '_meta', {}).get(market) or {}
        cone = kronos_res.get('cone') if kronos_res else None
        fused_ret, weights, agreement, votes, skew_mult = _three_family_fusion(
            lgbm_weight,
            meta.get('oosMetrics'),
            l_ret=lgbm_res['expectedReturn'] if lgbm_res else None,
            g_ret=gru_res['expectedReturn'] if gru_res else None,
            k_ret=kronos_res['expectedReturn'] if kronos_res else None,
            cone=cone,
        )

        if agreement == 'divergent':
            warnings.append('多模型家族方向存在分歧，已自动乘以 0.72x 阻尼系数过滤噪音')
        if skew_mult < 1.0:
            warnings.append(f'Kronos 概率锥提示下行尾部风险偏大（赔率偏度 {cone.get("upsideDownsideSkew")}x < 0.75x），已自动下调多头预期')

        active_cnt = sum(x is not None for x in (lgbm_res, gru_res, kronos_res))
        if active_cnt == 3:
            mode = 'tri_fusion'
        elif active_cnt == 2:
            mode = 'fusion'
        elif lgbm_res:
            mode = 'lgbm_only'
        elif gru_res:
            mode = 'gru_only'
        else:
            mode = 'kronos_only'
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
            'votes': votes,
            'skewMultiplier': skew_mult,
            'horizon': horizon,
            'weights': weights,
            'fusedReturn': round(fused_ret, 6),
            'score': score,
            'direction': direction,
            'label': label,
            'thresholds': {'buy': buy_threshold, 'sell': sell_threshold},
            'lgbm': lgbm_res,
            'gru': gru_res,
            'kronos': kronos_res,
            'shapDrivers': (lgbm_res or {}).get('shapDrivers') or [],
            'warnings': warnings,
            'disclaimer': 'AI 模型预测为统计与序列模型输出，不构成收益保证或投资建议；所有交易仍受交易所规则与风控约束。',
        }

    def backtest_signals(self, market, bars, horizon=5, use_kronos=True, lgbm_weight=0.6, buy_threshold=0.008, sell_threshold=-0.008, kronos_stride=5):
        """Produce strictly causal per-bar trading signals for QuantLab's backtest engine."""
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
        signals = [None] * n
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
