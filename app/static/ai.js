'use strict';

async function aiModelPage() {
  const token = state.pageToken;
  $('#content').innerHTML =
    heading(
      'LOCAL AI STRATEGY ENGINE',
      'AI 策略模型 · Kronos + LightGBM Alpha158',
      '本地运行清华大学开源 Kronos-small 金融 K 线基础模型（24.7M）与 Microsoft Qlib Alpha158 因子 LightGBM 排序模型，覆盖 A 股、港股与美股。'
    ) +
    `<div id="ai-status-area"><div class="loading">正在连接本地 AI 模型服务…</div></div>
     <div class="grid">
       <section class="panel">
         <div class="panel-head"><h2>单股实时融合推理</h2><span class="pill">Kronos + Alpha158</span></div>
         <form id="ai-predict-form">
           <div class="form-grid">
             <div class="field"><label for="ai-market">市场</label>
               <select id="ai-market" name="market">
                 <option value="CN">中国 A 股（CN）</option>
                 <option value="HK">香港股票（HK）</option>
                 <option value="US">美国股票（US）</option>
               </select>
             </div>
             ${field('ai-symbol', '股票代码', 'sh600519', 'text', 'required maxlength="20" placeholder="CN: sh600519 / HK: 00700 / US: AAPL"')}
             ${field('ai-horizon', '预测交易日数', 5, 'number', 'min="1" max="20" step="1" required')}
             ${field('ai-weight', 'LightGBM 权重（其余为 Kronos）', 0.6, 'number', 'min="0" max="1" step="0.05" required')}
           </div>
           <div class="form-grid">
             <div class="field"><label for="ai-dataset">或直接选择已导入数据集</label>
               <select id="ai-dataset"><option value="">— 按上方市场与代码实时读取 —</option>${options(state.data)}</select>
             </div>
             <div class="field"><label for="ai-use-kronos">启用 Kronos K 线模型</label>
               <select id="ai-use-kronos" name="useKronos"><option value="1" selected>是（Kronos + LightGBM 融合）</option><option value="0">否（仅 LightGBM Alpha158）</option></select>
             </div>
           </div>
           <div class="error" id="ai-predict-error" role="alert"></div>
           <button class="primary" type="submit">✦ 运行本地 AI 融合预测</button>
         </form>
       </section>
       <section class="panel">
         <h2>模型架构与风险边界</h2>
         <p><strong>1. Kronos-small（零样本 K 线基础模型）</strong>：基于全球 45+ 交易所 120 亿条 K 线预训练，直接对 OHLCV 序列进行自回归预测，输出未来多日收盘路径与预期收益。</p>
         <p><strong>2. LightGBM + Alpha158（横截面因子排序）</strong>：按 Microsoft Qlib 定义计算 158 维量价因子，使用各市场真实公开日线、严格按时间切分（前 80% 训练并留出 5 日隔离期，后 20% 样本外验证）。</p>
         <p><strong>3. 严格无未来函数</strong>：所有回测和实时推理仅使用收盘时点可见的历史日线；回测与自动交易均受交易所涨跌停、T+1、手数、费用与风控约束。</p>
         <div class="notice warn">AI 预测为统计与序列模型输出，历史样本外 IC 不代表未来实盘收益，不构成投资建议。</div>
       </section>
     </div>
     <div id="ai-predict-result"></div>
     <section class="panel">
       <div class="panel-head">
         <h2>横截面 Top-K 组合回测 · Walk-Forward 多模型集成（迷你幻方引擎）</h2>
         <span class="pill">LightGBM + PyTorch GRU · 严格样本外</span>
       </div>
       <p class="sub">按时间滚动重训（每 120 交易日重训一次并留出 5 日隔离期），每日横截面 Rank 归一化 + 波动率/流动性中性化，执行 Top-K / Drop-N 轮动与波动率倒数（Risk Parity）配权，计入佣金、滑点与卖方印花税。运行完成后自动更新最新 Top-K 目标组合供模拟盘自动轮动使用。</p>
       <form id="ai-portfolio-form">
         <div class="form-grid">
           <div class="field"><label for="pf-market">市场股票池</label>
             <select id="pf-market" name="market">
               <option value="CN">中国 A 股核心池（CN）</option>
               <option value="HK">香港核心池（HK）</option>
               <option value="US">美股核心池（US）</option>
             </select>
           </div>
           ${field('pf-topK', '持仓只数（Top-K）', 8, 'number', 'min="2" max="20" step="1" required')}
           ${field('pf-nDrop', '单次最多换出（Drop-N）', 2, 'number', 'min="1" max="10" step="1" required')}
           ${field('pf-rebalance', '调仓周期（交易日）', 15, 'number', 'min="1" max="30" step="1" required')}
           <div class="field"><label for="pf-weighting">组合配权方式</label>
             <select id="pf-weighting" name="weighting">
               <option value="alpha_tilt">⚡ 进攻型高弹性 Alpha 倾斜加权</option>
               <option value="inv_vol" selected>波动率倒数（Risk Parity）</option>
               <option value="equal">等权分配（Equal Weight）</option>
             </select>
             <small class="mode-inline-note" id="pf-weighting-note">波动率倒数：低波动稳健股权重大、高波动妖股权重小，适合追求高夏普与低回撤的机构稳健风。</small>
           </div>
           <div class="field"><label for="pf-useGru">多模型集成</label>
             <select id="pf-useGru" name="useGru">
               <option value="1" selected>LightGBM + PyTorch GRU 双家族集成</option>
               <option value="0">仅 LightGBM Alpha158（更快）</option>
             </select>
             <small class="mode-inline-note">双家族集成融合树模型截面因子与神经网络时序记忆，样本外泛化更稳；纯 LightGBM 训练快约 3 倍。</small>
           </div>
           <div class="field"><label for="pf-neutralize">风格中性化</label>
             <select id="pf-neutralize" name="neutralize">
               <option value="1" selected>开启（波动率 + 流动性中性化）</option>
               <option value="0">关闭（仅横截面 Rank 归一化）</option>
             </select>
             <small class="mode-inline-note">开启中性化可剥离高波动与成交额风格暴露，提纯选股 Alpha；若想纯粹追逐热门高换手龙头可关闭。</small>
           </div>
           ${field('pf-feeBps', '佣金（基点）', 3, 'number', 'min="0" max="50" step="0.5" required')}
           ${field('pf-slipBps', '滑点（基点）', 5, 'number', 'min="0" max="50" step="0.5" required')}
         </div>
         <div class="error" id="ai-portfolio-error" role="alert"></div>
         <button class="primary" type="submit">▷ 运行 Walk-Forward 组合回测并更新 Top-K 排名</button>
       </form>
     </section>
     <div id="ai-portfolio-result"></div>`;

  const pfWeightNotes = {
    alpha_tilt: '⚡ Alpha 倾斜加权：按 AI 预期排名与弹性指数集中重配头部高弹性龙头（单股最高 45%），适合进攻抢收益。',
    inv_vol: '波动率倒数：低波动稳健股权重大、高波动妖股权重小，适合追求高夏普与低回撤的机构稳健风。',
    equal: '等权分配：入选 Top-K 的每只股票平均分配资金（1/K），不偏袒波动率高低，适合作为标准对照。',
  };
  if ($('#pf-weighting')) {
    $('#pf-weighting').onchange = e => {
      const n = $('#pf-weighting-note');
      if (n) n.textContent = pfWeightNotes[e.target.value] || '';
    };
  }
  const loadStatus = async () => {
    try {
      const s = await api('/api/ai/status');
      if (token !== state.pageToken || !$('#ai-status-area')) return;
      const k = s.kronos || {};
      const lgbm = s.lgbm || {};
      const mkts = lgbm.markets || {};
      const tr = lgbm.training || {};
      const marketCard = (code, title) => {
        const info = mkts[code] || {};
        const m = info.meta || {};
        const oos = m.oosMetrics || {};
        return `<div class="panel">
          <div class="panel-head"><h3>${title}（${code}）</h3><span class="badge ${info.trained ? 'confirmed' : 'pending'}">${info.trained ? '已训练' : '未训练'}</span></div>
          ${info.trained ? `
            <p class="sub">全市场覆盖股票 <strong>${m.symbolCount}</strong> 只${m.universeTotal ? '（目录共 ' + m.universeTotal + ' 只）' : ''} · 训练样本 ${m.trainSamples} · 验证样本 ${m.valSamples}</p>
            <p class="sub">验证区间 ${escape(m.valPeriod?.[0] || '—')} 至 ${escape(m.valPeriod?.[1] || '—')}${m.fullMarketRankedCount ? ' · 最新全市场已评分排名 ' + m.fullMarketRankedCount + ' 只' : ''}</p>
            <div class="stats">
              ${stat('样本外 RankIC', oos.dailyRankIc == null ? '—' : oos.dailyRankIc.toFixed(4), '日均截面 RankIC')}
              ${stat('样本外 IC', oos.ic == null ? '—' : oos.ic.toFixed(4), '皮尔逊相关')}
              ${stat('方向准确率', oos.directionalAccuracy == null ? '—' : (oos.directionalAccuracy * 100).toFixed(1) + '%', '5 日涨跌方向')}
            </div>
            <p class="footer-note">训练时间：${escape(m.trainedAt ? new Date(m.trainedAt).toLocaleString('zh-CN') : '—')}</p>
          ` : '<p class="sub">尚未生成该市场模型权重，点击下方按钮使用真实公开历史数据训练。</p>'}
          <button type="button" data-train-market="${code}" ${tr.running ? 'disabled' : ''}>重新训练 ${code} 模型</button>
        </div>`;
      };
      $('#ai-status-area').innerHTML = `
        <section class="panel">
          <div class="panel-head">
            <h2>本地模型服务状态</h2>
            <div>
              <span class="badge ${s.available ? 'confirmed' : 'failed'}">${s.available ? 'AI 服务在线' : 'AI 服务离线'}</span>
              <button type="button" id="ai-train-all" ${!s.available || tr.running ? 'disabled' : ''}>一键训练全部三市场</button>
            </div>
          </div>
          ${s.available ? `
            <div class="stats">
              ${stat('Kronos-small 概率锥', k.loaded ? '已加载（多轨迹采样）' : (k.weightsCached ? '权重已缓存（按需加载）' : '未下载'), `设备 ${k.device || '待加载'} · P10/P50/P90 扇形`)}
              ${stat('LightGBM + TreeSHAP', lgbm.featureCount || 158, 'Qlib Alpha158 + 逐票归因')}
              ${stat('PyTorch AlphaGRU', s.gru ? '三模实时共振就绪' : '按需加载', '15 日深度时序记忆网络')}
              ${stat('训练任务', tr.running ? `训练中 (${tr.total ? Math.round((tr.progress / tr.total) * 100) + '%' : '进行中'})` : '空闲', escape(tr.stage || '等待指令'))}
            </div>
            ${tr.running && tr.total > 0 ? `<div style="margin-top:10px;background:var(--line);border-radius:6px;height:8px;overflow:hidden;"><div style="width:${Math.min(100, Math.round((tr.progress / tr.total) * 100))}%;height:100%;background:var(--primary);transition:width .3s;"></div></div><p class="mini-label" style="margin-top:4px;">进度 ${tr.progress} / ${tr.total} · ${escape(tr.stage || '')}</p>` : ''}
          ` : `<div class="error">无法连接本地 AI 服务（${escape(s.endpoint || '')}）：${escape(s.error || '请确认 .venv-ai 已就绪')}</div>`}
        </section>
        <div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));">
          ${marketCard('CN', '中国 A 股')}
          ${marketCard('HK', '香港股票')}
          ${marketCard('US', '美国股票')}
        </div>`;

      const startTrain = async (market) => {
        try {
          await api('/api/ai/train', 'POST', { market, horizon: 5 });
          toast(`已启动 ${market} LightGBM Alpha158 训练任务，请稍候…`);
          loadStatus();
        } catch (e) {
          toast('启动训练失败：' + e.message);
        }
      };
      if ($('#ai-train-all')) $('#ai-train-all').onclick = () => startTrain('ALL');
      document.querySelectorAll('[data-train-market]').forEach(btn => {
        btn.onclick = () => startTrain(btn.dataset.trainMarket);
      });
      if (tr.running && token === state.pageToken && location.pathname === '/ai') {
        setTimeout(loadStatus, 3000);
      }
    } catch (e) {
      if ($('#ai-status-area')) $('#ai-status-area').innerHTML = `<div class="error">读取 AI 状态失败：${escape(e.message)}</div>`;
    }
  };
  await loadStatus();

  $('#ai-dataset').onchange = () => {
    const id = $('#ai-dataset').value;
    const ds = state.data.find(x => x.id === id);
    if (ds) {
      const [mkt, sym] = ds.symbol.includes(':') ? ds.symbol.split(':', 2) : [ds.market, ds.symbol];
      if (['CN', 'HK', 'US'].includes(mkt)) $('#ai-market').value = mkt;
      $('#ai-symbol').value = sym;
    }
  };

  $('#ai-predict-form').onsubmit = async (event) => {
    event.preventDefault();
    const btn = event.submitter;
    btn.disabled = true;
    btn.textContent = '正在执行 Kronos + LightGBM 推理…';
    $('#ai-predict-error').textContent = '';
    try {
      const dsId = $('#ai-dataset').value;
      const payload = {
        horizon: Number($('#ai-horizon').value),
        lgbmWeight: Number($('#ai-weight').value),
        useKronos: $('#ai-use-kronos').value === '1',
      };
      if (dsId) {
        payload.datasetId = dsId;
      } else {
        payload.market = $('#ai-market').value;
        payload.symbol = $('#ai-symbol').value.trim();
      }
      const res = await api('/api/ai/predict', 'POST', payload);
      renderAIPredictResult(res);
      loadStatus();
    } catch (e) {
      $('#ai-predict-error').textContent = e.message;
    } finally {
      btn.disabled = false;
      btn.textContent = '✦ 运行本地 AI 融合预测';
    }
  };

  $('#ai-portfolio-form').onsubmit = async (event) => {
    event.preventDefault();
    const btn = event.submitter;
    btn.disabled = true;
    btn.textContent = '正在执行 Walk-Forward 滚动训练与组合回测（约 15–40 秒）…';
    $('#ai-portfolio-error').textContent = '';
    try {
      const payload = {
        market: $('#pf-market').value,
        topK: Number($('#pf-topK').value),
        nDrop: Number($('#pf-nDrop').value),
        rebalanceDays: Number($('#pf-rebalance').value),
        weighting: $('#pf-weighting').value,
        useGru: $('#pf-useGru').value === '1',
        neutralize: $('#pf-neutralize').value === '1',
        feeBps: Number($('#pf-feeBps').value),
        slippageBps: Number($('#pf-slipBps').value),
      };
      const res = await api('/api/ai/portfolio/backtest', 'POST', payload);
      renderPortfolioResult(res);
      toast(`${res.market} 组合回测完成（耗时 ${res.elapsedSeconds}s），最新 Top-${res.config.topK} 目标组合已更新。`);
    } catch (e) {
      $('#ai-portfolio-error').textContent = e.message;
    } finally {
      btn.disabled = false;
      btn.textContent = '▷ 运行 Walk-Forward 组合回测并更新 Top-K 排名';
    }
  };
}

