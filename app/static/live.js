'use strict';
const liveEngineState = {
  tab: 'futures',
  interval: '15m',
  radar: [],
  btcMacro: null,
  squeezeAlerts: [],
  fAccounts: [],
  fCreds: [],
  selectedAccountId: null,
  qCreds: [],
  qBindings: [],
  qStatus: null,
  qReconcile: null,
  selectedQCredId: null,
  twapPlans: [],
  fStream: null,
  fStreamAccId: null,
};

window.addEventListener('workspace-reset', () => {
  liveEngineState.fStream?.close();
  Object.assign(liveEngineState, {
    tab: 'futures', interval: '15m', radar: [], btcMacro: null, squeezeAlerts: [], fAccounts: [], fCreds: [],
    selectedAccountId: null, qCreds: [], qBindings: [], qStatus: null, qReconcile: null, selectedQCredId: null,
    twapPlans: [], fStream: null, fStreamAccId: null,
  });
});

async function liveEnginePage() {
  const token = state.pageToken;
  $('#content').innerHTML =
    heading(
      'ALL-OFFENSE · ALL-DEFENSE PRO EXECUTION SUITE',
      '⚡ 合约与实盘狂暴引擎',
      '全攻全守顶配体系：BTC 龙头联动闸门 · 负费率轧空/多杀多瀑布狙击 · 8h 资金费引擎 · TWAP 算法拆单减滑点 · MiniQMT/币安双向持仓对账自愈。'
    ) +
    `<div class="tabs" style="margin-bottom:16px">
      <button type="button" data-live-tab="futures" class="${liveEngineState.tab === 'futures' ? 'selected' : ''}">🔥 币安永续合约（L2盘口 · 半凯利 · 7×24h滚仓）</button>
      <button type="button" data-live-tab="arb" class="${liveEngineState.tab === 'arb' ? 'selected' : ''}">⚖️ 费率收租 & 配对统计套利（横盘提款机）</button>
      <button type="button" data-live-tab="qmt" class="${liveEngineState.tab === 'qmt' ? 'selected' : ''}">🇨🇳 A 股迅投 MiniQMT 实盘与双向对账</button>
      <button type="button" data-live-tab="twap" class="${liveEngineState.tab === 'twap' ? 'selected' : ''}">⏱️ TWAP 智能算法拆单</button>
    </div>
    <div id="live-engine-body"><div class="loading">正在连接实时引擎…</div></div>`;

  document.querySelectorAll('[data-live-tab]').forEach(btn => {
    btn.onclick = () => {
      liveEngineState.tab = btn.dataset.liveTab;
      document.querySelectorAll('[data-live-tab]').forEach(b => b.classList.toggle('selected', b.dataset.liveTab === liveEngineState.tab));
      if (liveEngineState.tab === 'futures') renderFuturesTab(token);
      else if (liveEngineState.tab === 'arb') renderArbTab(token);
      else if (liveEngineState.tab === 'qmt') renderQmtTab(token);
      else renderTwapTab(token);
    };
  });

  if (liveEngineState.tab === 'futures') await renderFuturesTab(token);
  else if (liveEngineState.tab === 'arb') await renderArbTab(token);
  else if (liveEngineState.tab === 'qmt') await renderQmtTab(token);
  else await renderTwapTab(token);
}