function renderPortfolioResult(r) {
  const m = r.metrics;
  $('#ai-portfolio-result').innerHTML = `
    <section class="panel">
      <div class="panel-head">
        <h2>${escape(r.market)} 组合样本外回测报告（${escape(r.oosPeriod[0])} 至 ${escape(r.oosPeriod[1])}）</h2>
        <span class="pill">${r.config.useGru ? 'LightGBM + PyTorch GRU' : 'LightGBM'} · ${r.config.weighting === 'inv_vol' ? '波动率倒数配权' : '等权'}</span>
      </div>
      <div class="stats">
        ${stat('策略年化收益', pct(m.annualReturn), '累计 ' + pct(m.totalReturn), m.annualReturn >= 0 ? 'green' : 'red')}
        ${stat('相对大盘 Alpha', m.indexAnnualAlpha == null ? pct(m.annualAlpha) : pct(m.indexAnnualAlpha), r.indexBenchmark ? `${escape(r.indexBenchmark.name)} 年化 ${pct(m.indexAnnualReturn)} · IR ${m.indexInformationRatio == null ? '—' : m.indexInformationRatio.toFixed(2)}` : '基准年化 ' + pct(m.benchmarkAnnualReturn), (m.indexAnnualAlpha ?? m.annualAlpha) >= 0 ? 'green' : 'red')}
        ${stat('相对股票池 Alpha / IR', `${pct(m.annualAlpha)} / ${m.informationRatio.toFixed(2)}`, `Sharpe ${m.sharpe.toFixed(2)} · 日超额胜率 ${pct(m.excessDailyWinRate)}`)}
        ${stat('最大回撤 / 换手', `${pct(m.maxDrawdown)} / ${m.annualTurnover.toFixed(1)}x`, `超额回撤 ${pct(m.excessMaxDrawdown)} · 均值 RankIC ${m.meanFoldRankIc == null ? '—' : m.meanFoldRankIc.toFixed(4)}`)}
      </div>
      <div class="legend"><span><i></i>AI 组合净值</span><span><i class="gray"></i>${r.indexBenchmark ? escape(r.indexBenchmark.name) + '（真实大盘指数）' : '股票池等权基准'}</span></div>
      <canvas id="portfolio-nav-chart" class="chart" aria-label="组合净值与基准曲线"></canvas>
      <h3>分年度样本外收益拆分</h3>
      <div class="table-scroll">
        <table>
          <thead><tr><th>年份</th><th>交易日</th><th>组合收益</th><th>基准收益</th><th>超额 Alpha</th></tr></thead>
          <tbody>${r.yearly.map(y => `<tr><td>${escape(y.year)}</td><td>${y.days}</td><td class="${y.portfolioReturn >= 0 ? 'green' : 'red'}">${pct(y.portfolioReturn)}</td><td>${pct(y.benchmarkReturn)}</td><td class="${y.excessReturn >= 0 ? 'green' : 'red'}"><strong>${pct(y.excessReturn)}</strong></td></tr>`).join('')}</tbody>
        </table>
      </div>
      <h3>最新一期 Top-${r.config.topK} 目标持仓与权重（已同步至模拟盘自动轮动${r.config.fundamentalEnhancedCount ? ` · 含 ${r.config.fundamentalEnhancedCount} 只基本面质量融合` : ''}）</h3>
      <div class="table-scroll">
        <table>
          <thead><tr><th>排名</th><th>代码</th><th>综合评分</th><th>AI 集成</th><th>基本面质量</th><th>LightGBM</th><th>PyTorch GRU</th><th>20 日波动率</th><th>目标权重</th></tr></thead>
          <tbody>${r.latestPortfolio.map(x => `<tr><td>#${x.rank}</td><td><strong>${escape(x.symbol)}</strong> <span class="mini-label">${escape(x.ticker)}</span></td><td><strong>${x.ensembleScore.toFixed(1)}</strong></td><td>${(x.aiScore ?? x.ensembleScore).toFixed(1)}</td><td>${x.fundamentalScore == null ? '—' : x.fundamentalScore.toFixed(1)}</td><td>${(x.lgbmPred * 100).toFixed(2)}%</td><td>${x.gruPred == null ? '—' : (x.gruPred * 100).toFixed(2) + '%'}</td><td>${x.vol20 == null ? '—' : (x.vol20 * 100).toFixed(2) + '%'}</td><td><strong>${(x.targetWeight * 100).toFixed(1)}%</strong></td></tr>`).join('')}</tbody>
        </table>
      </div>
      <h3>Walk-Forward 滚动训练窗口明细</h3>
      <div class="table-scroll">
        <table>
          <thead><tr><th>窗口</th><th>训练截止日</th><th>样本外区间</th><th>训练/测试样本</th><th>集成 RankIC</th><th>LGBM RankIC</th><th>GRU RankIC</th></tr></thead>
          <tbody>${r.folds.map(f => `<tr><td>Fold ${f.fold}</td><td>${escape(f.trainEnd)}</td><td>${escape(f.testPeriod[0])} ~ ${escape(f.testPeriod[1])}</td><td>${f.trainSamples} / ${f.testSamples}</td><td><strong>${f.ensembleRankIc == null ? '—' : f.ensembleRankIc.toFixed(4)}</strong></td><td>${f.lgbmRankIc == null ? '—' : f.lgbmRankIc.toFixed(4)}</td><td>${f.gruRankIc == null ? '—' : f.gruRankIc.toFixed(4)}</td></tr>`).join('')}</tbody>
        </table>
      </div>
      <p class="footer-note">${escape(r.disclaimer || '')} · 本次耗时 ${r.elapsedSeconds}s · 股票池 ${r.universeSize} 只</p>
    </section>`;
  plot($('#portfolio-nav-chart'), r.curve.map(c => ({ date: c.date, equity: c.portfolio * 100, benchmark: (c.index ?? c.benchmark) * 100 })));
}

function plotProbabilisticCone(canvas, k) {
  if (!canvas || !k?.path?.length) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 720;
  const h = 230;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  canvas.style.height = h + 'px';
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const baseClose = Number(k.lastClose || k.path[0].close || 1);
  const pts = [
    { label: k.lastDate || 'T0', p10: baseClose, p50: baseClose, p90: baseClose },
    ...k.path.map(p => ({
      label: p.date,
      p10: Number(p.p10 ?? p.low ?? p.close),
      p50: Number(p.p50 ?? p.close),
      p90: Number(p.p90 ?? p.high ?? p.close),
    })),
  ];
  const vals = pts.flatMap(p => [p.p10, p.p50, p.p90]);
  const lo = Math.min(...vals) * 0.994;
  const hi = Math.max(...vals) * 1.006;
  const span = Math.max(1e-6, hi - lo);
  const padL = 58, padR = 22, padT = 18, padB = 28;
  const xAt = i => padL + (i / Math.max(1, pts.length - 1)) * (w - padL - padR);
  const yAt = v => padT + (1 - (v - lo) / span) * (h - padT - padB);

  // Reference baseline
  ctx.strokeStyle = 'rgba(148,163,184,0.35)';
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(padL, yAt(baseClose));
  ctx.lineTo(w - padR, yAt(baseClose));
  ctx.stroke();
  ctx.setLineDash([]);

  // P10-P90 Shaded Fan Cone
  ctx.fillStyle = 'rgba(37, 99, 235, 0.16)';
  ctx.beginPath();
  pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(p.p90)); else ctx.lineTo(xAt(i), yAt(p.p90)); });
  for (let i = pts.length - 1; i >= 0; i--) ctx.lineTo(xAt(i), yAt(pts[i].p10));
  ctx.closePath();
  ctx.fill();

  // P90 & P10 dashed bounds
  const drawBound = (key, color) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    ctx.setLineDash([5, 3]);
    ctx.beginPath();
    pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(p[key])); else ctx.lineTo(xAt(i), yAt(p[key])); });
    ctx.stroke();
    ctx.setLineDash([]);
  };
  drawBound('p90', '#10b981');
  drawBound('p10', '#ef4444');

  // P50 Median Trajectory
  ctx.strokeStyle = '#2563eb';
  ctx.lineWidth = 2.6;
  ctx.beginPath();
  pts.forEach((p, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(p.p50)); else ctx.lineTo(xAt(i), yAt(p.p50)); });
  ctx.stroke();

  ctx.fillStyle = '#64748b';
  ctx.font = '11px system-ui, sans-serif';
  ctx.fillText(hi.toFixed(2), 6, padT + 6);
  ctx.fillText(baseClose.toFixed(2), 6, yAt(baseClose) + 4);
  ctx.fillText(lo.toFixed(2), 6, h - padB);
  ctx.fillText(pts[0].label, padL, h - 8);
  ctx.fillText(pts[pts.length - 1].label, Math.max(padL + 60, w - padR - 68), h - 8);
}

function renderAIPredictResult(r) {
  const dirColor = r.direction === 'up' ? 'green' : r.direction === 'down' ? 'red' : '';
  const k = r.kronos;
  const l = r.lgbm;
  const g = r.gru;
  const cone = k?.cone;
  const votes = r.votes || {};
  const shap = r.shapDrivers || l?.shapDrivers || [];
  $('#ai-predict-result').innerHTML = `
    <section class="panel">
      <div class="panel-head">
        <h2>${escape(r.market)}:${escape(r.symbol)} · 三模实时共振 & 概率锥归因报告</h2>
        <div>
          ${votes.summary ? `<span class="pill" style="margin-right:6px">🗳️ ${escape(votes.summary)}</span>` : ''}
          <span class="badge ${r.direction === 'up' ? 'confirmed' : r.direction === 'down' ? 'failed' : 'pending'}">${escape(r.label)}</span>
        </div>
      </div>
      <div class="stats">
        ${stat('三模融合评分', r.score.toFixed(1) + ' / 100', `模式 ${r.mode} · 权重 L${r.weights.lgbm}/G${r.weights.gru ?? 0}/K${r.weights.kronos}`, dirColor)}
        ${stat(`融合预测 ${r.horizon} 日收益`, pct(r.fusedReturn), `偏度修正系数 ${(r.skewMultiplier ?? 1).toFixed(2)}x`, dirColor)}
        ${stat('LightGBM Alpha158', l ? pct(l.expectedReturn) : '未参与', l ? `评分 ${l.score} · TreeSHAP 已解算` : '需训练或日线≥65')}
        ${stat('PyTorch AlphaGRU', g ? pct(g.expectedReturn) : '未参与', g ? `评分 ${g.score} · 15日时序深度记忆` : '按需热启动')}
      </div>
      ${cone ? `
        <div class="stats" style="margin-top:10px">
          ${stat('Kronos P10 悲观下沿', pct(cone.p10Return), '90% 置信下界防尾部踩踏', cone.p10Return >= 0 ? 'green' : 'red')}
          ${stat('Kronos P50 中位路径', pct(cone.p50Return), `多轨迹采样 (${cone.sampleCount || 5} 条)`, cone.p50Return >= 0 ? 'green' : 'red')}
          ${stat('Kronos P90 乐观上沿', pct(cone.p90Return), `分歧离散度 ${cone.dispersionPct}%`, cone.p90Return >= 0 ? 'green' : 'red')}
          ${stat('上下行赔率偏度 (Skew)', cone.upsideDownsideSkew + 'x', cone.upsideDownsideSkew >= 1.5 ? '🔥 正向高赔率肥尾（加分）' : (cone.upsideDownsideSkew < 0.8 ? '⚠️ 下行肥尾陷阱（自动降权）' : '均衡赔率分布'), cone.upsideDownsideSkew >= 1.3 ? 'green' : (cone.upsideDownsideSkew < 0.8 ? 'red' : ''))}
        </div>
        <h3 style="margin-top:14px">📐 Kronos-small P10 / P50 / P90 概率锥扇形图（实线 P50 中位 · 绿虚线 P90 上沿 · 红虚线 P10 下沿）</h3>
        <canvas id="ai-cone-chart" class="chart" aria-label="Kronos 概率锥扇形预测图"></canvas>
      ` : ''}
      ${r.warnings?.length ? `<div class="notice warn">${r.warnings.map(escape).join('；')}</div>` : ''}
      ${shap.length ? `
        <h3>🔍 单票 TreeSHAP 驱动因子可解释性归因（这只票为什么${r.direction === 'up' ? '看多' : (r.direction === 'down' ? '看空' : '中性')}？）</h3>
        <div class="table-scroll">
          <table>
            <thead><tr><th>因子代码 & 金融含义</th><th>当前截面值</th><th>单票 SHAP 收益贡献</th><th>多空推力条</th></tr></thead>
            <tbody>${shap.map(d => {
              const maxAbs = Math.max(0.0005, ...shap.map(x => Math.abs(x.shap || 0)));
              const barW = Math.min(100, Math.round((Math.abs(d.shap || 0) / maxAbs) * 100));
              const isPos = (d.shap || 0) >= 0;
              return `<tr>
                <td><strong>${escape(d.label || d.name)}</strong> <code class="mini-label">${escape(d.name)}</code></td>
                <td class="mono">${d.value == null ? '—' : d.value}</td>
                <td class="${isPos ? 'green' : 'red'}"><strong>${isPos ? '+' : ''}${((d.shap || 0) * 100).toFixed(2)}%</strong></td>
                <td style="min-width:150px"><div style="background:var(--line);border-radius:4px;height:8px;overflow:hidden"><div style="width:${barW}%;height:100%;background:${isPos ? '#10b981' : '#ef4444'}"></div></div></td>
              </tr>`;
            }).join('')}</tbody>
          </table>
        </div>
      ` : ''}
      ${k?.path?.length ? `
        <h3>Kronos-small 未来 ${k.horizon} 个交易日逐日分位路径（基准收盘 ${money(k.lastClose)} · ${escape(k.lastDate)}）</h3>
        <div class="table-scroll">
          <table>
            <thead><tr><th>预测日期</th><th>P10 下沿</th><th>P50 中位收盘</th><th>P90 上沿</th><th>最高 / 最低</th><th>中位相对涨跌</th></tr></thead>
            <tbody>${k.path.map(p => {
              const mid = p.p50 ?? p.close;
              const chg = k.lastClose ? (mid / k.lastClose - 1) : 0;
              return `<tr><td>${escape(p.date)}</td><td class="red">${money(p.p10 ?? p.low)}</td><td><strong>${money(mid)}</strong></td><td class="green">${money(p.p90 ?? p.high)}</td><td>${money(p.high)} / ${money(p.low)}</td><td class="${chg >= 0 ? 'green' : 'red'}">${pct(chg)}</td></tr>`;
            }).join('')}</tbody>
          </table>
        </div>
      ` : ''}
      <p class="footer-note">${escape(r.disclaimer || '')}</p>
    </section>`;
  if (cone && $('#ai-cone-chart')) plotProbabilisticCone($('#ai-cone-chart'), k);
}