async function renderFuturesTab(token) {
  const host = $('#live-engine-body');
  if (!host) return;
  try {
    const [radarRes, accRes, credRes] = await Promise.all([
      api('/api/futures/radar?interval=' + encodeURIComponent(liveEngineState.interval)),
      api('/api/futures/accounts'),
      api('/api/futures/credentials'),
    ]);
    if (token !== state.pageToken || liveEngineState.tab !== 'futures' || !$('#live-engine-body')) return;
    liveEngineState.radar = radarRes.pairs || [];
    liveEngineState.wsStream = radarRes.wsStream || null;
    liveEngineState.btcMacro = radarRes.btcMacro || null;
    liveEngineState.squeezeAlerts = radarRes.squeezeAlerts || [];
    liveEngineState.fAccounts = accRes.accounts || [];
    liveEngineState.fCreds = credRes.credentials || [];
    if (!liveEngineState.selectedAccountId || !liveEngineState.fAccounts.some(a => a.id === liveEngineState.selectedAccountId)) {
      liveEngineState.selectedAccountId = liveEngineState.fAccounts[0]?.id || null;
    }
  } catch (e) {
    if ($('#live-engine-body')) $('#live-engine-body').innerHTML = empty('加载币安合约引擎失败：' + e.message);
    return;
  }

  const acc = liveEngineState.fAccounts.find(a => a.id === liveEngineState.selectedAccountId) || null;
  const isMainnet = acc?.mode === 'mainnet';
  const ana = acc?.analytics || {};
  const sz = ana.sizing || { multiplier: 1.0, label: '标准火力 1.00x', regime: 'normal' };
  const modeBadge = m => m === 'mainnet' ? '<span class="badge failed">实盘 MAINNET</span>' : (m === 'testnet' ? '<span class="badge waiting_confirmation">币安 TESTNET</span>' : '<span class="badge confirmed">本机零门槛仿真</span>');

  host.innerHTML = `
    <div class="notice warn">
      <strong>高杠杆衍生品风险提示</strong>：永续合约支持 1x–50x 杠杆与双向做多/做空，高收益伴随强平风险。建议先在「本机零门槛仿真」或「币安 Testnet」验证参数；实盘主网（Mainnet）每次开仓、全平或启动自动滚仓均强制要求输入 <code>CONFIRM</code> 二次确认。
    </div>

    <div class="grid">
      <section class="panel">
        <div class="panel-head">
          <h2>1. 合约交易账户</h2>
          <div class="toolbar" style="margin:0">
            ${acc ? modeBadge(acc.mode) : ''}
            ${acc ? `<button type="button" id="f-reconcile-btn" title="与币安柜台实时比对并校准持仓和保证金余额">🔄 双向对账校准</button>` : ''}
            ${acc ? `<button type="button" class="btn-nuclear" id="f-panic-flatten" title="停止7x24h滚仓、撤销全部条件挂单并市价全平所有仓位">🚨 一键核按钮全平</button>` : ''}
          </div>
        </div>
        ${liveEngineState.fAccounts.length ? `
          <div class="field">
            <label for="f-acc-select">切换当前合约账户</label>
            <select id="f-acc-select">
              ${liveEngineState.fAccounts.map(a => `<option value="${escape(a.id)}" ${a.id === acc?.id ? 'selected' : ''}>${escape(a.name)} · ${a.mode.toUpperCase()} · ${a.leverage}x · 净值 ${money(a.equity)} USDT</option>`).join('')}
            </select>
          </div>
        ` : '<p class="sub">尚未创建合约账户。可直接创建「本机仿真账户」（无需任何 API 密钥，实时接入币安合约盘口体验多空杠杆滚仓），或绑定 Testnet / 实盘密钥。</p>'}
        <details style="margin-top:10px" ${!liveEngineState.fAccounts.length ? 'open' : ''}>
          <summary style="cursor:pointer;font-weight:600">+ 新建合约账户（仿真 / Testnet / 实盘）</summary>
          <form id="f-create-acc-form" style="margin-top:10px">
            <div class="form-grid">
              ${field('f-acc-name', '账户名称', '全攻全守 5x 滚仓号', 'text', 'required maxlength="60"')}
              <div class="field">
                <label for="f-acc-mode">运行环境</label>
                <select id="f-acc-mode" name="mode">
                  <option value="paper" selected>本机实时仿真（无需 API Key）</option>
                  <option value="testnet">币安模拟盘（Testnet）</option>
                  <option value="mainnet">币安合约实盘（Mainnet）</option>
                </select>
                <small class="mode-inline-note" id="f-acc-mode-note">本机实时仿真：零门槛免配 API Key，直接用币安真实标记价与费率体验 1x~50x 多空滚仓，新手或调参首选。</small>
              </div>
              ${field('f-acc-lev', '默认杠杆倍数（x）', 5, 'number', 'min="1" max="50" step="1" required')}
              ${field('f-acc-cash', '初始保证金（USDT）', 10000, 'number', 'min="50" max="10000000" required')}
              <div class="field">
                <label for="f-acc-cred">绑定币安 API 密钥（仅 Testnet/实盘需选）</label>
                <select id="f-acc-cred" name="credentialId">
                  <option value="">— 本机仿真无需密钥 —</option>
                  ${liveEngineState.fCreds.map(c => `<option value="${escape(c.id)}">${escape(c.name)} (${c.mode.toUpperCase()} · ${escape(c.apiKeyMasked)})</option>`).join('')}
                </select>
              </div>
            </div>
            <div class="error" id="f-create-acc-err"></div>
            <button class="primary" type="submit">创建合约账户</button>
          </form>
        </details>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h2>2. 币安 API 密钥保险箱</h2>
          <span class="pill">SQLCipher 加密 · 脱敏展示</span>
        </div>
        ${liveEngineState.fCreds.length ? `
          <div class="table-scroll" style="max-height:140px">
            <table>
              <thead><tr><th>名称</th><th>环境</th><th>API Key</th><th>Secret</th></tr></thead>
              <tbody>
                ${liveEngineState.fCreds.map(c => `<tr><td><strong>${escape(c.name)}</strong></td><td>${escape(c.mode.toUpperCase())}</td><td class="mono">${escape(c.apiKeyMasked)}</td><td class="mono">${escape(c.secretMasked)}</td></tr>`).join('')}
              </tbody>
            </table>
          </div>
        ` : '<p class="sub">暂未录入币安密钥。若仅使用本机实时仿真可跳过；如需连接 demo-fapi.binance.com 或 fapi.binance.com 请在下方添加。</p>'}
        <details style="margin-top:10px">
          <summary style="cursor:pointer;font-weight:600">+ 录入币安合约 API Key / Secret</summary>
          <form id="f-cred-form" style="margin-top:10px">
            <div class="form-grid">
              ${field('fc-name', '密钥备注名', 'testnet-dev', 'text', 'required maxlength="50"')}
              <div class="field"><label for="fc-mode">环境</label><select id="fc-mode"><option value="testnet">Testnet (demo-fapi.binance.com)</option><option value="mainnet">Mainnet (fapi.binance.com)</option></select></div>
              ${field('fc-key', 'API Key', '', 'password', 'required autocomplete="off" placeholder="输入 Binance API Key"')}
              ${field('fc-sec', 'Secret Key', '', 'password', 'required autocomplete="off" placeholder="输入 Secret Key（加密落盘）"')}
            </div>
            <div class="error" id="f-cred-err"></div>
            <button type="submit">加密保存密钥</button>
          </form>
        </details>
      </section>
    </div>

    ${acc ? `
      <div class="stats" style="margin-top:14px">
        ${stat('账户动态总权益', money(acc.equity) + ' USDT', (acc.totalReturnPct >= 0 ? '+' : '') + acc.totalReturnPct.toFixed(2) + '% 累计收益率', acc.totalReturnPct >= 0 ? 'green' : 'red')}
        ${stat('钱包余额 / 可用保证金', money(acc.wallet_balance) + ' / ' + money(acc.availableBalance), '已用保证金 ' + money(acc.usedMargin) + ' U · 累计资金费 ' + ((acc.totalFundingAccrued || 0) >= 0 ? '+' : '') + Number(acc.totalFundingAccrued || 0).toFixed(3) + ' U')}
        ${stat('未实现浮动盈亏', (acc.unrealizedPnl >= 0 ? '+' : '') + money(acc.unrealizedPnl) + ' USDT', acc.positions.length + ' 个活跃合约仓位 · ' + acc.leverage + 'x 杠杆', acc.unrealizedPnl >= 0 ? 'green' : 'red')}
        ${stat('半凯利火力 & 盈亏比', escape(sz.label), 'Half-Kelly ' + (sz.halfKellyPct ?? '—') + '% · 盈亏比 ' + (ana.profitFactor == null ? '—' : ana.profitFactor) + ' · MFE ' + (ana.tradeDoctor?.avgMfePct == null ? '—' : '+' + ana.tradeDoctor.avgMfePct + '%'))}
      </div>
      ${ana.tradeDoctor?.sampleCount ? `<div class="notice" style="margin-top:8px"><strong>🩺 MFE/MAE 交易医生极值复盘（${ana.tradeDoctor.sampleCount} 笔平仓）：</strong>${escape(ana.tradeDoctor.diagnosis)}</div>` : ''}

      <section class="panel">
        <div class="panel-head">
          <h2>⚡ 全攻全守 7×24h 自动多空滚仓控制（${escape(acc.name)}）</h2>
          <span class="badge ${acc.autopilotEnabled ? 'confirmed' : 'pending'}">${acc.autopilotEnabled ? '7×24h 巡航中' : '未开启'}</span>
        </div>
        <form id="f-auto-form">
          <div class="form-grid">
            <div class="field"><label for="fa-interval">信号 K 线周期</label>
              <select id="fa-interval">
                ${['5m', '15m', '1h', '4h'].map(iv => `<option value="${iv}" ${acc.config.interval === iv ? 'selected' : ''}>${iv}</option>`).join('')}
              </select>
            </div>
            ${field('fa-leverage', '账户杠杆倍数（x）', acc.leverage, 'number', 'min="1" max="50" step="1" required')}
            ${field('fa-entryScore', '点火信号最低分（52-92）', acc.config.entryScore, 'number', 'min="52" max="92" step="0.5" required')}
            ${field('fa-marginPct', '基准单仓保证金占比（%）', acc.config.marginPct, 'number', 'min="5" max="60" step="1" required')}
            ${field('fa-maxPositions', '最多同时持仓品种数', acc.config.maxPositions, 'number', 'min="1" max="6" step="1" required')}
            ${field('fa-stopLossRoePct', '单笔冷血止损红线（ROE %）', acc.config.stopLossRoePct, 'number', 'min="2" max="25" step="0.5" required')}
            ${field('fa-atrStopMult', 'ATR 破位斩仓倍数', acc.config.atrStopMult, 'number', 'min="0.8" max="4" step="0.1" required')}
            ${field('fa-maxDrawdownPct', '账户总回撤熔断线（%）', acc.config.maxDrawdownPct, 'number', 'min="5" max="50" step="1" required')}
            <div class="field"><label for="fa-scaleout">阶梯分批止盈（首目标锁半仓）</label>
              <select id="fa-scaleout"><option value="1" ${acc.config.scaleOutEnabled !== false ? 'selected' : ''}>开启（涨超 2.2x ATR 先平 50% 锁利，留底仓零风险）</option><option value="0" ${acc.config.scaleOutEnabled === false ? 'selected' : ''}>关闭（全仓进出）</option></select>
              <small class="mode-inline-note">解决坐过山车与过早下车矛盾：先落袋一半利润，剩余半仓保本博翻倍行情。</small>
            </div>
            <div class="field"><label for="fa-pyramid">浮盈顺势滚仓加码</label>
              <select id="fa-pyramid"><option value="1" ${acc.config.pyramidEnabled ? 'selected' : ''}>开启（浮盈达 1.5x ATR 自动顺势滚仓 1 次）</option><option value="0" ${!acc.config.pyramidEnabled ? 'selected' : ''}>关闭</option></select>
              <small class="mode-inline-note">仅在底仓脱离成本走出强趋势时用利润顺势加码 45%，自动上移保本护盾。</small>
            </div>
            <div class="field"><label for="fa-short">双向多空权限</label>
              <select id="fa-short"><option value="1" ${acc.config.allowShort ? 'selected' : ''}>多空全开（暴涨做多 + 暴跌做空）</option><option value="0" ${!acc.config.allowShort ? 'selected' : ''}>仅做多</option></select>
              <small class="mode-inline-note">多空全开可在瀑布暴跌行情中自动反手做空获利；强牛单边市可切为仅做多。</small>
            </div>
            <div class="field"><label for="fa-voltarget">ATR 波动率恒定动态杠杆</label>
              <select id="fa-voltarget"><option value="1" ${acc.config.volTargetEnabled !== false ? 'selected' : ''}>开启（低波龙头自动稳杠，高波妖币自动降杠锁死 1R 风险）</option><option value="0" ${acc.config.volTargetEnabled === false ? 'selected' : ''}>关闭（所有币种固定同一杠杆）</option></select>
            </div>
            <div class="field"><label for="fa-execstyle">报单手续费优化模式</label>
              <select id="fa-execstyle"><option value="maker_priority" ${acc.config.executionStyle === 'maker_priority' ? 'selected' : ''}>Post-Only 挂单优先（Maker 1.5bps 省60%+手续费）</option><option value="taker_instant" ${acc.config.executionStyle !== 'maker_priority' ? 'selected' : ''}>市价闪电吃单（Taker 4.0bps 零延迟成交）</option></select>
            </div>
            <div class="field"><label for="fa-hardstop">🔒 交易所原生断网硬止损 (STOP_MARKET)</label>
              <select id="fa-hardstop"><option value="1" ${acc.config.exchangeHardStopEnabled !== false ? 'selected' : ''}>开启（开仓同步挂载币安柜台级硬止损，断电断网亦防插针爆仓）</option><option value="0" ${acc.config.exchangeHardStopEnabled === false ? 'selected' : ''}>关闭（仅依赖本机轮询止损）</option></select>
            </div>
            ${isMainnet ? field('fa-confirm', '实盘解锁口令（输入 CONFIRM）', '', 'text', 'placeholder="实盘开启必须填 CONFIRM"') : ''}
          </div>
          <div class="toolbar">
            <button type="submit">保存策略参数</button>
            <button type="button" class="primary" id="fa-start" ${acc.autopilotEnabled ? 'disabled' : ''}>⚡ 开启 7×24h 全攻全守自动滚仓</button>
            <button type="button" id="fa-stop" ${!acc.autopilotEnabled ? 'disabled' : ''}>停止自动滚仓</button>
          </div>
          <div class="error" id="fa-err"></div>
        </form>
      </section>

      ${(acc.equityHistory || []).length >= 2 ? `
        <section class="panel">
          <div class="panel-head"><h2>📈 合约账户 7×24h 实时净值曲线（${acc.equityHistory.length} 个采样点）</h2><span class="pill">SSE 实时推送</span></div>
          <canvas id="f-acc-equity-chart" class="chart" aria-label="合约账户实时净值曲线"></canvas>
        </section>
      ` : ''}

      <div class="grid">
        <section class="panel">
          <div class="panel-head"><h2>当前合约持仓（${acc.positions.length}）</h2>${isMainnet ? field('f-manual-confirm', '实盘操作口令', '', 'text', 'placeholder="输入 CONFIRM 后点击平仓/下单"') : ''}</div>
          ${acc.positions.length ? `
            <div class="table-scroll">
              <table>
                <thead><tr><th>合约标的</th><th>方向 / 杠杆</th><th>数量 / 保证金</th><th>均价 / 标记价</th><th>强平价</th><th>状态</th><th>浮动盈亏 (ROE)</th><th>闪电战术操作</th></tr></thead>
                <tbody>
                  ${acc.positions.map(p => `<tr>
                    <td><strong>${escape(p.symbol)}</strong><div class="mini-label">${escape(p.name)}</div></td>
                    <td><span class="badge ${p.side === 'LONG' ? 'confirmed' : 'failed'}">${p.side === 'LONG' ? '做多' : '做空'} ${p.leverage}x</span></td>
                    <td>${p.quantity}<div class="mini-label">${money(p.margin)}U</div></td>
                    <td>${p.entry_price}<div class="mini-label">现 ${p.markPrice}</div></td>
                    <td class="red">${p.liquidationPrice}${p.hardStopPrice ? `<div class="mini-label"><span class="green">🔒 硬止损 ${p.hardStopPrice}</span></div>` : ''}</td>
                    <td><div class="mini-label">滚仓 ${p.pyramid_count}次 · ${p.scale_out_stage ? '已锁半仓✓' : '满编'}<br>资金费 ${(p.fundingAccrued >= 0 ? '+' : '') + Number(p.fundingAccrued || 0).toFixed(3)}U ${p.adverseFundingWarning ? '<b class="red">⚠️逆向高费率</b>' : ''}</div></td>
                    <td class="${p.unrealizedPnl >= 0 ? 'green' : 'red'}"><strong>${p.unrealizedPnl >= 0 ? '+' : ''}${money(p.unrealizedPnl)} U</strong><div class="mini-label">${p.roePct >= 0 ? '+' : ''}${p.roePct}% ROE</div></td>
                    <td>
                      <button type="button" data-f-be="${escape(p.symbol)}" title="将止损一键锁死在开仓成本线之上">🛡️保本</button>
                      <button type="button" data-f-half="${escape(p.symbol)}" title="平掉50%仓位落袋锁利">减半</button>
                      <button type="button" data-f-rev="${escape(p.symbol)}" title="平掉当前仓位并反手同保证金开反向单">⇄反手</button>
                      <button type="button" data-f-close="${escape(p.symbol)}" title="市价全平">全平</button>
                    </td>
                  </tr>`).join('')}
                </tbody>
              </table>
            </div>
          ` : empty('当前暂无合约持仓。可在下方庄家订单流雷达一键开多/开空，或预埋条件挂单。')}
        </section>

        <section class="panel">
          <div class="panel-head"><h2>🎯 合约条件预埋挂单狙击</h2><span class="pill">7×24h 秒级触发</span></div>
          <form id="f-cond-form">
            <div class="form-grid">
              <div class="field"><label for="fco-sym">合约品种</label>
                <select id="fco-sym">${liveEngineState.radar.map(r => `<option value="${escape(r.symbol)}">${escape(r.symbol)} (现价 ${r.markPrice})</option>`).join('')}</select>
              </div>
              <div class="field"><label for="fco-type">触发条件类型</label>
                <select id="fco-type">
                  <option value="breakout_long">向上突破追多 (Mark ≥ 触发价)</option>
                  <option value="limit_long">回踩支撑低吸做多 (Mark ≤ 触发价)</option>
                  <option value="breakout_short">向下破位追空 (Mark ≤ 触发价)</option>
                  <option value="limit_short">反弹压力位埋伏做空 (Mark ≥ 触发价)</option>
                  <option value="close_tp_long">多单目标止盈平仓 (Mark ≥)</option>
                  <option value="close_sl_long">多单破位止损平仓 (Mark ≤)</option>
                </select>
              </div>
              ${field('fco-trig', '触发标记价格', liveEngineState.radar[0]?.markPrice || 60000, 'number', 'step="any" required')}
              ${field('fco-margin', '开仓保证金 USDT（平仓单可留空）', 1000, 'number', 'min="10" step="10"')}
            </div>
            <div class="error" id="fco-err"></div>
            <button type="submit">🎯 提交合约条件挂单</button>
          </form>
          ${(acc.conditionalOrders || []).length ? `
            <div class="pro-cond-list">
              ${acc.conditionalOrders.slice(0, 8).map(c => `<div class="pro-cond-item"><div><strong>${escape(c.symbol)}</strong> · ${escape(c.order_type)} @ <b>${c.trigger_price}</b><div class="mini-label">状态：${escape(c.status)}</div></div>${c.status === 'open' ? `<button type="button" data-fco-cancel="${escape(c.id)}">撤单</button>` : ''}</div>`).join('')}
            </div>
          ` : '<p class="footer-note">尚无预埋条件单。设好突破/回踩关键点位后无需熬夜盯盘。</p>'}
        </section>
      </div>
    ` : ''}

    <section class="panel">
      <div class="panel-head">
        <h2>📡 币安永续合约 · 庄家订单流与 AI 多空点火雷达（${escape(liveEngineState.interval)}）</h2>
        <div class="toolbar" style="margin:0">
          ${liveEngineState.wsStream ? `<span class="badge ${liveEngineState.wsStream.connected ? 'confirmed' : 'waiting_confirmation'}" title="${escape(liveEngineState.wsStream.endpoint || '')}">${liveEngineState.wsStream.connected ? ('⚡ WSS 1s 极速流 · ' + liveEngineState.wsStream.messagesReceived + '帧') : 'REST 轮询兜底'}</span>` : ''}
          <select id="f-radar-interval">
            ${['5m', '15m', '1h', '4h', '1d'].map(iv => `<option value="${iv}" ${liveEngineState.interval === iv ? 'selected' : ''}>${iv} 周期</option>`).join('')}
          </select>
          <button type="button" id="f-radar-refresh">↻ 立即刷新盘口与大户流向</button>
        </div>
      </div>
      ${liveEngineState.btcMacro ? `<div class="notice ${liveEngineState.btcMacro.regime === 'BTC_DUMP_ALERT' ? 'warn' : ''}" style="margin-bottom:10px"><strong>🧭 BTC 龙头风向标总闸门：</strong>${escape(liveEngineState.btcMacro.summary)}${liveEngineState.squeezeAlerts.length ? ` · <strong>爆仓瀑布雷达：</strong>${liveEngineState.squeezeAlerts.map(sq => `<span class="badge ${sq.squeezeType === 'SHORT_SQUEEZE' ? 'confirmed' : 'failed'}">${escape(sq.symbol)} ${sq.squeezeType === 'SHORT_SQUEEZE' ? '🔥轧空' : '🩸多杀多'}</span>`).join(' ')}` : ''}</div>` : ''}
      <div class="table-scroll">
        <table>
          <thead><tr><th>合约品种</th><th>标记价格</th><th>24h 涨跌</th><th>资金费率</th><th>庄家订单流（大户比 / 吃单比 / OI异动）</th><th>多空信号 & 强度</th><th>ATR / 止损距</th><th>共振依据</th><th>闪电委托</th></tr></thead>
          <tbody>
            ${liveEngineState.radar.map(r => {
              const s = r.signal || {};
              const fl = s.flow || {};
              const dirCls = s.direction === 'LONG' ? 'confirmed' : (s.direction === 'SHORT' ? 'failed' : 'pending');
              const dirTxt = s.direction === 'LONG' ? '做多 LONG' : (s.direction === 'SHORT' ? '做空 SHORT' : '观望');
              return `<tr>
                <td><strong>${escape(r.symbol)}</strong><div class="mini-label">${escape(r.name)}</div></td>
                <td class="mono">${r.markPrice}</td>
                <td class="${r.changePct >= 0 ? 'green' : 'red'}">${r.changePct >= 0 ? '+' : ''}${Number(r.changePct || 0).toFixed(2)}%</td>
                <td>${(Number(r.fundingRate || 0) * 100).toFixed(4)}%</td>
                <td>
                  <span class="mono">大户 ${fl.topPositionRatio ?? '—'} · 吃单 <b class="${(fl.takerBuySellRatio || 1) >= 1.08 ? 'green' : ((fl.takerBuySellRatio || 1) <= 0.92 ? 'red' : '')}">${fl.takerBuySellRatio ?? '—'}</b></span>
                  <div class="mini-label">OI ${fl.oiChangePct == null ? '—' : ((fl.oiChangePct >= 0 ? '+' : '') + fl.oiChangePct + '%')} · L2 OBI <b class="${((s.obi?.obi) || 0) >= 0.18 ? 'green' : (((s.obi?.obi) || 0) <= -0.18 ? 'red' : '')}">${s.obi?.obi == null ? '—' : ((s.obi.obi >= 0 ? '+' : '') + s.obi.obi)}</b></div>
                </td>
                <td>
                  <span class="badge ${dirCls}">${dirTxt} · ${s.score ?? 50}</span>
                  ${s.squeezeType ? `<div class="mini-label"><b class="${s.squeezeType === 'SHORT_SQUEEZE' ? 'green' : 'red'}">${s.squeezeType === 'SHORT_SQUEEZE' ? '🔥 负费率轧空狙击' : '🩸 多杀多清算狙击'}</b></div>` : ''}
                  ${s.htfTrend ? `<div class="mini-label">4h大势：${s.htfTrend === 'BULL' ? '<b class="green">多头 ↑</b>' : '<b class="red">空头 ↓</b>'}</div>` : ''}
                </td>
                <td>${((s.atrPct || 0) * 100).toFixed(2)}% / -${((s.stopDistPct || 0) * 100).toFixed(2)}%</td>
                <td class="wrap">${escape(s.reason || '—')}</td>
                <td>
                  ${acc ? `
                    <button type="button" data-f-trade="${escape(r.symbol)}" data-f-act="OPEN_LONG">开多</button>
                    <button type="button" data-f-trade="${escape(r.symbol)}" data-f-act="OPEN_SHORT">开空</button>
                  ` : '<span class="mini-label">先建账户</span>'}
                </td>
              </tr>`;
            }).join('')}
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>🧪 币安合约多空滚仓历史回测器（真实 K 线 · 强平风控验证）</h2>
        <span class="pill">含浮盈滚仓 + 半仓锁利 + 盘中强平检测</span>
      </div>
      <p class="sub">上线实盘或调高杠杆倍数前，先拉取币安最近最多 500 根真实 K 线进行逐根因果回测，检验不同周期与杠杆下的盈亏比、回撤与是否会发生强平爆仓。</p>
      <form id="f-bt-form">
        <div class="form-grid">
          <div class="field"><label for="fbt-sym">回测合约标的</label>
            <select id="fbt-sym">${liveEngineState.radar.map(r => `<option value="${escape(r.symbol)}">${escape(r.symbol)} (${escape(r.name)})</option>`).join('')}</select>
          </div>
          <div class="field"><label for="fbt-iv">K 线周期</label>
            <select id="fbt-iv"><option value="15m">15m（短线高频）</option><option value="1h" selected>1h（波段推荐）</option><option value="4h">4h（大趋势顺势）</option><option value="1d">1d（日线级别）</option></select>
          </div>
          ${field('fbt-lev', '杠杆倍数（x）', acc?.leverage || 5, 'number', 'min="1" max="50" step="1" required')}
          ${field('fbt-bars', '回测 K 线根数（80-500）', 360, 'number', 'min="80" max="500" step="20" required')}
          ${field('fbt-score', '开仓最低信号分', 65, 'number', 'min="52" max="90" step="0.5" required')}
          ${field('fbt-roe', '单笔冷血止损 ROE（%）', 6, 'number', 'min="2" max="25" step="0.5" required')}
        </div>
        <div class="error" id="fbt-err"></div>
        <div class="toolbar">
          <button class="primary" type="submit">▷ 运行合约多空杠杆回测</button>
          <button type="button" id="fbt-wf-btn">🧬 Walk-Forward 70/30 参数自进化寻优</button>
        </div>
      </form>
      <div id="f-wf-result" style="margin-top:10px"></div>
      <div id="f-bt-result" style="margin-top:16px"></div>
    </section>

    ${acc ? `
      <div class="grid">
        <section class="panel">
          <h2>最近合约成交流水（累计净利 ${ana.realizedNetPnl >= 0 ? '+' : ''}${money(ana.realizedNetPnl || 0)} U · 手续费 ${money(ana.totalFees || 0)} U）</h2>
          ${acc.orders.length ? `<div class="table-scroll" style="max-height:280px"><table><thead><tr><th>时间</th><th>标的</th><th>动作</th><th>数量 @ 成交价</th><th>已实现盈亏</th><th>原因</th></tr></thead><tbody>${acc.orders.map(o => `<tr><td>${escape(new Date(o.created_at).toLocaleTimeString('zh-CN'))}</td><td><strong>${escape(o.symbol)}</strong></td><td>${escape(o.side)} (${escape(o.position_side)} ${o.leverage}x)</td><td>${o.quantity} @ ${o.price}</td><td class="${o.realized_pnl > 0 ? 'green' : (o.realized_pnl < 0 ? 'red' : '')}">${o.reduce_only ? ((o.realized_pnl >= 0 ? '+' : '') + money(o.realized_pnl - o.fee) + ' U') : '开/加仓'}</td><td class="wrap">${escape(o.reason)}</td></tr>`).join('')}</tbody></table></div>` : empty('暂无合约成交记录。')}
        </section>
        <section class="panel">
          <h2>7×24h 滚仓风控日志</h2>
          ${acc.events.length ? `<div class="table-scroll" style="max-height:280px"><table><thead><tr><th>时间</th><th>类型</th><th>详情</th></tr></thead><tbody>${acc.events.map(ev => `<tr><td>${escape(new Date(ev.created_at).toLocaleTimeString('zh-CN'))}</td><td>${escape(ev.kind)}</td><td class="wrap">${escape(ev.message)}</td></tr>`).join('')}</tbody></table></div>` : empty('暂无风控事件。')}
        </section>
      </div>
    ` : ''}
  `;

  if ($('#f-acc-select')) {
    $('#f-acc-select').onchange = e => {
      liveEngineState.selectedAccountId = e.target.value;
      renderFuturesTab(token);
    };
  }
  const fModeNotes = {
    paper: '本机实时仿真：零门槛免配 API Key，直接用币安真实标记价与费率体验 1x~50x 多空滚仓，新手或调参首选。',
    testnet: '币安 Testnet：连接官方模拟撮合网 (demo-fapi.binance.com)，用于上线实盘前核验真实 API 签名与报单链路。',
    mainnet: '⚠️ 币安实盘主网：动用真实 USDT 保证金直连 fapi.binance.com，下单与启动滚仓均受 CONFIRM 二次口令保护。',
  };
  if ($('#f-acc-mode')) {
    $('#f-acc-mode').onchange = e => {
      const n = $('#f-acc-mode-note');
      if (n) n.textContent = fModeNotes[e.target.value] || '';
    };
  }
  $('#f-create-acc-form').onsubmit = async e => {
    e.preventDefault();
    try {
      const created = await api('/api/futures/accounts', 'POST', {
        name: $('#f-acc-name').value.trim(),
        mode: $('#f-acc-mode').value,
        leverage: Number($('#f-acc-lev').value),
        initialBalance: Number($('#f-acc-cash').value),
        credentialId: $('#f-acc-cred').value || null,
      });
      liveEngineState.selectedAccountId = created.id;
      toast('合约账户已创建！');
      await renderFuturesTab(token);
    } catch (err) {
      $('#f-create-acc-err').textContent = err.message;
    }
  };
  $('#f-cred-form').onsubmit = async e => {
    e.preventDefault();
    try {
      await api('/api/futures/credentials', 'POST', {
        name: $('#fc-name').value.trim(),
        mode: $('#fc-mode').value,
        apiKey: $('#fc-key').value.trim(),
        secretKey: $('#fc-sec').value.trim(),
      });
      toast('币安 API 密钥已加密入库（界面仅脱敏显示）。');
      await renderFuturesTab(token);
    } catch (err) {
      $('#f-cred-err').textContent = err.message;
    }
  };
  $('#f-radar-interval').onchange = e => {
    liveEngineState.interval = e.target.value;
    renderFuturesTab(token);
  };
  $('#f-radar-refresh').onclick = () => renderFuturesTab(token);
  if ($('#fbt-wf-btn')) {
    $('#fbt-wf-btn').onclick = async () => {
      const btn = $('#fbt-wf-btn');
      const box = $('#f-wf-result');
      btn.disabled = true;
      btn.textContent = '正在 70% 训练 / 30% 盲测网格寻优…';
      try {
        const wf = await api('/api/optimize/walk-forward', 'POST', {
          venue: 'futures',
          symbol: $('#fbt-sym').value,
          interval: $('#fbt-iv').value,
          leverage: Number($('#fbt-lev').value),
        });
        const rec = wf.recommended || {};
        const p = rec.params || {};
        box.innerHTML = `<div class="notice ${wf.overfitStatus === 'HEALTHY' ? '' : 'warn'}">
          <strong>🧬 Walk-Forward 自进化最优参数（状态：${escape(wf.overfitStatus)} · 样本外 ${wf.outOfSampleBars} 根盲测）</strong><br>
          推荐参数：点火分 <code>${p.entryScore}</code> · 硬止损 ROE <code>${p.stopLossRoePct}%</code> · ATR 斩仓 <code>${p.atrStopMult}x</code> · 棘轮移动 <code>${p.trailingMult}x</code><br>
          样本内收益 <b>${rec.inSampleReturnPct}%</b> (回撤 ${rec.inSampleDrawdownPct}%) → 样本外盲测收益 <b class="${rec.outOfSampleReturnPct >= 0 ? 'green' : 'red'}">${rec.outOfSampleReturnPct}%</b> (回撤 ${rec.outOfSampleDrawdownPct}%)
          ${acc ? `<button type="button" id="f-wf-apply" style="margin-left:10px">⚡ 一键写入当前合约账户 (${escape(acc.name)})</button>` : ''}
        </div>`;
        if ($('#f-wf-apply') && acc) {
          $('#f-wf-apply').onclick = async () => {
            await api('/api/optimize/apply', 'POST', { venue: 'futures', accountId: acc.id, params: p });
            toast('⚡ 最优参数已同步写入当前合约账户！');
            await renderFuturesTab(token);
          };
        }
      } catch (err) {
        if (box) box.innerHTML = `<div class="error">${escape(err.message)}</div>`;
      } finally {
        btn.disabled = false;
        btn.textContent = '🧬 Walk-Forward 70/30 参数自进化寻优';
      }
    };
  }
  if ($('#f-bt-form')) {
    $('#f-bt-form').onsubmit = async e => {
      e.preventDefault();
      const btn = e.submitter;
      btn.disabled = true;
      btn.textContent = '正在拉取币安 K 线回测…';
      try {
        const r = await api('/api/futures/backtest', 'POST', {
          symbol: $('#fbt-sym').value,
          interval: $('#fbt-iv').value,
          leverage: Number($('#fbt-lev').value),
          limit: Number($('#fbt-bars').value),
          config: {
            entryScore: Number($('#fbt-score').value),
            stopLossRoePct: Number($('#fbt-roe').value),
          },
        });
        $('#fbt-err').textContent = '';
        const anaBt = r.analytics || {};
        $('#f-bt-result').innerHTML = `
          <div class="stats">
            ${stat('策略累计收益 (' + r.leverage + 'x)', (r.totalReturnPct >= 0 ? '+' : '') + r.totalReturnPct.toFixed(2) + '%', '期末净值 ' + money(r.finalEquity) + ' U（现货基准 ' + (r.benchmarkReturnPct >= 0 ? '+' : '') + r.benchmarkReturnPct.toFixed(2) + '%）', r.totalReturnPct >= 0 ? 'green' : 'red')}
            ${stat('最大回撤 / 强平次数', r.maxDrawdownPct.toFixed(2) + '%', r.liquidations === 0 ? '✓ 0 次强平爆仓（风控达标）' : ('⚠️ 发生 ' + r.liquidations + ' 次爆仓，请调低杠杆'), r.liquidations === 0 ? 'green' : 'red')}
            ${stat('盈亏比 / 总胜率', (anaBt.profitFactor ?? '—') + '', anaBt.winRate == null ? '暂无平仓' : ((anaBt.winRate * 100).toFixed(1) + '% (' + anaBt.winCount + '胜/' + anaBt.lossCount + '负)'))}
            ${stat('多头胜率 / 空头胜率', (anaBt.longWinRate == null ? '—' : (anaBt.longWinRate * 100).toFixed(0) + '%') + ' / ' + (anaBt.shortWinRate == null ? '—' : (anaBt.shortWinRate * 100).toFixed(0) + '%'), '多单 ' + (anaBt.longTrades || 0) + ' 笔 · 空单 ' + (anaBt.shortTrades || 0) + ' 笔')}
          </div>
          <div class="legend"><span><i></i>全攻全守多空滚仓净值</span><span><i class="gray"></i>1x 现货持有基准</span></div>
          <canvas id="f-bt-chart" class="chart" aria-label="合约多空滚仓回测净值曲线"></canvas>
          ${(r.trades || []).length ? `<div class="table-scroll" style="max-height:220px;margin-top:12px"><table><thead><tr><th>时间</th><th>动作</th><th>方向</th><th>数量</th><th>成交价</th><th>净盈亏</th><th>原因</th></tr></thead><tbody>${r.trades.slice(0, 25).map(t => `<tr><td>${escape(t.date.slice(0, 16).replace('T', ' '))}</td><td>${escape(t.action)}</td><td>${escape(t.side)}</td><td>${t.quantity}</td><td>${t.price}</td><td class="${(t.netPnl || 0) > 0 ? 'green' : ((t.netPnl || 0) < 0 ? 'red' : '')}">${t.netPnl == null ? '—' : ((t.netPnl >= 0 ? '+' : '') + money(t.netPnl) + ' U')}</td><td>${escape(t.reason)}</td></tr>`).join('')}</tbody></table></div>` : ''}
        `;
        if (typeof plot === 'function') plot($('#f-bt-chart'), r.curve);
      } catch (err) {
        $('#fbt-err').textContent = err.message;
      } finally {
        btn.disabled = false;
        btn.textContent = '▷ 运行合约多空杠杆回测';
      }
    };
  }

  if (acc) {
    const confirmVal = () => $('#f-manual-confirm')?.value?.trim() || $('#fa-confirm')?.value?.trim() || undefined;
    if ($('#f-reconcile-btn')) {
      $('#f-reconcile-btn').onclick = async () => {
        try {
          const chk = await api(`/api/futures/accounts/${acc.id}/reconcile`);
          if (chk.inSync) {
            toast(`✓ 对账一致：本地与柜台仓位/余额零偏差（${chk.walletBalance} USDT）`);
          } else if (confirm(`检测到 ${chk.driftCount} 项仓位或余额偏差，是否立即以币安柜台为准执行自动校准？`)) {
            await api(`/api/futures/accounts/${acc.id}/reconcile`, 'POST', { autoHeal: true, confirm: confirmVal() });
            toast('🔄 币安柜台双向对账校准已完成！');
            await renderFuturesTab(token);
          }
        } catch (err) {
          toast(err.message);
        }
      };
    }
    if ($('#f-panic-flatten')) {
      $('#f-panic-flatten').onclick = async () => {
        if (!confirm('确定触发「核按钮一键全平」？将立即停止 7×24h 自动滚仓、撤销全部未触发条件单，并市价全平所有持仓！')) return;
        try {
          const res = await api(`/api/futures/accounts/${acc.id}/flatten`, 'POST', { confirm: confirmVal() });
          toast(`🚨 已紧急避险：平仓 ${res.closed.length} 个品种，撤单 ${res.cancelledConditionals} 笔`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
        }
      };
    }

    const collectAutoCfg = () => ({
      interval: $('#fa-interval').value,
      entryScore: Number($('#fa-entryScore').value),
      marginPct: Number($('#fa-marginPct').value),
      maxPositions: Number($('#fa-maxPositions').value),
      stopLossRoePct: Number($('#fa-stopLossRoePct').value),
      atrStopMult: Number($('#fa-atrStopMult').value),
      maxDrawdownPct: Number($('#fa-maxDrawdownPct').value),
      scaleOutEnabled: $('#fa-scaleout').value === '1',
      pyramidEnabled: $('#fa-pyramid').value === '1',
      allowShort: $('#fa-short').value === '1',
      volTargetEnabled: $('#fa-voltarget') ? $('#fa-voltarget').value === '1' : true,
      exchangeHardStopEnabled: $('#fa-hardstop') ? $('#fa-hardstop').value === '1' : true,
      executionStyle: $('#fa-execstyle') ? $('#fa-execstyle').value : 'taker_instant',
    });
    const sendAuto = async enabled => {
      try {
        await api(`/api/futures/accounts/${acc.id}/autopilot`, 'POST', {
          enabled,
          leverage: Number($('#fa-leverage').value),
          config: collectAutoCfg(),
          confirm: confirmVal(),
        });
        toast(enabled ? '⚡ 7×24h 全攻全守合约自动滚仓已启动！' : '已停止合约自动滚仓。');
        await renderFuturesTab(token);
      } catch (err) {
        $('#fa-err').textContent = err.message;
      }
    };
    $('#f-auto-form').onsubmit = e => { e.preventDefault(); sendAuto(acc.autopilotEnabled); };
    $('#fa-start').onclick = () => sendAuto(true);
    $('#fa-stop').onclick = () => sendAuto(false);

    document.querySelectorAll('[data-f-half]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/futures/accounts/${acc.id}/order`, 'POST', {
            symbol: btn.dataset.fHalf,
            action: 'REDUCE_HALF',
            reason: '手动阶梯减半仓锁利',
            confirm: confirmVal(),
          });
          toast(`${btn.dataset.fHalf} 已减半仓锁定利润！`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });

    document.querySelectorAll('[data-f-rev]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/futures/accounts/${acc.id}/order`, 'POST', {
            symbol: btn.dataset.fRev,
            action: 'REVERSE',
            reason: '手动闪电一键反手',
            confirm: confirmVal(),
          });
          toast(`⇄ ${btn.dataset.fRev} 已完成一键反手！`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });

    document.querySelectorAll('[data-f-be]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const r = await api(`/api/futures/accounts/${acc.id}/order`, 'POST', {
            symbol: btn.dataset.fBe,
            action: 'LOCK_BREAKEVEN',
            reason: '手动一键开启保本护盾',
            confirm: confirmVal(),
          });
          toast(`🛡️ ${btn.dataset.fBe} 已锁定保本止损价 ${r.triggerPrice}！`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });

    if ($('#f-acc-equity-chart') && typeof plot === 'function' && (acc.equityHistory || []).length >= 2) {
      plot($('#f-acc-equity-chart'), acc.equityHistory);
    }

    if (liveEngineState.fStreamAccId !== acc.id || !liveEngineState.fStream) {
      liveEngineState.fStream?.close();
      const es = new EventSource(`/api/futures/accounts/${acc.id}/events`);
      liveEngineState.fStream = es;
      liveEngineState.fStreamAccId = acc.id;
      es.addEventListener('account', () => {
        if (token !== state.pageToken || location.pathname !== '/live' || liveEngineState.tab !== 'futures') {
          es.close();
          if (liveEngineState.fStream === es) liveEngineState.fStream = null;
          return;
        }
        const activeTag = document.activeElement?.tagName;
        if (activeTag === 'INPUT' || activeTag === 'SELECT' || activeTag === 'TEXTAREA') return;
        renderFuturesTab(token);
      });
    }

    document.querySelectorAll('[data-f-close]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/futures/accounts/${acc.id}/order`, 'POST', {
            symbol: btn.dataset.fClose,
            action: 'CLOSE',
            reason: '手动冷血市价全平',
            confirm: confirmVal(),
          });
          toast(`${btn.dataset.fClose} 已市价全平！`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });

    document.querySelectorAll('[data-f-trade]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/futures/accounts/${acc.id}/order`, 'POST', {
            symbol: btn.dataset.fTrade,
            action: btn.dataset.fAct,
            reason: `雷达闪电${btn.dataset.fAct === 'OPEN_LONG' ? '开多' : '开空'}`,
            confirm: confirmVal(),
          });
          toast(`${btn.dataset.fTrade} 闪电委托已成交！`);
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });

    $('#f-cond-form').onsubmit = async e => {
      e.preventDefault();
      try {
        await api(`/api/futures/accounts/${acc.id}/conditional-orders`, 'POST', {
          symbol: $('#fco-sym').value,
          orderType: $('#fco-type').value,
          triggerPrice: Number($('#fco-trig').value),
          marginUsdt: $('#fco-margin').value ? Number($('#fco-margin').value) : undefined,
          leverage: acc.leverage,
          confirm: confirmVal(),
        });
        toast('🎯 合约条件预埋单已开启 7×24h 盯盘！');
        await renderFuturesTab(token);
      } catch (err) {
        $('#fco-err').textContent = err.message;
      }
    };

    document.querySelectorAll('[data-fco-cancel]').forEach(btn => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await api(`/api/futures/accounts/${acc.id}/conditional-orders/${btn.dataset.fcoCancel}/cancel`, 'POST', {});
          toast('条件挂单已撤销');
          await renderFuturesTab(token);
        } catch (err) {
          toast(err.message);
          btn.disabled = false;
        }
      };
    });
  }
}

async function renderQmtTab(token) {
  const host = $('#live-engine-body');
  if (!host) return;
  try {
    const [credRes, bindRes] = await Promise.all([
      api('/api/qmt/credentials'),
      api('/api/qmt/bindings'),
    ]);
    if (token !== state.pageToken || liveEngineState.tab !== 'qmt' || !$('#live-engine-body')) return;
    liveEngineState.qCreds = credRes.credentials || [];
    liveEngineState.qBindings = bindRes.bindings || [];
    if (!liveEngineState.selectedQCredId || !liveEngineState.qCreds.some(c => c.id === liveEngineState.selectedQCredId)) {
      liveEngineState.selectedQCredId = liveEngineState.qCreds[0]?.id || null;
    }
  } catch (e) {
    host.innerHTML = empty('读取 MiniQMT 配置失败：' + e.message);
    return;
  }

  const cnyAccounts = (state.accounts || []).filter(a => a.currency === 'CNY');
  const selectedCred = liveEngineState.qCreds.find(c => c.id === liveEngineState.selectedQCredId) || null;
  const st = liveEngineState.qStatus?.credentialId === selectedCred?.id ? liveEngineState.qStatus.broker : null;

  host.innerHTML = `
    <div class="notice">
      <strong>迅投 MiniQMT（XtQuant）跨平台实盘桥接架构</strong><br>
      由于券商极简版客户端仅提供 Windows 版，项目已内置专用桥接脚本 <code>tools/miniqmt_bridge.py</code>：在运行 MiniQMT 的 Windows 主机启动该脚本后，当前 macOS 工作台即可通过加密令牌实时查询实盘资金持仓、手动报单，或将 A 股「⚡ 全攻全守狂暴进攻」信号毫秒级自动同步至券商实盘！<br>
      <span class="mono">Windows 实盘启动命令：python tools/miniqmt_bridge.py --qmt-path "D:\\迅投极速交易终端\\userdata_mini" --account 你的资金账号 --token 你的通信密钥 --port 58888</span><br>
      <span class="mono">本机免客户端联调命令：/usr/bin/python3 tools/miniqmt_bridge.py --dry-run --account 88888888 --token quantlab_demo_key --port 58888</span>
    </div>

    <div class="grid">
      <section class="panel">
        <div class="panel-head"><h2>1. 接入 MiniQMT 终端</h2><span class="pill">Token 加密存储</span></div>
        ${liveEngineState.qCreds.length ? `
          <div class="field">
            <label for="q-cred-select">当前选中 MiniQMT 终端</label>
            <select id="q-cred-select">
              ${liveEngineState.qCreds.map(c => `<option value="${escape(c.id)}" ${c.id === selectedCred?.id ? 'selected' : ''}>${escape(c.name)} (${c.mode === 'live' ? '实盘 LIVE' : '仿真 SIM'} · ${escape(c.accountId)} · ${escape(c.bridgeUrl)})</option>`).join('')}
            </select>
          </div>
          <div class="toolbar">
            <button type="button" class="primary" id="q-ping-btn">🔌 连接检测 & 刷新实盘资产持仓</button>
          </div>
        ` : '<p class="sub">尚未配置 MiniQMT 终端，请在下方添加。</p>'}
        <details style="margin-top:10px" ${!liveEngineState.qCreds.length ? 'open' : ''}>
          <summary style="cursor:pointer;font-weight:600">+ 新增 MiniQMT 桥接终端</summary>
          <form id="q-cred-form" style="margin-top:10px">
            <div class="form-grid">
              ${field('qc-name', '终端名称', '国金 QMT 极速实盘', 'text', 'required maxlength="50"')}
              <div class="field"><label for="qc-mode">账户性质</label><select id="qc-mode"><option value="sim">券商模拟 / Dry-Run 联调 (sim)</option><option value="live">真实资金实盘 (live · 需 CONFIRM 锁)</option></select><small class="mode-inline-note">联调测试选 sim 无需每次输口令；正式对接实盘资金账号请选 live 开启防误触锁。</small></div>
              ${field('qc-url', '桥接服务地址', 'http://127.0.0.1:58888', 'text', 'required placeholder="如 http://192.168.1.88:58888"')}
              ${field('qc-acc', 'A 股资金账号', '88888888', 'text', 'required maxlength="32"')}
              ${field('qc-tok', '连接密钥 (X-QMT-Token)', '', 'password', 'required minlength="6" autocomplete="off"')}
            </div>
            <div class="error" id="q-cred-err"></div>
            <button type="submit">保存 MiniQMT 配置</button>
          </form>
        </details>
      </section>

      <section class="panel">
        <div class="panel-head"><h2>2. 绑定 A 股全攻全守自动跟单</h2><span class="pill">Autopilot 镜像直连</span></div>
        ${cnyAccounts.length && liveEngineState.qCreds.length ? `
          <form id="q-bind-form">
            <div class="form-grid">
              <div class="field"><label for="qb-acc">本地 A 股策略源账户（CNY）</label>
                <select id="qb-acc">${cnyAccounts.map(a => `<option value="${escape(a.id)}">${escape(a.name)}（净值 ${money(a.cash)}）</option>`).join('')}</select>
              </div>
              <div class="field"><label for="qb-cred">目标 MiniQMT 终端</label>
                <select id="qb-cred">${liveEngineState.qCreds.map(c => `<option value="${escape(c.id)}" ${c.id === selectedCred?.id ? 'selected' : ''}>${escape(c.name)} (${c.mode.toUpperCase()})</option>`).join('')}</select>
              </div>
              ${field('qb-scale', '实盘跟单股数比例（1.0 = 1:1 整百取整）', 1.0, 'number', 'min="0.05" max="10" step="0.05" required')}
              <div class="field"><label for="qb-pmode">报单价格模式</label>
                <select id="qb-pmode"><option value="latest">最新对手价快速成交 (LATEST_PRICE)</option><option value="limit">触发价限价报单 (FIX_PRICE)</option></select>
              </div>
              ${field('qb-confirm', '实盘确认口令（live 模式开启必填 CONFIRM）', '', 'text', 'placeholder="CONFIRM"')}
            </div>
            <div class="toolbar">
              <button type="submit" class="primary">⚡ 开启自动实盘镜像跟单</button>
              <button type="button" id="qb-disable">关闭跟单</button>
              <button type="button" id="qb-reconcile">🔄 实盘持仓对账</button>
              <button type="button" id="qb-heal">⚡ 差异一键补单对齐</button>
            </div>
            <div class="error" id="q-bind-err"></div>
          </form>
          <div id="q-reconcile-box" style="margin-top:10px"></div>
        ` : '<p class="sub">请先确保至少有 1 个 CNY 模拟账户（在模拟交易页创建）及 1 个 MiniQMT 终端配置。</p>'}
        ${liveEngineState.qBindings.length ? `
          <div class="table-scroll" style="margin-top:10px">
            <table><thead><tr><th>源账户</th><th>跟单比例</th><th>报单方式</th><th>状态</th></tr></thead><tbody>
              ${liveEngineState.qBindings.map(b => `<tr><td>${escape(cnyAccounts.find(x => x.id === b.accountId)?.name || b.accountId)}</td><td>${b.scaleRatio}x</td><td>${escape(b.priceMode)}</td><td><span class="badge ${b.enabled ? 'confirmed' : 'pending'}">${b.enabled ? '已开启自动跟单' : '已关闭'}</span></td></tr>`).join('')}
            </tbody></table>
          </div>
        ` : ''}
      </section>
    </div>

    ${selectedCred ? `
      <section class="panel">
        <div class="panel-head"><h2>3. 券商账户实时资产与手动闪电报单（${escape(selectedCred.name)}）</h2><span class="badge ${st?.connected ? 'confirmed' : 'pending'}">${st?.connected ? (st.dryRun ? 'DRY-RUN 已连接' : 'XtQuant 实盘在线') : '点击上方检测连接'}</span></div>
        ${st ? `
          <div class="stats">
            ${stat('券商总资产', money(st.totalAsset) + ' CNY', '资金账号 ' + escape(st.accountId))}
            ${stat('可用资金', money(st.cash) + ' CNY', '冻结资金 ' + money(st.frozenCash || 0))}
            ${stat('持仓总市值', money(st.marketValue) + ' CNY', (st.positions?.length || 0) + ' 只实盘持仓')}
            ${stat('今日委托笔数', (st.orders?.length || 0) + ' 笔', st.dryRun ? '仿真内存撮合' : '迅投柜台回报')}
          </div>
        ` : ''}
        <form id="q-order-form" style="margin-top:12px">
          <div class="form-grid">
            ${field('qo-sym', 'A 股代码（如 600519.SH / sz300750）', 'sz300750', 'text', 'required maxlength="16"')}
            <div class="field"><label for="qo-side">买卖方向</label><select id="qo-side"><option value="BUY">买入 (STOCK_BUY)</option><option value="SELL">卖出 (STOCK_SELL)</option></select></div>
            ${field('qo-qty', '委托股数（主板/创业100倍，科创200起）', 100, 'number', 'min="100" max="1000000" step="100" required')}
            <div class="field"><label for="qo-pmode">报价方式</label><select id="qo-pmode"><option value="latest">最新价即时成交</option><option value="limit">指定限价</option></select></div>
            ${field('qo-price', '限价（最新价模式可填参考价）', 100, 'number', 'min="0" step="0.01"')}
            ${selectedCred.mode === 'live' ? field('qo-confirm', '实盘口令（必填 CONFIRM）', '', 'text', 'required placeholder="CONFIRM"') : ''}
          </div>
          <div class="error" id="qo-err"></div>
          <button class="primary" type="submit">发送 MiniQMT 委托</button>
        </form>
        ${st?.positions?.length ? `<h3 style="margin-top:16px">券商持仓明细</h3><div class="table-scroll"><table><thead><tr><th>证券代码</th><th>总持仓</th><th>可卖股数</th><th>成本均价</th><th>最新市值</th></tr></thead><tbody>${st.positions.map(p => `<tr><td><strong>${escape(p.stockCode)}</strong></td><td>${p.volume}</td><td>${p.canUseVolume}</td><td>${money(p.openPrice)}</td><td>${money(p.marketValue)}</td></tr>`).join('')}</tbody></table></div>` : ''}
      </section>
    ` : ''}
  `;

  if ($('#q-cred-select')) {
    $('#q-cred-select').onchange = e => {
      liveEngineState.selectedQCredId = e.target.value;
      renderQmtTab(token);
    };
  }
  if ($('#q-ping-btn')) {
    $('#q-ping-btn').onclick = async () => {
      try {
        liveEngineState.qStatus = await api('/api/qmt/status?credentialId=' + encodeURIComponent(liveEngineState.selectedQCredId));
        toast('MiniQMT 终端连接正常，资产与持仓已刷新！');
        await renderQmtTab(token);
      } catch (err) {
        toast(err.message);
      }
    };
  }
  $('#q-cred-form').onsubmit = async e => {
    e.preventDefault();
    try {
      const created = await api('/api/qmt/credentials', 'POST', {
        name: $('#qc-name').value.trim(),
        mode: $('#qc-mode').value,
        bridgeUrl: $('#qc-url').value.trim(),
        accountId: $('#qc-acc').value.trim(),
        authToken: $('#qc-tok').value.trim(),
      });
      liveEngineState.selectedQCredId = created.id;
      toast('MiniQMT 终端配置已加密保存。');
      await renderQmtTab(token);
    } catch (err) {
      $('#q-cred-err').textContent = err.message;
    }
  };
  if ($('#q-bind-form')) {
    const saveBind = async enabled => {
      try {
        await api('/api/qmt/bindings', 'POST', {
          accountId: $('#qb-acc').value,
          credentialId: $('#qb-cred').value,
          enabled,
          scaleRatio: Number($('#qb-scale').value),
          priceMode: $('#qb-pmode').value,
          confirm: $('#qb-confirm')?.value?.trim() || undefined,
        });
        toast(enabled ? '⚡ A 股自动实盘镜像跟单已开启！' : '已关闭自动跟单。');
        await renderQmtTab(token);
      } catch (err) {
        $('#q-bind-err').textContent = err.message;
      }
    };
    $('#q-bind-form').onsubmit = e => { e.preventDefault(); saveBind(true); };
    $('#qb-disable').onclick = () => saveBind(false);
    const runQmtReconcile = async autoHeal => {
      const box = $('#q-reconcile-box');
      try {
        const accId = $('#qb-acc').value;
        const credId = $('#qb-cred').value;
        const res = autoHeal
          ? await api('/api/qmt/reconcile', 'POST', { accountId: accId, credentialId: credId, autoHeal: true, confirm: $('#qb-confirm')?.value?.trim() || undefined })
          : await api(`/api/qmt/reconcile?accountId=${encodeURIComponent(accId)}&credentialId=${encodeURIComponent(credId)}`);
        if (box) {
          box.innerHTML = `<div class="notice ${res.inSync ? '' : 'warn'}"><strong>${res.inSync ? '✓ 模拟盘与 MiniQMT 实盘持仓完全一致' : ('⚠️ 检测到 ' + res.driftCount + ' 只股票存在仓位漂移')}</strong>（比例 ${res.scaleRatio}x${res.healedOrders?.length ? ' · 已自动补单 ' + res.healedOrders.length + ' 笔' : ''}）</div>` +
            (res.items?.length ? `<div class="table-scroll" style="max-height:160px;margin-top:6px"><table><thead><tr><th>代码</th><th>源账户持仓</th><th>目标实盘股数</th><th>券商实际持仓</th><th>差额</th><th>状态</th></tr></thead><tbody>${res.items.map(it => `<tr><td><strong>${escape(it.symbol)}</strong></td><td>${it.paperQty}</td><td>${it.targetBrokerQty}</td><td>${it.actualBrokerQty}</td><td class="${it.deltaQty === 0 ? '' : 'red'}">${it.deltaQty > 0 ? '+' : ''}${it.deltaQty}</td><td>${escape(it.status)}</td></tr>`).join('')}</tbody></table></div>` : '');
        }
        toast(autoHeal ? `⚡ 对账自愈完成，共补发 ${res.healedOrders?.length || 0} 笔差额委托` : '持仓对账检查完成');
      } catch (err) {
        $('#q-bind-err').textContent = err.message;
      }
    };
    if ($('#qb-reconcile')) $('#qb-reconcile').onclick = () => runQmtReconcile(false);
    if ($('#qb-heal')) $('#qb-heal').onclick = () => runQmtReconcile(true);
  }
  if ($('#q-order-form') && selectedCred) {
    $('#q-order-form').onsubmit = async e => {
      e.preventDefault();
      try {
        const res = await api('/api/qmt/order', 'POST', {
          credentialId: selectedCred.id,
          symbol: $('#qo-sym').value.trim(),
          side: $('#qo-side').value,
          quantity: Number($('#qo-qty').value),
          priceMode: $('#qo-pmode').value,
          price: Number($('#qo-price').value),
          confirm: $('#qo-confirm')?.value?.trim() || undefined,
        });
        toast(`MiniQMT 委托已提交（订单号 ${res.orderId}）！`);
        if ($('#q-ping-btn')) $('#q-ping-btn').click();
      } catch (err) {
        $('#qo-err').textContent = err.message;
      }
    };
  }
}

async function renderTwapTab(token) {
  const host = $('#live-engine-body');
  if (!host) return;
  try {
    const [twRes, fAccRes, qCredRes] = await Promise.all([
      api('/api/execution/twap'),
      api('/api/futures/accounts'),
      api('/api/qmt/credentials'),
    ]);
    if (token !== state.pageToken || liveEngineState.tab !== 'twap' || !$('#live-engine-body')) return;
    liveEngineState.twapPlans = twRes.plans || [];
    liveEngineState.fAccounts = fAccRes.accounts || [];
    liveEngineState.qCreds = qCredRes.credentials || [];
  } catch (e) {
    host.innerHTML = empty('读取 TWAP 算法拆单中心失败：' + e.message);
    return;
  }

  const allSpot = state.accounts || [];
  const allFut = liveEngineState.fAccounts || [];
  const allQmt = liveEngineState.qCreds || [];

  host.innerHTML = `
    <div class="notice">
      <strong>⏱️ TWAP 时间加权拆单 & 动态盘口滑点保护（Limit-with-Chase Guard）</strong><br>
      重仓单笔市价吃单容易扫穿盘口产生高额冲击成本。TWAP 引擎自动将大单拆分为 2–20 笔子单按固定间隔均匀执行，并实时监控最新价相对建单基准价的偏离幅度——一旦逆向滑点超过设定阈值（bps），自动暂停追高，待回落后再继续执行。
    </div>
    <div class="grid">
      <section class="panel">
        <div class="panel-head"><h2>新建 TWAP 算法拆单计划</h2><span class="pill">支持合约 · 股票模拟 · MiniQMT</span></div>
        <form id="twap-create-form">
          <div class="form-grid">
            <div class="field"><label for="tw-venue">执行市场通道</label>
              <select id="tw-venue">
                <option value="futures">币安 U 本位永续合约 (futures)</option>
                <option value="paper">A/港/美股本地模拟账户 (paper)</option>
                <option value="qmt">A 股迅投 MiniQMT 实盘终端 (qmt)</option>
              </select>
            </div>
            <div class="field"><label for="tw-acc">目标执行账户</label>
              <select id="tw-acc"></select>
            </div>
            ${field('tw-sym', '标的代码（如 BTCUSDT / sh600519 / AAPL）', 'BTCUSDT', 'text', 'required maxlength="24"')}
            <div class="field"><label for="tw-act">交易动作</label>
              <select id="tw-act">
                <option value="OPEN_LONG">合约开多 (OPEN_LONG)</option>
                <option value="OPEN_SHORT">合约开空 (OPEN_SHORT)</option>
                <option value="CLOSE">合约分批平仓 (CLOSE)</option>
                <option value="buy">股票分批买入 (buy)</option>
                <option value="sell">股票分批卖出 (sell)</option>
              </select>
            </div>
            ${field('tw-qty', '总保证金 USDT（合约）或 总股数（股票）', 2000, 'number', 'min="10" step="any" required')}
            ${field('tw-slices', '拆分笔数（2–20 笔）', 4, 'number', 'min="2" max="20" step="1" required')}
            ${field('tw-iv', '每笔间隔秒数（5–300s）', 10, 'number', 'min="5" max="300" step="1" required')}
            ${field('tw-slip', '最大允许逆向滑点保护（bps，10bps=0.1%）', 25, 'number', 'min="5" max="500" step="5" required')}
            ${field('tw-confirm', '实盘解锁口令（Mainnet / QMT live 必填 CONFIRM）', '', 'text', 'placeholder="CONFIRM"')}
          </div>
          <div class="error" id="tw-err"></div>
          <button type="submit" class="primary">⏱️ 启动 TWAP 智能拆单</button>
        </form>
      </section>
      <section class="panel">
        <div class="panel-head"><h2>活跃与历史 TWAP 拆单任务（${liveEngineState.twapPlans.length}）</h2><button type="button" id="tw-refresh">↻ 刷新进度</button></div>
        ${liveEngineState.twapPlans.length ? `
          <div class="table-scroll" style="max-height:360px">
            <table>
              <thead><tr><th>通道 / 标的</th><th>动作</th><th>执行进度</th><th>基准价 / 滑点锁</th><th>状态 & 最新回报</th><th>操作</th></tr></thead>
              <tbody>
                ${liveEngineState.twapPlans.map(p => `<tr>
                  <td><strong>${escape(p.symbol)}</strong><div class="mini-label">${escape(p.venue.toUpperCase())}</div></td>
                  <td>${escape(p.action)}</td>
                  <td><strong>${p.slices_done} / ${p.slices_total} 笔</strong><div class="mini-label">已成 ${money(p.filled_quantity)} / ${money(p.total_quantity)}</div></td>
                  <td class="mono">${p.reference_price}<div class="mini-label">≤ ${p.max_slippage_bps} bps</div></td>
                  <td><span class="badge ${p.status === 'completed' ? 'confirmed' : (p.status === 'paused_slippage' ? 'waiting_confirmation' : 'pending')}">${escape(p.status)}</span><div class="mini-label">${escape(p.last_note || '')}</div></td>
                  <td>${(p.status === 'active' || p.status === 'paused_slippage') ? `<button type="button" data-tw-cancel="${escape(p.id)}">终止</button>` : '—'}</td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        ` : empty('当前暂无 TWAP 算法拆单任务。')}
      </section>
    </div>
  `;

  const syncVenueAccounts = () => {
    const v = $('#tw-venue').value;
    const sel = $('#tw-acc');
    if (!sel) return;
    if (v === 'futures') {
      sel.innerHTML = allFut.map(a => `<option value="${escape(a.id)}">${escape(a.name)} (${a.mode.toUpperCase()} · ${money(a.equity)} U)</option>`).join('') || '<option value="">请先创建合约账户</option>';
      $('#tw-sym').value = 'BTCUSDT';
      $('#tw-act').value = 'OPEN_LONG';
    } else if (v === 'paper') {
      sel.innerHTML = allSpot.map(a => `<option value="${escape(a.id)}">${escape(a.name)} (${a.currency} · ${money(a.cash)})</option>`).join('') || '<option value="">请先创建股票模拟账户</option>';
      $('#tw-sym').value = 'sh600519';
      $('#tw-act').value = 'buy';
    } else {
      sel.innerHTML = allQmt.map(c => `<option value="${escape(c.id)}">${escape(c.name)} (${c.mode.toUpperCase()} · ${escape(c.accountId)})</option>`).join('') || '<option value="">请先添加 MiniQMT 终端</option>';
      $('#tw-sym').value = 'sz300750';
      $('#tw-act').value = 'buy';
    }
  };
  $('#tw-venue').onchange = syncVenueAccounts;
  syncVenueAccounts();

  $('#tw-refresh').onclick = () => renderTwapTab(token);
  $('#twap-create-form').onsubmit = async e => {
    e.preventDefault();
    try {
      await api('/api/execution/twap', 'POST', {
        venue: $('#tw-venue').value,
        accountId: $('#tw-acc').value,
        symbol: $('#tw-sym').value.trim(),
        action: $('#tw-act').value,
        totalQuantity: Number($('#tw-qty').value),
        slices: Number($('#tw-slices').value),
        intervalSeconds: Number($('#tw-iv').value),
        maxSlippageBps: Number($('#tw-slip').value),
        confirm: $('#tw-confirm').value.trim() || undefined,
      });
      toast('⏱️ TWAP 算法拆单计划已启动！后台将按滑点保护逐笔执行。');
      await renderTwapTab(token);
    } catch (err) {
      $('#tw-err').textContent = err.message;
    }
  };
  document.querySelectorAll('[data-tw-cancel]').forEach(btn => {
    btn.onclick = async () => {
      await api(`/api/execution/twap/${encodeURIComponent(btn.dataset.twCancel)}/cancel`, 'POST', {});
      toast('已终止剩余未执行的 TWAP 子单');
      await renderTwapTab(token);
    };
  });
}

async function renderArbTab(token) {
  const host = $('#live-engine-body');
  if (!host) return;
  let arbData, accRes;
  try {
    [arbData, accRes] = await Promise.all([
      api('/api/futures/arbitrage?interval=1h'),
      api('/api/futures/accounts'),
    ]);
    if (token !== state.pageToken || liveEngineState.tab !== 'arb' || !$('#live-engine-body')) return;
    liveEngineState.fAccounts = accRes.accounts || [];
    if (!liveEngineState.selectedAccountId || !liveEngineState.fAccounts.some(a => a.id === liveEngineState.selectedAccountId)) {
      liveEngineState.selectedAccountId = liveEngineState.fAccounts[0]?.id || null;
    }
  } catch (e) {
    host.innerHTML = empty('加载费率收租与配对统计套利引擎失败：' + e.message);
    return;
  }

  const acc = liveEngineState.fAccounts.find(a => a.id === liveEngineState.selectedAccountId) || null;
  const carry = arbData.carryOpportunities || [];
  const pairs = arbData.pairOpportunities || [];
  const openArbs = arbData.openArbPairs || [];

  host.innerHTML = `
    <div class="notice">
      <strong>⚖️ 全天候市场中性引擎（Delta-Neutral Carry + Cointegrated Pairs）</strong><br>
      单边暴涨暴跌靠「全攻全守」重拳吃波段；遇到垃圾震荡横盘期，用<strong>双腿一多一空对冲</strong>剥离大盘涨跌 Beta 风险——既能稳吃高溢价合约每 8 小时一次的<strong>正向资金费率收租</strong>，又能在强协整币对价差偏离 <code>|Z-Score| ≥ 1.8</code> 时双向吃均值回归利润（默认启用 Post-Only Maker 低费率建仓）。
    </div>
    <section class="panel">
      <div class="panel-head"><h2>套利执行目标账户 & 投入保证金</h2><button type="button" id="arb-refresh">↻ 刷新套利雷达</button></div>
      ${liveEngineState.fAccounts.length ? `
        <div class="form-grid">
          <div class="field"><label for="arb-acc">选择合约账户</label>
            <select id="arb-acc">${liveEngineState.fAccounts.map(a => `<option value="${escape(a.id)}" ${a.id === acc?.id ? 'selected' : ''}>${escape(a.name)} (${a.mode.toUpperCase()} · 可用 ${money(a.availableBalance)} U)</option>`).join('')}</select>
          </div>
          ${field('arb-margin', '双腿合计投入保证金（USDT，A/B 腿各占 50%）', 1000, 'number', 'min="20" step="50" required')}
          ${field('arb-lev', '对冲杠杆倍数（推荐 2x–5x 极低强平风险）', 3, 'number', 'min="1" max="20" step="1" required')}
          ${acc?.mode === 'mainnet' ? field('arb-confirm', '实盘口令（必填 CONFIRM）', '', 'text', 'placeholder="CONFIRM"') : ''}
        </div>
      ` : '<p class="sub">请先在「币安永续合约」标签页创建一个合约账户（支持零门槛本机仿真）。</p>'}
    </section>

    <div class="grid">
      <section class="panel">
        <div class="panel-head"><h2>💰 资金费率无风险/中性收租榜（8h 结算）</h2><span class="pill">做空高正费率 + 做多低费率对冲</span></div>
        ${carry.length ? `
          <div class="table-scroll">
            <table>
              <thead><tr><th>A 腿（收租主力）</th><th>B 腿（Beta 对冲）</th><th>净 8h 费率差</th><th>折算年化收租</th><th>一键建仓</th></tr></thead>
              <tbody>
                ${carry.map((c, idx) => `<tr>
                  <td><strong>${escape(c.legASymbol)}</strong> <span class="badge ${c.legASide === 'LONG' ? 'confirmed' : 'failed'}">${c.legASide}</span><div class="mini-label">费率 ${c.legAFundingPct}%</div></td>
                  <td><strong>${escape(c.legBSymbol)}</strong> <span class="badge ${c.legBSide === 'LONG' ? 'confirmed' : 'failed'}">${c.legBSide}</span><div class="mini-label">费率 ${c.legBFundingPct}%</div></td>
                  <td class="green">+${c.net8hYieldPct}%</td>
                  <td class="green"><strong>+${c.annualizedYieldPct}% APR</strong></td>
                  <td>${acc ? `<button type="button" data-arb-carry="${idx}">⚖️ 双腿收租</button>` : '—'}</td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        ` : empty('当前全市场资金费率较平缓（净年化低于 8%），暂无高溢价收租窗口。')}
      </section>

      <section class="panel">
        <div class="panel-head"><h2>📐 协整多空配对统计套利雷达（1h 均值回归）</h2><span class="pill">|Z| ≥ 1.8 触发配对狙击</span></div>
        ${pairs.length ? `
          <div class="table-scroll">
            <table>
              <thead><tr><th>协整币对 (A / B)</th><th>相关系数 / Beta</th><th>价差 Z-Score</th><th>半衰期</th><th>套利方向</th><th>一键套利</th></tr></thead>
              <tbody>
                ${pairs.map((p, idx) => `<tr>
                  <td><strong>${escape(p.pair)}</strong></td>
                  <td class="mono">r=${p.correlation} · β=${p.hedgeBeta}</td>
                  <td class="${Math.abs(p.zScore) >= 1.8 ? 'green' : ''}"><strong>${p.zScore >= 0 ? '+' : ''}${p.zScore} σ</strong></td>
                  <td>${p.halfLifeBars} 根</td>
                  <td><span class="badge ${p.signal !== 'NEUTRAL' ? 'confirmed' : 'pending'}">${p.signal === 'SHORT_A_LONG_B' ? '空A / 多B' : (p.signal === 'LONG_A_SHORT_B' ? '多A / 空B' : '价差均衡')}</span></td>
                  <td>${acc ? `<button type="button" data-arb-pair="${idx}">⚡ 双腿开仓</button>` : '—'}</td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        ` : empty('正在计算协整配对价差…')}
      </section>
    </div>

    <section class="panel" style="margin-top:14px">
      <div class="panel-head"><h2>当前持有的中性对冲套利组合（${openArbs.length}）</h2><span class="pill">🔒 防破腿白名单锁定 · |Z|≤0.35 自动双腿止盈</span></div>
      ${openArbs.length ? `
        <div class="table-scroll">
          <table>
            <thead><tr><th>策略类型</th><th>A 腿</th><th>B 腿</th><th>合计保证金 / 杠杆</th><th>入场 Z-Score</th><th>开仓时间</th><th>操作</th></tr></thead>
            <tbody>
              ${openArbs.map(oa => `<tr>
                <td><strong>${escape(oa.strategy_type)}</strong></td>
                <td>${escape(oa.leg_a_symbol)} (${escape(oa.leg_a_side)})</td>
                <td>${escape(oa.leg_b_symbol)} (${escape(oa.leg_b_side)})</td>
                <td>${money(oa.margin_usdt)} U · ${oa.leverage}x</td>
                <td>${oa.entry_zscore ?? '—'}</td>
                <td>${escape(new Date(oa.opened_at).toLocaleString('zh-CN'))}</td>
                <td><button type="button" data-arb-close="${escape(oa.id)}" data-arb-acc="${escape(oa.account_id)}">双腿平仓落袋</button></td>
              </tr>`).join('')}
            </tbody>
          </table>
        </div>
      ` : empty('当前暂无运行中的双腿套利组合。')}
    </section>
  `;

  $('#arb-refresh').onclick = () => renderArbTab(token);
  if ($('#arb-acc')) {
    $('#arb-acc').onchange = e => {
      liveEngineState.selectedAccountId = e.target.value;
      renderArbTab(token);
    };
  }
  const openArb = async payload => {
    if (!acc) return;
    try {
      await api(`/api/futures/accounts/${acc.id}/arbitrage`, 'POST', {
        ...payload,
        marginUsdt: Number($('#arb-margin').value || 1000),
        leverage: Number($('#arb-lev').value || 3),
        confirm: $('#arb-confirm')?.value?.trim() || undefined,
      });
      toast('⚖️ 双腿市场中性对冲仓位已原子化建仓！');
      await renderArbTab(token);
    } catch (err) {
      toast(err.message);
    }
  };
  document.querySelectorAll('[data-arb-carry]').forEach(btn => {
    btn.onclick = () => {
      const c = carry[Number(btn.dataset.arbCarry)];
      openArb({ strategyType: 'funding_carry', legASymbol: c.legASymbol, legASide: c.legASide, legBSymbol: c.legBSymbol, legBSide: c.legBSide, note: c.summary });
    };
  });
  document.querySelectorAll('[data-arb-pair]').forEach(btn => {
    btn.onclick = () => {
      const p = pairs[Number(btn.dataset.arbPair)];
      const sA = p.legASide !== 'NONE' ? p.legASide : (p.zScore >= 0 ? 'SHORT' : 'LONG');
      const sB = sA === 'SHORT' ? 'LONG' : 'SHORT';
      openArb({ strategyType: 'stat_arb', legASymbol: p.legASymbol, legASide: sA, legBSymbol: p.legBSymbol, legBSide: sB, entryZscore: p.zScore, note: p.pair });
    };
  });
  document.querySelectorAll('[data-arb-close]').forEach(btn => {
    btn.onclick = async () => {
      try {
        await api(`/api/futures/accounts/${btn.dataset.arbAcc}/arbitrage/${encodeURIComponent(btn.dataset.arbClose)}/close`, 'POST', {
          confirm: $('#arb-confirm')?.value?.trim() || undefined,
        });
        toast('⚖️ 套利双腿已同步平仓落袋！');
        await renderArbTab(token);
      } catch (err) {
        toast(err.message);
      }
    };
  });
}
