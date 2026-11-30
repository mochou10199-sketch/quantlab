'use strict';
const $ = (q) => document.querySelector(q);
const root = $('#root');
const state = {user:null, csrf:'', data:[], projects:[], accounts:[], history:[], pageToken:0, report:null, project:null, account:null, reviewTab:'all', kind:'all', register:false, retryOrders:new Map()};
state.authEpoch=0;
function resetWorkspace(){
  state.paperStream?.close();draftStorage.clear();
  const epoch=state.authEpoch+1,token=state.pageToken+1,register=state.register;
  for(const key of Object.keys(state))delete state[key];
  Object.assign(state,{user:null,csrf:'',data:[],projects:[],accounts:[],history:[],pageToken:token,authEpoch:epoch,register,report:null,project:null,account:null,reviewTab:'all',kind:'all',retryOrders:new Map()});
  window.dispatchEvent(new Event('workspace-reset'));
}
const labels = {strategy:'策略研究',execution:'交易执行',data:'数据合规',pending:'待确认',confirmed:'已确认',deferred:'已暂缓',queued:'等待生成',running:'生成中',waiting_confirmation:'待评审',succeeded:'评审完成',failed:'生成失败',question:'待确认问题',assumption:'假设',out_of_scope:'范围外事项'};
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money = value => Number(value ?? 0).toLocaleString('zh-CN',{maximumFractionDigits:2,minimumFractionDigits:2});
const pct = value => value == null ? '—' : (Number(value)*100).toFixed(2)+'%';
const noteKey = (project,item) => 'quantlab-note:'+state.user.username+':'+project+':'+item;
const savedNote = (project,item) => draftStorage.getItem(noteKey(project,item.id)) ?? item.note;
const badge = status => `<span class="badge ${escape(status)}">${escape(labels[status] || status)}</span>`;
const empty = text => `<div class="empty"><span class="empty-icon">◇</span>${escape(text)}</div>`;
const field = (name,label,value,type='number',extra='') => `<div class="field"><label for="${name}">${label}</label><input id="${name}" name="${name}" type="${type}" value="${escape(value)}" ${extra}></div>`;
const stat = (label,value,note,color='') => `<div class="stat"><div class="label">${label}</div><div class="value ${color}">${value}</div><small>${note}</small></div>`;
const options = (rows,selected='') => rows.map(x=>`<option value="${escape(x.id)}" ${x.id===selected?'selected':''}>${escape(x.symbol || x.name)} · ${escape(x.currency)} ${x.lastDate ? '· '+escape(x.lastDate):''}</option>`).join('');
function toast(text){const el=$('#toast');el.textContent=text;el.style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>el.style.display='none',5000);}
async function api(path,method='GET',body){
  const epoch=state.authEpoch,workspace=state.user?.workspaceId;
  const started=performance.now();
  const response=await fetch(path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':state.csrf,...(workspace?{'X-Workspace-Id':workspace}:{})},body:body ? JSON.stringify(body):undefined});
  const value=await response.json();
  if(epoch!==state.authEpoch)throw new Error('已忽略上一登录会话的响应');
  if(workspace&&response.headers.get('X-Workspace-Id')&&response.headers.get('X-Workspace-Id')!==workspace){authPage();throw new Error('登录用户已切换，请重新登录当前工作区');}
  if(path==='/api/paper/orders'&&method==='POST'){
    const timing=/local;dur=([\d.]+)/.exec(response.headers.get('Server-Timing')||'');
    state.lastExecution={owner:state.user?.username,localMs:timing?Number(timing[1]):null,roundTripMs:performance.now()-started,accepted:response.ok};
    renderTradeLatency().catch(()=>{});
  }
  if(!response.ok){const error=new Error(value.error?.message || '请求失败');error.status=response.status;error.requestId=value.requestId;throw error;}
  return value;
}
async function renderMarketFeedStatus(){
  const panel=$('#market-feed-status');if(!panel)return;
  try{
    const data=await api('/api/live/status');if(panel!==$('#market-feed-status'))return;
    const fmt=value=>value?new Date(value).toLocaleString('zh-CN'):'尚无';
    const m=data.feedMetrics||{},coverage=data.marketCoverage?.[window.terminalState?.market||'CN'],age=m.lastSuccessAt?Math.max(0,(Date.now()-Date.parse(m.lastSuccessAt))/1000):null;let collapsed=false;try{collapsed=localStorage.getItem('quantlab-feed-status-collapsed:'+state.user.username)==='1';}catch{}
    patchPaperRegion(panel,`<div class="panel-head"><h2>行情接入与延迟</h2><div class="feed-status-actions"><span class="pill warn">${data.exchangeDirect?'交易所授权直连':'公开快照 · 非交易所直连'}</span><button type="button" id="market-feed-toggle" aria-expanded="${!collapsed}">${collapsed?'展开行情状态':'收起行情状态'}</button></div></div><div class="feed-status-body" ${collapsed?'hidden':''}><div class="feed-status-grid"><div><small>当前来源模式</small><strong>${escape(data.mode||'未知')}</strong></div><div><small>轮询目标间隔</small><strong>${data.quoteIntervalSeconds} 秒</strong><small>这不是行情延迟保证</small></div><div><small>公开源最近请求耗时</small><strong>${m.lastRoundTripMs==null?'—':m.lastRoundTripMs.toFixed(2)+' ms'}</strong><small>仅本机 HTTP 请求用时</small></div><div><small>交易所到系统端到端延迟</small><strong>未知</strong><small>当前未接交易所时间戳 / feed</small></div><div><small>本市场覆盖报价数</small><strong>${coverage?.symbols??0}</strong><small>最近成功 ${age==null?'尚无':age.toFixed(1)+' 秒前'}</small></div><div><small>采集统计（本进程）</small><strong>${m.successes??0} 成功 / ${m.failures??0} 失败</strong><small>最后尝试 ${fmt(m.lastAttemptAt)}</small></div></div><p class="footer-note">${escape(data.note||'')}</p></div>`);
  }catch(error){if(panel===$('#market-feed-status'))panel.querySelector('.sub')?.replaceChildren(document.createTextNode('行情状态暂不可用：'+error.message));}
}
async function renderTradeLatency(){
  const panel=$('#execution-latency');if(!panel)return;
  const report=await api('/api/performance');if(panel!==$('#execution-latency'))return;
  const labels={'POST order':'手动订单处理','GET account':'账户查询','POST autopilot_control':'自动交易开关 / 参数保存',automatic_decision:'自动决策检查',quote_to_decision:'报价入库至完成决策'};
  const last=state.lastExecution?.owner===state.user?.username?state.lastExecution:null;
  patchPaperRegion(panel,`<div class="panel-head"><h2>交易响应耗时</h2><button id="refresh-latency">刷新统计</button></div><p class="sub">新报价入库后立即唤醒自动决策；定时检查作为兜底。以下为实际本地测量，单位毫秒；公开行情目标每 1 秒抓取，源延迟与网络传输另计，不能保证交易所端到端毫秒成交。</p>${last?`<div class="notice">最近手动订单：${last.accepted?'已受理':'已拒绝'} · 本地处理 ${last.localMs==null?'—':last.localMs.toFixed(2)+' ms'} · 浏览器请求往返 ${last.roundTripMs.toFixed(2)} ms</div>`:''}<div class="table-scroll"><table><thead><tr><th>操作</th><th>结果 / 样本数</th><th>最近（ms）</th><th>P50（ms）</th><th>P95（ms）</th><th>P99（ms）</th></tr></thead><tbody>${report.measurements.filter(r=>labels[r.operation]).map(r=>`<tr><td>${labels[r.operation]}</td><td>${r.outcome==='success'?'成功处理':'拒绝 / 异常'} / ${r.count}</td><td>${r.lastMs.toFixed(2)}</td><td>${r.p50Ms.toFixed(2)}</td><td>${r.p95Ms.toFixed(2)}</td><td>${r.p99Ms.toFixed(2)}</td></tr>`).join('')||'<tr><td colspan="6">尚无测量样本，账户查询或交易处理后刷新查看。</td></tr>'}</tbody></table></div><p class="footer-note">每类保留最近 500 个样本；重启后重新统计。成功处理含提交；自动决策完成检查不代表已经成交，拒绝订单耗时单列。</p>`);
  $('#refresh-latency').onclick=()=>renderTradeLatency().catch(e=>toast(e.message));
}
async function download(value,name,type='application/json'){try{const content=typeof value==='string'?value:JSON.stringify(value,null,2);const encrypted=await api('/api/security/export','POST',{name,content});const blob=new Blob([JSON.stringify(encrypted)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name+'.qlenc';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),1000);}catch(e){toast('加密导出失败：'+e.message);}}
function navigate(path){history.pushState({},'',path);window.scrollTo(0,0);state.report=null;state.account=null;state.project=null;render();}
window.addEventListener('popstate',()=>{state.report=null;render();});
document.addEventListener('click',event=>{const link=event.target.closest('a[data-nav]');if(link){event.preventDefault();navigate(link.getAttribute('href'));}});
document.addEventListener('click',event=>{const button=event.target.closest('#market-feed-toggle');if(!button)return;const panel=$('#market-feed-status');if(!panel)return;const collapsed=button.getAttribute('aria-expanded')==='true';button.setAttribute('aria-expanded',String(!collapsed));button.textContent=collapsed?'展开行情状态':'收起行情状态';const body=panel.querySelector('.feed-status-body');if(body)body.hidden=collapsed;try{localStorage.setItem('quantlab-feed-status-collapsed:'+state.user.username,collapsed?'1':'0');}catch{}});
function authPage(){
  resetWorkspace();
  root.innerHTML=`<div class="auth"><div class="auth-art"><div class="brand">Quant<b>Lab</b><small>RESEARCH · VALIDATE · SIMULATE</small></div><h1>把交易想法，<br>变成可验证的策略。</h1><p>从数据质量到策略回测，从需求评审到模拟执行。在一个工作台中建立你的量化研究流程。</p><div class="notice">真实数据源 · 原始时间可追溯</div><span class="footer-note">LOCAL WORKSPACE / 本地独立工作区</span></div><div class="auth-form"><div class="eyebrow">WELCOME TO QUANTLAB</div><h1>${state.register?'创建你的研究工作区':'登录量化工作台'}</h1><p class="sub">${state.register?'每个账户拥有独立的数据、策略报告与模拟账户。密码经不可逆哈希保存在本机。':'继续你的策略研究，所有项目与记录保存在本机。'}</p><form id="auth-form">${field('username','用户名','','text','required minlength="3" maxlength="40" autocomplete="username" placeholder="字母、数字或下划线"')}${field('password','密码','','password',`required minlength="${state.register?10:1}" maxlength="128" autocomplete="${state.register?'new-password':'current-password'}" placeholder="${state.register?'至少 10 位':'请输入密码'}"`)}<div class="error" id="auth-error" role="alert"></div><button class="primary" type="submit">${state.register?'创建工作区':'登录工作台'} →</button><button type="button" class="auth-switch" id="auth-switch">${state.register?'已有账户？返回登录':'首次使用？创建本地账户'}</button><p class="footer-note">本地研究与模拟环境 · 账户中的资金均为模拟资金</p></form></div></div>`;
  $('#auth-switch').onclick=()=>{state.register=!state.register;authPage();};
  $('#auth-form').onsubmit=async event=>{event.preventDefault();const epoch=state.authEpoch;const button=event.submitter;button.disabled=true;try{const data=Object.fromEntries(new FormData(event.target));const user=await api('/api/auth/'+(state.register?'register':'login'),'POST',data);resetWorkspace();state.user=user;state.csrf=user.csrfToken;await render();}catch(error){if(epoch===state.authEpoch&&$('#auth-error'))$('#auth-error').textContent=error.message;}finally{button.disabled=false;}};
}
function frame(path){
  const nav=[['/dashboard','◫','研究概览'],['/stocks','▦','全市场股票'],['/potential','◎','市场潜力分析'],['/ai','✦','AI 策略模型'],['/backtest','⟐','策略回测'],['/paper','▣','模拟交易'],['/live','⚡','合约与实盘引擎']];
  root.innerHTML=`<div class="shell"><aside class="sidebar"><a class="brand" href="/dashboard" data-nav>Quant<b>Lab</b><small>量化研究工作台</small></a><div class="nav-label">WORKSPACE</div><nav>${nav.map(([href,icon,label])=>`<a data-nav href="${href}" class="nav-link ${path===href?'active':''}"><span>${icon}</span>${label}</a>`).join('')}</nav><div class="sidebar-bottom"><span class="dot"></span>本地服务已连接<br><span>SQLCipher 加密存储 · 完整性校验</span></div></aside><main class="main"><header class="topbar"><div class="crumb">工作区 / ${escape(nav.find(x=>x[0]===path)?.[2] || '研究工作台')}</div><div class="top-actions"><span class="pill">研究 & 实盘网关</span><span>${escape(state.user.username)}</span><button id="logout">退出</button></div></header><div class="content" id="content"><div class="loading">正在读取工作区…</div></div></main></div>`;
  $('#logout').onclick=async()=>{try{await api('/api/auth/logout','POST',{});draftStorage.clear();state.user=null;state.csrf='';state.retryOrders.clear();state.report=null;state.account=null;state.project=null;authPage();}catch(e){toast(e.message);}};
}
async function refresh(){const [data,projects,accounts,history]=await Promise.all([api('/api/datasets'),api('/api/projects'),api('/api/paper/accounts'),api('/api/backtests')]);state.data=data.datasets;state.projects=projects.projects;state.accounts=accounts.accounts;state.history=history.backtests;await draftStorage.load();}
function heading(tag,title,description,action=''){return `<div class="page-head"><div><div class="eyebrow">${tag}</div><h1>${title}</h1><p class="sub">${description}</p></div>${action}</div>`;}
async function render(){
  state.paperStream?.close();state.paperStream=null;
  if(!state.user)return authPage();
  const token=++state.pageToken;const path=location.pathname==='/'?'/dashboard':location.pathname;frame(path);
  try{await refresh();if(token!==state.pageToken)return;
    if(path==='/dashboard')await dashboard();else if(path==='/market')market();else if(path==='/backtest')backtestPage();else if(path==='/ai')await aiModelPage();else if(path==='/live')await liveEnginePage();else if(path==='/paper')paper();else if(path==='/trading-rules')await tradingRulesPage();else if(path==='/stocks')await allStocksPage();else if(path==='/potential')await potentialPage();else await review(path);
  }catch(e){if(token!==state.pageToken)return;if(e.status===401){state.user=null;authPage();}else{$('#content').innerHTML=empty('加载失败：'+e.message)+'<button id="reload">重试</button>';$('#reload').onclick=render;}}
}
async function dashboard(){
  const token=state.pageToken;
  $('#content').innerHTML=heading('QUANTLAB COMMAND CENTER','⚡ 全市场作战指挥舱','一屏掌控 A/港/美股与 7×24h 币安永续合约实时净值、三大指数牛熊仓位温度计及 1.39 万股 AI 龙头榜单。')+
  `<div id="command-overview-slot"><div class="loading">正在汇总全市场账户与 AI 雷达态势…</div></div>
   <div class="grid"><section class="panel"><h2>股票研究与全市场选股</h2><p class="sub">A 股 · 港股 · 美股（13,926 只全市场 AI 排名覆盖）</p><a data-nav href="/stocks" class="step"><span class="step-num">01</span><div><strong>全市场股票</strong><p>多列行情大屏，支持 AI 全市场排名优先排序。</p></div></a><a data-nav href="/potential" class="step"><span class="step-num">02</span><div><strong>市场潜力分析</strong><p>查看八个维度的分析依据、资料覆盖度及新闻证据。</p></div></a><a data-nav href="/backtest" class="step"><span class="step-num">03</span><div><strong>单股策略回测（新增「全攻全守」验证）</strong><p>在真实历史日线上对比全攻全守、Kronos+LightGBM 与传统均线收益。</p></div></a></section><section class="panel"><h2>全攻全守交易与实盘引擎</h2><p class="sub">当前已有 ${state.accounts.length} 个股票模拟账户。支持阶梯半仓止盈、预埋条件单、反马丁动态仓位及实盘/合约直连。</p><a data-nav href="/paper" class="step"><span class="step-num">04</span><div><strong>股票交易终端（含预埋狙击单 & 一键避险）</strong><p>Top 2~3 重仓突破点火 + 浮盈加仓 + 半仓锁利 + 破位冷血砍仓。</p></div></a><a data-nav href="/live" class="step"><span class="step-num">05</span><div><strong>⚡ 币安永续合约 & A 股 MiniQMT 实盘引擎</strong><p>庄家订单流 + 4h多周期共振 + 7×24h 多空滚仓 + 合约历史回测器。</p></div></a></section></div>`;
  try{
    const ov=await api('/api/command/overview');
    if(token!==state.pageToken||!$('#command-overview-slot'))return;
    const fEq=(ov.futuresAccounts||[]).reduce((s,x)=>s+Number(x.equity||0),0);
    const fUpnl=(ov.futuresAccounts||[]).reduce((s,x)=>s+Number(x.unrealizedPnl||0),0);
    const fAuto=(ov.futuresAccounts||[]).filter(x=>x.autopilotEnabled).length;
    const regBadge=r=>r==='super_bull'?'<span class="badge confirmed">🔥 主升狂暴 112%</span>':(r==='bull'?'<span class="badge confirmed">多头满火力 100%</span>':(r==='caution'?'<span class="badge waiting_confirmation">震荡降仓 70%</span>':'<span class="badge failed">冰点防守 40%</span>'));
    $('#command-overview-slot').innerHTML=`
      <div class="stats">
        ${stat('股票工作区账户', (ov.spotAccounts?.length||0)+' 个账户', '运行中自动机 '+ov.activeSpotAutopilots+' 个 · 条件单 '+ov.openConditionalOrders+' 笔 · TWAP '+(ov.activeTwapPlans||0)+' 笔')}
        ${stat('7×24h 永续合约总净值', money(fEq)+' USDT', '未实现盈亏 '+(fUpnl>=0?'+':'')+money(fUpnl)+' U · 滚仓 '+fAuto+' 个 · 中性套利 '+(ov.openArbPairs||0)+' 组', fUpnl>=0?'green':'red')}
        ${stat('实盘网关 & 宏观防插针盾', ov.qmtActiveMirrors+' 个QMT / '+(ov.enabledWebhooks||0)+' 个告警群', (ov.activeMacroShields||0)>0?('🛡️ 当前有 '+ov.activeMacroShields+' 个宏观避险盾生效中'):'可一键开启 CPI/议息防插针护盾')}
        ${stat('全市场 AI 选股引擎', '13,926 股就绪', 'A股 5,345 · 港股 2,761 · 美股 5,820')}
      </div>
      <div class="grid">
        <section class="panel">
          <div class="panel-head"><h2>🌡️ 四阶段牛熊温度计 & 市场赚钱宽度（自动仓位总闸门）</h2><span class="pill">指数趋势 + 涨跌家数宽度共振</span></div>
          <div class="table-scroll">
            <table>
              <thead><tr><th>市场 / 基准指数</th><th>最新收盘 / MA20</th><th>近5日涨跌</th><th>市场赚钱宽度</th><th>宏观状态 & 火力系数</th></tr></thead>
              <tbody>
                ${['CN','HK','US'].map(m=>{
                  const rg=(ov.marketRegimes||{})[m]||{};
                  const br=rg.breadth!=null?(rg.breadth*100).toFixed(0)+'% 上涨':'日线评估';
                  return `<tr>
                    <td><strong>${m} · ${escape(rg.benchmarkName||m)}</strong></td>
                    <td class="mono">${rg.indexClose!=null?money(rg.indexClose):'—'}<div class="mini-label">MA20 ${rg.ma20!=null?money(rg.ma20):'—'}</div></td>
                    <td class="${(rg.ret5||0)>=0?'green':'red'}">${rg.ret5!=null?((rg.ret5>=0?'+':'')+(rg.ret5*100).toFixed(2)+'%'):'—'}</td>
                    <td>${escape(br)}</td>
                    <td>${regBadge(rg.regime||'bull')}</td>
                  </tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <div class="panel-head"><h2>🔥 主线领涨板块猎手 & AI Top 3 冠军榜</h2><a data-nav href="/stocks">全市场榜单 →</a></div>
          <div class="table-scroll">
            <table>
              <thead><tr><th>市场</th><th>最强资金主线赛道（领涨先锋）</th><th>AI 横截面 Top 1</th><th>AI Top 2</th></tr></thead>
              <tbody>
                ${['CN','HK','US'].map(m=>{
                  const ls=((ov.aiTopLeaders||{})[m])||[];
                  const secs=((ov.sectorLeaders||{})[m])||[];
                  const secHtml=secs[0]?`<strong>🔥 ${escape(secs[0].sector)}</strong> <span class="pill">${secs[0].heatScore}热度</span><div class="mini-label">先锋 ${escape(secs[0].leader?.name||'')} (${secs[0].leader?.changePct>=0?'+':''}${secs[0].leader?.changePct??0}%)</div>`:'<span class="mini-label">等待盘口报价聚合</span>';
                  return `<tr><td><strong>${m}</strong></td><td>${secHtml}</td>${[0,1].map(i=>ls[i]?`<td><strong>${escape(ls[i].name)}</strong><div class="mini-label">${escape(ls[i].symbol)} · AI ${ls[i].score}分</div></td>`:'<td>—</td>').join('')}</tr>`;
                }).join('')}
              </tbody>
            </table>
          </div>
        </section>
      </div>
      <div class="grid">
        <section class="panel">
          <div class="panel-head"><h2>🌪️ 极端行情组合压力测试仪（闪崩 / 黑天鹅强平安全垫推演）</h2><span class="pill">现货 + 杠杆合约联合推演</span></div>
          <form id="cmd-stress-form" style="margin-bottom:10px">
            <div class="form-grid">
              <div class="field"><label for="st-scenario">压力冲击剧本</label>
                <select id="st-scenario">
                  <option value="flash_crash_10">全市场闪崩 -10%（股票 -10% / 加密合约 -12%）</option>
                  <option value="black_swan_20">流动性黑天鹅 -20%（股票 -15% / 加密合约 -22%）</option>
                  <option value="short_squeeze_15">极端逼空暴涨 +15%（检验空头强平风险）</option>
                  <option value="custom">自定义冲击幅度（%）</option>
                </select>
              </div>
              ${field('st-custom', '自定义冲击幅度（%，仅自定义剧本生效）', -12, 'number', 'min="-50" max="50" step="1"')}
            </div>
            <button type="submit" class="primary">▷ 一键推演组合抗冲击能力</button>
          </form>
          <div id="cmd-stress-result"><p class="sub">点击上方按钮，即时演算当前全部股票模拟盘与币安永续合约仓位在极端行情下的净值回撤与强平距离。</p></div>
        </section>
        <section class="panel">
          <div class="panel-head"><h2>🔔 7×24h 手机战情 Webhook 推送中心</h2><span class="pill">飞书 · 钉钉 · 企微 · Telegram</span></div>
          <form id="cmd-wh-form">
            <div class="form-grid">
              ${field('wh-name', '机器人备注名', '主力实盘飞书群', 'text', 'required maxlength="50"')}
              <div class="field"><label for="wh-chan">推送渠道</label>
                <select id="wh-chan">
                  <option value="feishu">飞书群机器人 (Feishu)</option>
                  <option value="dingtalk">钉钉群机器人 (DingTalk)</option>
                  <option value="wecom">企业微信机器人 (WeCom)</option>
                  <option value="telegram">Telegram Bot</option>
                  <option value="webhook">通用 JSON Webhook</option>
                </select>
              </div>
              ${field('wh-url', 'Webhook 地址（加密存储 · 脱敏展示）', '', 'password', 'required autocomplete="off" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."')}
            </div>
            <div class="toolbar">
              <button type="submit">保存告警通道</button>
              <button type="button" id="wh-test-btn">📡 发送测试战报</button>
            </div>
            <div class="error" id="wh-err"></div>
          </form>
          <div id="cmd-wh-list" style="margin-top:8px"></div>
        </section>
      </div>
      <section class="panel" style="margin-top:14px">
        <div class="panel-head"><h2>🛡️ 宏观插针避险护盾（CPI / 非农 / 美联储议息高危窗口防双杀）</h2><span class="pill">限高倍杠杆 + 浮盈单自动上移保本</span></div>
        <div class="toolbar">
          <button type="button" class="primary" id="cmd-macro-quick2h">🛡️ 一键开启未来 2 小时防插针护盾（全市场限杠杆 ≤3x + 持仓自动锁保本）</button>
          <button type="button" id="cmd-macro-quick6h">开启 6 小时议息夜护盾（CRYPTO 限 ≤2x）</button>
        </div>
        <div id="cmd-macro-list" style="margin-top:8px"></div>
      </section>
      <section class="panel" style="margin-top:14px">
        <div class="panel-head"><h2>🧭 跨市场总资金调度罗盘 & 全持仓相关性热力矩阵</h2><span class="pill">肥田重耕 · 跨资产分散度诊断</span></div>
        <div id="cmd-compass-slot"><p class="sub">正在解算 A/港/美股与永续合约四大战场动量性价比及持仓相关性矩阵…</p></div>
      </section>
      <div class="grid" style="margin-top:14px">
        <section class="panel">
          <div class="panel-head"><h2>🏇 多策略赛马场 & Bandit 优胜劣汰配资</h2><span class="pill">Multi-Pod Arena</span></div>
          <div class="toolbar">
            <button type="button" id="cmd-arena-spawn">🏇 一键组建 3 支 AI 赛马战队</button>
            <button type="button" class="primary" id="cmd-arena-rebalance">⚡ 执行 Bandit 优胜劣汰动态调权</button>
          </div>
          <div id="cmd-arena-slot"><p class="sub">正在读取赛马场各战队卡玛比与 Bandit 权重…</p></div>
        </section>
        <section class="panel">
          <div class="panel-head"><h2>💾 SQLCipher 加密账本快照热备中心</h2><span class="pill">AES-256-CBC · HMAC-SHA512</span></div>
          <div class="toolbar">
            <button type="button" class="primary" id="cmd-backup-create">🔒 一键生成加密热备并校验页级 HMAC</button>
          </div>
          <div id="cmd-backup-slot"><p class="sub">正在检查本地加密快照归档…</p></div>
        </section>
      </div>`;
    bindCommandRiskAndAlerts(token);
  }catch(e){
    if($('#command-overview-slot'))$('#command-overview-slot').innerHTML='';
  }
}

async function bindCommandRiskAndAlerts(token){
  const loadWh=async()=>{
    const box=$('#cmd-wh-list');if(!box)return;
    try{
      const r=await api('/api/alerts/webhooks');
      if(token!==state.pageToken||!$('#cmd-wh-list'))return;
      const hooks=r.webhooks||[],logs=r.deliveries||[];
      box.innerHTML=(hooks.length?`<div class="table-scroll" style="max-height:140px"><table><thead><tr><th>名称 / 渠道</th><th>脱敏地址</th><th>操作</th></tr></thead><tbody>${hooks.map(h=>`<tr><td><strong>${escape(h.name)}</strong> <span class="pill">${escape(h.channel)}</span></td><td class="mono">${escape(h.urlMasked)}</td><td><button type="button" data-wh-del="${escape(h.id)}">移除</button></td></tr>`).join('')}</tbody></table></div>`:'<p class="footer-note">暂未配置战情推送机器人。录入后重仓点火、轧空狙击、风控熔断将自动推送到手机。</p>')+
      (logs.length?`<div class="mini-label" style="margin-top:6px">最近战报投递：${escape(logs[0].title)} — <b>${escape(logs[0].status)}</b></div>`:'');
      box.querySelectorAll('[data-wh-del]').forEach(b=>b.onclick=async()=>{await api('/api/alerts/webhooks/'+encodeURIComponent(b.dataset.whDel)+'/delete','POST',{});toast('告警通道已移除');loadWh();});
    }catch{}
  };
  loadWh();
  if($('#cmd-wh-form')){
    $('#cmd-wh-form').onsubmit=async e=>{
      e.preventDefault();
      try{
        await api('/api/alerts/webhooks','POST',{name:$('#wh-name').value.trim(),channel:$('#wh-chan').value,url:$('#wh-url').value.trim()});
        $('#wh-url').value='';$('#wh-err').textContent='';toast('🔔 7×24h 战情告警通道已加密保存！');loadWh();
      }catch(err){$('#wh-err').textContent=err.message;}
    };
  }
  if($('#wh-test-btn')){
    $('#wh-test-btn').onclick=async()=>{
      try{
        const r=await api('/api/alerts/test','POST',{});
        toast(r.results?.length?('已向 '+r.results.length+' 个通道发送测试战报！'):'请先添加至少 1 个 Webhook 通道');
        loadWh();
      }catch(err){toast(err.message);}
    };
  }
  if($('#cmd-stress-form')){
    $('#cmd-stress-form').onsubmit=async e=>{
      e.preventDefault();
      const box=$('#cmd-stress-result');if(!box)return;
      try{
        const r=await api('/api/risk/stress-test','POST',{scenario:$('#st-scenario').value,customShockPct:Number($('#st-custom').value)});
        const sp=r.spotSummary||{},fu=r.futuresSummary||{},risks=fu.atRiskPositions||[];
        box.innerHTML=`
          <div class="stats" style="margin-top:8px">
            ${stat('股票组合冲击后总净值', money(sp.equityAfter), '净值变动 '+(sp.pnlImpact>=0?'+':'')+money(sp.pnlImpact), sp.pnlImpact>=0?'green':'red')}
            ${stat('合约组合冲击后总净值', money(fu.equityAfter)+' U', '净值变动 '+(fu.pnlImpact>=0?'+':'')+money(fu.pnlImpact)+' U · 强平风险仓位 '+risks.length+' 个', risks.some(x=>x.wouldLiquidate)?'red':'green')}
          </div>
          <div class="notice ${risks.some(x=>x.wouldLiquidate)?'warn':''}" style="margin-top:8px">${(r.recommendations||[]).map(x=>escape(x)).join('<br>')}</div>`;
      }catch(err){box.innerHTML=`<div class="error">${escape(err.message)}</div>`;}
    };
  }
  const loadMacro=async()=>{
    const mbox=$('#cmd-macro-list');if(!mbox)return;
    try{
      const r=await api('/api/risk/macro-shield');
      if(token!==state.pageToken||!$('#cmd-macro-list'))return;
      const ws=r.windows||[];
      mbox.innerHTML=ws.length?`<div class="table-scroll" style="max-height:140px"><table><thead><tr><th>护盾事件</th><th>范围</th><th>杠杆上限</th><th>状态 / 结束时间</th><th>操作</th></tr></thead><tbody>${ws.map(w=>`<tr><td><strong>${escape(w.title)}</strong></td><td>${escape(w.marketScope)}</td><td>≤ ${w.maxLeverageCap}x</td><td><span class="badge ${w.active?'confirmed':'pending'}">${w.active?'生效护航中':'已过期'}</span> <span class="mini-label">${escape(new Date(w.ends_at).toLocaleString('zh-CN'))}</span></td><td><button type="button" data-mblk-del="${escape(w.id)}">解除</button></td></tr>`).join('')}</tbody></table></div>`:'<p class="footer-note">当前未设置高危宏观窗口护盾。遇到美国 CPI、非农或议息决议公布前，点击上方按钮即可自动收紧新开杠杆并为浮盈仓位挂上保本盾。</p>';
      mbox.querySelectorAll('[data-mblk-del]').forEach(b=>b.onclick=async()=>{await api('/api/risk/macro-shield/'+encodeURIComponent(b.dataset.mblkDel)+'/delete','POST',{});toast('已解除宏观避险窗口');loadMacro();});
    }catch{}
  };
  loadMacro();
  if($('#cmd-macro-quick2h'))$('#cmd-macro-quick2h').onclick=async()=>{try{await api('/api/risk/macro-shield','POST',{title:'CPI / 非农高危防插针护盾 (2h)',marketScope:'ALL',durationMinutes:120,maxLeverageCap:3,autoBreakeven:true});toast('🛡️ 未来 2 小时防插针护盾已激活！');loadMacro();}catch(e){toast(e.message);}};
  if($('#cmd-macro-quick6h'))$('#cmd-macro-quick6h').onclick=async()=>{try{await api('/api/risk/macro-shield','POST',{title:'美联储议息夜防天地针护盾 (6h)',marketScope:'CRYPTO',durationMinutes:360,maxLeverageCap:2,autoBreakeven:true});toast('🛡️ 6 小时合约议息夜护盾已激活！');loadMacro();}catch(e){toast(e.message);}};
  (async()=>{
    const cslot=$('#cmd-compass-slot');if(!cslot)return;
    try{
      const cp=await api('/api/risk/capital-compass');
      if(token!==state.pageToken||!$('#cmd-compass-slot'))return;
      const bfs=cp.battlefields||[],cm=cp.correlationMatrix||{labels:[],rows:[]};
      const corrBg=v=>v>=0.7?'rgba(239,68,68,0.22)':(v<=-0.3?'rgba(16,185,129,0.22)':'transparent');
      cslot.innerHTML=`<div class="notice" style="margin-bottom:10px">${escape(cp.compassAdvice||'')}</div>
        <div class="grid">
          <div>
            <h3>四大战场动态风险预算建议</h3>
            <div class="table-scroll"><table><thead><tr><th>市场战场</th><th>当前状态 / 主线</th><th>性价比分</th><th>建议资金配比</th></tr></thead><tbody>
              ${bfs.map(b=>`<tr><td><strong>${escape(b.name)}</strong></td><td>${escape(b.regime)}${b.topSector?` · <span class="mini-label">${escape(b.topSector)}</span>`:''}</td><td>${b.attractivenessScore}</td><td><strong class="green">${b.recommendedWeightPct}%</strong></td></tr>`).join('')}
            </tbody></table></div>
          </div>
          <div>
            <h3>全持仓收益相关性矩阵（分散度得分 ${cm.diversificationScore ?? '—'}/100）</h3>
            ${cm.labels.length>=2?`<div class="table-scroll"><table><thead><tr><th>持仓标的</th>${cm.labels.map(l=>`<th class="mono">${escape(l)}</th>`).join('')}</tr></thead><tbody>
              ${cm.rows.map(r=>`<tr><td><strong>${escape(r.symbol)}</strong></td>${r.correlations.map((v,idx)=>`<td class="mono" style="background:${idx===cm.labels.indexOf(r.symbol)?'transparent':corrBg(v)}">${v.toFixed(2)}</td>`).join('')}</tr>`).join('')}
            </tbody></table></div>`:'<p class="sub">当前跨账户活跃持仓少于 2 个标的；建仓 ≥2 只股票/合约后将自动渲染实盘收益相关性热力矩阵。</p>'}
          </div>
        </div>`;
    }catch{}
  })();
  const loadArena=async()=>{
    const aslot=$('#cmd-arena-slot');if(!aslot)return;
    try{
      const ar=await api('/api/arena/leaderboard');
      if(token!==state.pageToken||!$('#cmd-arena-slot'))return;
      const pods=ar.pods||[];
      aslot.innerHTML=`<p class="footer-note" style="margin-bottom:8px">${escape(ar.summary||'')}</p>`+(pods.length?`<div class="table-scroll" style="max-height:200px"><table><thead><tr><th>排名</th><th>战队名称 / 引擎</th><th>累计收益 / 回撤</th><th>卡玛分</th><th>Bandit 权重 / 火力系数</th></tr></thead><tbody>${pods.map(p=>`<tr><td>#${p.rank}</td><td><strong>${escape(p.name)}</strong><div class="mini-label">${escape(p.strategyLabel)} · 单票上限 ${p.currentMaxPosPct}%</div></td><td class="${p.returnPct>=0?'green':'red'}"><strong>${p.returnPct>=0?'+':''}${p.returnPct}%</strong><div class="mini-label">回撤 ${p.maxDrawdownPct}%</div></td><td class="mono">${p.calmarScore}</td><td><strong>${p.banditWeightPct}%</strong> · <span class="badge ${p.tier==='CHAMPION'?'confirmed':(p.tier==='THROTTLED'?'failed':'pending')}">${p.recommendedScale}x</span></td></tr>`).join('')}</tbody></table></div>`:'');
    }catch{}
  };
  loadArena();
  if($('#cmd-arena-spawn'))$('#cmd-arena-spawn').onclick=async()=>{try{const r=await api('/api/arena/spawn-pods','POST',{currency:'CNY',initialCash:100000});toast('🏇 已组建 '+r.created.length+' 支差异化 AI 赛马战队！');loadArena();}catch(e){toast(e.message);}};
  if($('#cmd-arena-rebalance'))$('#cmd-arena-rebalance').onclick=async()=>{try{const r=await api('/api/arena/rebalance','POST',{});toast('⚡ Bandit 优胜劣汰配资已完成：已调整 '+r.rebalancedCount+' 支战队仓位火力上限！');loadArena();}catch(e){toast(e.message);}};

  const loadBackups=async()=>{
    const bslot=$('#cmd-backup-slot');if(!bslot)return;
    try{
      const bk=await api('/api/security/backups');
      if(token!==state.pageToken||!$('#cmd-backup-slot'))return;
      const list=bk.backups||[];
      bslot.innerHTML=list.length?`<div class="table-scroll" style="max-height:190px"><table><thead><tr><th>加密快照文件</th><th>体积</th><th>加密与完整性标准</th><th>备份时间</th></tr></thead><tbody>${list.map(b=>`<tr><td class="mono"><strong>${escape(b.filename)}</strong></td><td>${(b.sizeBytes/1024).toFixed(1)} KB</td><td><span class="badge confirmed">${escape(b.algorithm)}</span> <span class="mini-label">${escape(b.integrity)}</span></td><td class="mini-label">${escape(new Date(b.createdAt).toLocaleString('zh-CN'))}</td></tr>`).join('')}</tbody></table></div>`:'<p class="footer-note">尚无快照归档。点击上方按钮可在不中断实盘的前提下生成经页级 HMAC-SHA512 校验的 SQLCipher 加密备份（自动保留最近 10 份）。</p>';
    }catch{}
  };
  loadBackups();
  if($('#cmd-backup-create'))$('#cmd-backup-create').onclick=async()=>{
    const btn=$('#cmd-backup-create');btn.disabled=true;btn.textContent='正在生成加密快照并校验页级 HMAC…';
    try{
      const r=await api('/api/security/backups','POST',{});
      toast(`🔒 加密备份成功：${r.filename}（SHA256 ${r.sha256.slice(0,10)}… · 校验 ${r.check}）`);
      loadBackups();
    }catch(e){toast(e.message);}finally{btn.disabled=false;btn.textContent='🔒 一键生成加密热备并校验页级 HMAC';}
  };
}

const AUTO_MODE_GUIDES={
  turbo_offense:{
    title:'⚡ 全攻全守狂暴进攻',
    tag:'高爆发 · 抓主升浪首选',
    tagClass:'confirmed',
    how:'集中重仓 Top 2~3 高弹性突破龙头（优先 A 股 20cm/30cm 科创创业及美港股高弹性标的）；底仓浮盈 ≥5.5% 自动顺势金字塔加仓 1 次，取消 20% 过早止盈封顶；一旦跌破 10 日均线、1.8x ATR 或单笔止损红线立即冷血清仓。',
    fit:'适合追求极致收益弹性、希望进攻期重拳吃满主升浪且绝不死扛亏损的进取型用户（建议搭配下方「⚡ 一键套用全攻全守参数」）。'
  },
  ai_fusion:{
    title:'AI 融合模型（Kronos + LightGBM）',
    tag:'短线波段 · 盘中敏捷抢筹',
    tagClass:'confirmed',
    how:'盘中用实时源报价合成动态日线，同时调用 Kronos 时序 K 线大模型与 LightGBM Alpha158 因子计算未来 5 日扣费净预期收益，自动卖弱换强并带 ATR 吊灯移动止损。',
    fit:'适合中短线波段交易、希望 AI 根据盘中异动快速响应抓热点的用户。'
  },
  topk_rotation:{
    title:'横截面 Top-K 轮动 + 波动率配权（迷你幻方）',
    tag:'机构稳健 · 高夏普低回撤',
    tagClass:'waiting_confirmation',
    how:'基于全市场 1.39 万只股票的 LightGBM + PyTorch GRU 双模型横截面排名定期轮动，采用波动率倒数（Risk Parity）配权——走势越稳权重大、妖股权重小，严控相关性扎堆。',
    fit:'适合大资金底仓配置、看重长期稳健跑赢指数与低回撤，不追求单票暴涨刺激的用户。'
  },
  hybrid:{
    title:'八维评分 + AI 模型双确认',
    tag:'严苛过滤 · 震荡/熊市防守',
    tagClass:'pending',
    how:'要求传统基本面/技术面八维评分看多，且本地 AI 融合模型同时看多才允许建仓，任一转弱即离场。',
    fit:'适合弱势震荡市宁可踏空也不轻易出手的极度保守型用户（牛市容易因过滤太严漏掉急涨龙头）。'
  },
  potential:{
    title:'原有八维综合评分',
    tag:'传统规则 · 无需 AI 推理',
    tagClass:'pending',
    how:'仅使用财报质量、估值、动量等传统启发式八维打分选股与换仓，不调用本地深度学习微服务。',
    fit:'适合仅做基础财务+技术面规则对照实验，或未启动 AI 引擎时的兜底运行。'
  }
};
const BACKTEST_STRATEGY_GUIDES={
  turbo_offense:'⚡ 全攻全守狂暴策略：AI 点火确认站上 10 日均线重仓入场，浮盈 ≥5.5% 顺势金字塔加仓 1 次，涨超首目标（+8.5%）先平半仓锁利，破 MA10 或 1.8x ATR 冷血清仓。',
  ai_fusion:'融合 Kronos K 线大模型与 LightGBM Alpha158 因子（默认 4:6 权重），兼顾K线形态与量价截面特征，适合评估单股综合 AI 择时表现。',
  ai_lgbm:'纯 LightGBM Alpha158 梯度提升树因子驱动，推理速度极快、信号更灵敏（默认阈值 ±0.2%），适合检验纯量价因子在单股上的胜率。',
  sma:'经典快慢双均线金叉买入、死叉卖出趋势跟踪策略，适合单边大趋势行情，震荡市易产生反复磨损。',
  buy_hold:'首日建仓并持有至区间结束的被动基准策略，用于衡量主动择时是否真正创造了超额收益。'
};
function autoModeGuideMarkup(selected){
  const cur=AUTO_MODE_GUIDES[selected]||AUTO_MODE_GUIDES.potential;
  return `<div class="mode-guide-box"><div class="mode-guide-head"><strong>${escape(cur.title)}</strong><span class="badge ${escape(cur.tagClass)}">${escape(cur.tag)}</span></div><div>${escape(cur.how)}</div><div class="mode-guide-meta"><b>选型建议：</b>${escape(cur.fit)}</div></div><details class="mode-guide-all"><summary>📋 不知道选哪个？展开对比全部 5 种交易模式</summary><div class="mode-compare-list">${Object.entries(AUTO_MODE_GUIDES).map(([k,g])=>`<div class="mode-compare-item ${k===selected?'active':''}"><div><strong>${escape(g.title)}</strong><span class="badge ${escape(g.tagClass)}">${escape(g.tag)}</span></div><div>${escape(g.fit)}</div></div>`).join('')}</div></details>`;
}
window.syncAutoModeGuide=function(mode){
  const wrap=$('#auto-mode-guide-wrap');
  if(wrap)wrap.innerHTML=autoModeGuideMarkup(mode||$('#auto-aiMode')?.value||'potential');
};
function strategyLabel(p){if(p.strategy==='turbo_offense')return '⚡ 全攻全守狂暴策略';if(p.strategy==='ai_fusion')return 'AI 融合（Kronos + LightGBM）';if(p.strategy==='ai_lgbm')return 'AI 因子（LightGBM Alpha158）';if(p.strategy==='sma')return '双均线 '+p.fast+'/'+p.slow;return '买入持有';}
function historyTable(rows){return rows.length?`<div class="table-scroll"><table><thead><tr><th>标的 / 策略</th><th>总收益</th><th>最大回撤</th><th>成交数</th><th></th></tr></thead><tbody>${rows.map(x=>`<tr><td>${escape(x.symbol)}<div class="mini-label">${escape(strategyLabel(x.parameters))}</div></td><td class="${x.metrics.totalReturn>=0?'green':'red'}">${pct(x.metrics.totalReturn)}</td><td>${pct(x.metrics.maxDrawdown)}</td><td>${x.metrics.tradeCount}</td><td><button data-report="${x.id}">查看</button></td></tr>`).join('')}</tbody></table></div>`:empty('暂无回测报告。');}
function bindHistory(){document.querySelectorAll('[data-report]').forEach(button=>button.onclick=async()=>{try{const report=await api('/api/backtests/'+button.dataset.report);history.pushState({},'','/backtest');state.report=report;frame('/backtest');backtestPage();}catch(e){toast(e.message);}});}
function market(){
  const token=state.pageToken;
  $('#content').innerHTML=heading('VERIFIED SOURCE DATA','行情数据','仅接收服务器从真实公开数据源直接读取的行情。日线与报价分别更新，来源和时间可追溯。')+
  `<div class="notice">真实来源模式已启用 · 合成数据与未经核验的 CSV 已禁用。报价计划每 1 秒抓取，真实日线每 60 秒检查；抓取频率不代表交易所实时延迟保证。</div><div class="grid"><section class="panel"><h2>接入真实股票行情</h2><form id="real-import-form"><div class="field"><label for="real-market">股票市场</label><select id="real-market"><option value="CN">中国 A 股（沪深京）</option><option value="HK">香港股票</option><option value="US">美国股票</option></select></div>${field('real-symbol','数据源股票代码','sh600519','text','required maxlength="20" placeholder="A 股 sh600519 / sz000001；港股 00700；美股 AAPL"')}<p class="sub">股票必须存在于已同步的市场目录。数据源不提供完整 OHLCV 时禁止补造数据。</p><div class="error" id="real-import-error" role="alert"></div><button class="primary" type="submit">读取真实行情并开启自动更新</button></form></section><section class="panel"><h2>事实与计算结果</h2><p>价格、成交量和财报来自外部数据源；每份日线保留来源链接、抓取时间和内容校验摘要。</p><p>回测收益、模拟资金、潜力评分与未来价格情景均为计算结果，不作为真实市场成交或已发生事实展示。</p><p>休市期间的最新报价仍是最近交易时间的报价。断连或限流时保留原时间并提示异常，不刷新数据时间来伪装新行情。</p><a data-nav href="/potential">进入市场潜力分析与报价列表 →</a></section></div><section class="panel"><div class="panel-head"><h2>真实来源数据集 · 自动更新</h2></div><div id="real-datasets"></div></section><section id="dataset-detail"></section>`;
  $('#real-import-form').onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;try{await api('/api/live/datasets','POST',{market:$('#real-market').value,symbol:$('#real-symbol').value.trim()});state.data=(await api('/api/datasets')).datasets;drawRealDatasets();toast('真实来源行情已保存，服务运行期间自动更新。');}catch(e){$('#real-import-error').textContent=e.message;}finally{button.disabled=false;}};
  drawRealDatasets();
  const poll=async()=>{if(token!==state.pageToken||location.pathname!=='/market')return;try{state.data=(await api('/api/datasets')).datasets;if(token===state.pageToken)drawRealDatasets();}catch(e){toast(e.message);}if(token===state.pageToken)setTimeout(poll,5000);};setTimeout(poll,5000);
}
function drawRealDatasets(){
  if(!$('#real-datasets'))return;
  $('#real-datasets').innerHTML=state.data.length?`<div class="table-scroll"><table><thead><tr><th>真实标的 / 币种</th><th>日线区间</th><th>最近完整收盘</th><th>来源 / 抓取时间</th><th>更新状态</th><th></th></tr></thead><tbody>${state.data.map(d=>`<tr><td><strong>${escape(d.symbol)}</strong><div class="mini-label">${escape(d.currency)} · ${d.barCount} 根日线</div></td><td>${escape(d.firstDate)} — ${escape(d.lastDate)}</td><td>${money(d.lastClose)}</td><td class="wrap"><a href="${safeLink(d.source_url)}" target="_blank" rel="noopener noreferrer">${escape(d.source)}</a><div class="mini-label">源抓取 ${dateLabel(d.fetched_at)}<br>更新检查 ${dateLabel(d.checked_at)}</div></td><td>${escape(d.error||'自动检查 · 日线非逐笔报价')}</td><td><button data-real-dataset="${d.id}">查看真实日线</button></td></tr>`).join('')}</tbody></table></div>`:empty('暂无真实来源数据。选择市场和股票，从数据源直接接入。');
  document.querySelectorAll('[data-real-dataset]').forEach(b=>b.onclick=async()=>{try{const d=await api('/api/datasets/'+b.dataset.realDataset);$('#dataset-detail').innerHTML=`<section class="panel"><h2>${escape(d.symbol)} · 源日线</h2><p class="sub">${escape(d.source)} · ${dateLabel(d.provenance?.fetched_at)}<br>校验摘要 ${escape(d.provenance?.content_hash||'未知')}</p><canvas id="price-chart" class="chart" aria-label="真实日线价格曲线"></canvas><div class="table-scroll"><table><thead><tr><th>日期</th><th>开盘</th><th>最高</th><th>最低</th><th>收盘</th><th>成交量</th></tr></thead><tbody>${d.bars.slice(-10).reverse().map(x=>`<tr><td>${x.date}</td>${['open','high','low','close','volume'].map(k=>`<td>${money(x[k])}</td>`).join('')}</tr>`).join('')}</tbody></table></div></section>`;plot($('#price-chart'),d.bars.map(x=>({date:x.date,equity:x.close})));}catch(e){toast(e.message);}});
}
function backtestPage(){
  const saved=state.report?.report.parameters || {};const defaults={initialCash:100000,fast:5,slow:20,feeBps:3,slippageBps:5,maxPositionPct:80,stopLossPct:10,maxDrawdownPct:20,lotSize:1,settlementDays:0,annualDays:252,aiBuyThreshold:0.008,aiSellThreshold:-0.008,aiLgbmWeight:0.6,aiHorizon:5};
  $('#content').innerHTML=heading('STRATEGY RESEARCH','策略回测','以参数化策略或本地 AI 策略模型（Kronos + LightGBM Alpha158）验证研究假设。报告保存输入参数、费用与逐笔成交。')+
  `<section class="panel"><div class="panel-head"><h2>配置研究任务</h2><span class="pill">日线 · 仅做多 · 无杠杆</span></div>${!state.data.length?'<div class="notice warn">请先到行情数据页导入至少一份日线数据。</div>':''}<form id="backtest-form"><div class="form-grid"><div class="field"><label for="datasetId">行情数据集</label><select id="datasetId" name="datasetId" required>${options(state.data,state.report?.datasetId)}</select></div><div class="field"><label for="strategy">策略</label><select id="strategy" name="strategy"><option value="turbo_offense" ${saved.strategy==='turbo_offense'?'selected':''}>⚡ 全攻全守狂暴策略（突破点火 + 浮盈加仓 + 半仓锁利）</option><option value="ai_fusion" ${saved.strategy==='ai_fusion'?'selected':''}>AI 融合策略（Kronos + LightGBM Alpha158）</option><option value="ai_lgbm" ${saved.strategy==='ai_lgbm'?'selected':''}>AI 因子策略（LightGBM Alpha158）</option><option value="sma" ${!saved.strategy||saved.strategy==='sma'?'selected':''}>双均线趋势策略</option><option value="buy_hold" ${saved.strategy==='buy_hold'?'selected':''}>买入并持有</option></select><small class="mode-inline-note" id="backtest-strategy-note">${escape(BACKTEST_STRATEGY_GUIDES[saved.strategy||'sma'])}</small></div>${field('initialCash','初始资金',saved.initialCash??defaults.initialCash,'number','min="100" max="1000000000" required')}</div><div class="form-grid">${[['fast','短均线周期',2,250],['slow','长均线周期',3,500],['aiBuyThreshold','AI 买入收益阈值',-0.1,0.2],['aiSellThreshold','AI 卖出收益阈值',-0.2,0.1],['aiLgbmWeight','AI 中 LightGBM 权重',0,1],['aiHorizon','AI 预测交易日数',1,20],['feeBps','券商佣金假设（基点）',0,1000],['slippageBps','单边滑点（基点）',0,1000],['maxPositionPct','每次建仓资金上限（%）',1,100],['stopLossPct','收盘止损阈值（%）',1,100],['maxDrawdownPct','回撤熔断阈值（%）',1,100],['annualDays','Sharpe 年化交易日数',1,366]].map(([name,label,min,max])=>field(name,label,saved[name]??defaults[name],'number',`min="${min}" max="${max}" step="${['aiBuyThreshold','aiSellThreshold'].includes(name)?'0.001':['aiLgbmWeight'].includes(name)?'0.05':['feeBps','slippageBps','maxPositionPct','stopLossPct','maxDrawdownPct'].includes(name)?'0.1':'1'}" required`)).join('')}</div><div class="notice">AI 策略：收盘时点仅使用历史日线计算 Alpha158 因子（LightGBM）与 Kronos 预测路径，融合预测收益 ≥ 买入阈值时做多，≤ 卖出阈值时离场，下一有成交量日线开盘执行。双均线：短均线高于长均线做多。回撤触发后停止新增买入。</div><div class="notice" id="backtest-market-rules">正在核验标的交易规则…</div><div class="error" id="backtest-error" role="alert"></div><div class="toolbar"><button class="primary" type="submit" ${!state.data.length?'disabled':''}>▷ 运行回测</button><button type="button" id="bt-wf-opt" ${!state.data.length?'disabled':''}>🧬 Walk-Forward 70/30 防过拟合自动寻优</button></div><div id="bt-wf-slot"></div></form></section><div id="report"></div><section class="panel"><h2>历史研究报告</h2>${historyTable(state.history)}</section>`;
  $('#strategy').onchange=e=>{const n=$('#backtest-strategy-note');if(n)n.textContent=BACKTEST_STRATEGY_GUIDES[e.target.value]||'';};
  if($('#bt-wf-opt'))$('#bt-wf-opt').onclick=async()=>{
    const btn=$('#bt-wf-opt'),slot=$('#bt-wf-slot');btn.disabled=true;btn.textContent='正在 70/30 滚动寻优…';
    try{
      const r=await api('/api/optimize/walk-forward','POST',{venue:'stock',datasetId:$('#datasetId').value});
      const rec=r.recommended||{},p=rec.params||{};
      slot.innerHTML=`<div class="notice" style="margin-top:8px"><strong>🧬 Walk-Forward 最优防过拟合参数（${escape(r.overfitStatus)}）</strong>：快线 <code>${p.fast}</code> / 慢线 <code>${p.slow}</code> / 止损 <code>${p.stopLossPct}%</code> · 样本内收益 <b>${rec.inSampleReturnPct}%</b> → 样本外盲测收益 <b class="${rec.outOfSampleReturnPct>=0?'green':'red'}">${rec.outOfSampleReturnPct}%</b>（回撤 ${rec.outOfSampleDrawdownPct}%） <button type="button" id="bt-apply-wf">⚡ 一键填入表单</button></div>`;
      $('#bt-apply-wf').onclick=()=>{if($('#strategy'))$('#strategy').value='sma';if($('#fast'))$('#fast').value=p.fast;if($('#slow'))$('#slow').value=p.slow;if($('#stopLossPct'))$('#stopLossPct').value=p.stopLossPct;toast('已填入样本外验证最优参数！');};
    }catch(e){if(slot)slot.innerHTML=`<div class="error">${escape(e.message)}</div>`;}
    finally{btn.disabled=false;btn.textContent='🧬 Walk-Forward 70/30 防过拟合自动寻优';}
  };
  $('#backtest-form').onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;button.textContent='正在计算…';try{const values=Object.fromEntries(new FormData(event.target));const datasetId=values.datasetId;delete values.datasetId;for(const key of Object.keys(values))if(key!=='strategy')values[key]=Number(values[key]);state.report=await api('/api/backtests','POST',{datasetId,parameters:values});await refresh();backtestPage();toast('回测完成，报告已保存。');$('#report').scrollIntoView({behavior:'smooth'});}catch(e){$('#backtest-error').textContent=e.message;}finally{button.disabled=false;button.textContent='▷ 运行回测';}};
  const rulePreview=async()=>{const id=$('#datasetId').value;if(!id)return;try{const d=await api('/api/datasets/'+id);if($('#datasetId')?.value===id&&$('#backtest-market-rules'))$('#backtest-market-rules').innerHTML=ruleSummary(d.tradingRules)+'<br>手数与可卖限制由后台按市场强制应用。'+(d.market==='US'?'回测资金交收按后续日线近似延后释放。':'');}catch(e){toast(e.message);}};$('#datasetId').onchange=rulePreview;rulePreview();
  if(state.report)showReport(state.report);bindHistory();
}
function showReport(value){
  const r=value.report,m=r.metrics;
  const versionNote=r.tradingRules?'规则版本 '+escape(r.tradingRules.rulesVersion):'旧版报告：未应用新增交易所规则，需要重新运行回测';
  $('#report').innerHTML=`<div class="page-head"><div><h2>${escape(value.symbol)} · 回测结果</h2><p class="sub">${r.curve[0].date} — ${r.curve.at(-1).date} · ${escape(value.currency)}</p></div><button id="export-report">导出完整 JSON 报告</button></div><div class="stats">${stat('策略总收益',pct(m.totalReturn),'期末权益 '+money(m.finalEquity),m.totalReturn>=0?'green':'red')}${stat('最大回撤',pct(m.maxDrawdown),'按日线收盘权益计算')}${stat('Sharpe（无风险利率为 0）',m.sharpe===null?'—':m.sharpe.toFixed(2),'日收益率总体标准差，按参数年化')}${stat('完成交易胜率',pct(m.winRate),m.closedTrades+' 次完成交易 / '+m.tradeCount+' 笔成交')}</div><div class="notice">${versionNote}</div><section class="panel"><div class="panel-head"><h2>资金曲线</h2><span class="pill">${m.riskHalted?'回撤熔断已触发':'回测已完成'}</span></div><div class="legend"><span><i></i>策略权益</span><span><i class="gray"></i>买入持有基准（未计费用）</span></div><canvas id="equity-chart" class="chart" aria-label="策略与基准资金曲线"></canvas><p class="footer-note">基准收益 ${pct(m.benchmarkReturn)} · 累计手续费 ${money(m.fees)} · 期末持仓 ${m.openQuantity} 股 · ${r.unfilledSignal?'期末仍有未执行信号':'无未执行信号'}</p></section><section class="panel"><h2>成交明细</h2>${r.trades.length?`<div class="table-scroll"><table><thead><tr><th>信号日期</th><th>成交日期</th><th>方向</th><th>数量</th><th>成交价</th><th>手续费</th><th>平仓盈亏</th><th>原因</th></tr></thead><tbody>${r.trades.map(t=>`<tr><td>${t.signalDate}</td><td>${t.date}</td><td class="${t.side==='buy'?'green':'red'}">${t.side==='buy'?'买入':'卖出'}</td><td>${t.quantity}</td><td>${money(t.price)}</td><td>${money(t.fee)}</td><td>${t.pnl===undefined?'—':money(t.pnl)}</td><td>${escape(t.reason)}</td></tr>`).join('')}</tbody></table></div>`:empty('当前参数和行情区间没有产生可成交信号。')}<p class="footer-note">${escape(r.methodology)}</p></section>${r.blockedExecutions?.length?`<section class="panel"><h2>未执行信号 · 市场规则限制</h2><p class="sub">共 ${r.blockedExecutions.length} 次，展示最近 20 次。完整记录保存在导出报告。</p>${r.blockedExecutions.slice(-20).map(x=>`<p>${escape(x.date)} · ${x.side==='buy'?'买入':'卖出'} · ${escape(x.reason)}</p>`).join('')}</section>`:''}`;
  plot($('#equity-chart'),r.curve);$('#export-report').onclick=()=>download(value,`backtest-${value.symbol.replace(/[^A-Za-z0-9_-]/g,'_')}.json`);
}
function plot(canvas,points){
  if(!canvas || points.length<2)return;
  const width=canvas.clientWidth || 600,height=290,dpr=window.devicePixelRatio || 1;canvas.width=width*dpr;canvas.height=height*dpr;const c=canvas.getContext('2d');c.scale(dpr,dpr);const theme=getComputedStyle(document.documentElement),gridColor=theme.getPropertyValue('--line').trim(),textColor=theme.getPropertyValue('--muted').trim(),accentColor=theme.getPropertyValue('--primary').trim();
  const l=65,t=18,w=width-l-20,h=height-t-35;const values=points.flatMap(p=>p.benchmark===undefined?[p.equity]:[p.equity,p.benchmark]);let min=Math.min(...values),max=Math.max(...values);const pad=(max-min)*.12 || max*.02 || 1;min-=pad;max+=pad;
  c.font='10px -apple-system,sans-serif';c.textAlign='right';for(let i=0;i<5;i++){const y=t+h*i/4;c.strokeStyle=gridColor;c.beginPath();c.moveTo(l,y);c.lineTo(l+w,y);c.stroke();c.fillStyle=textColor;c.fillText(money(max-(max-min)*i/4),l-10,y+3);}
  for(const [field,color] of [['benchmark','#8c9aa8'],['equity',accentColor]]){if(points[0][field]===undefined)continue;c.beginPath();points.forEach((p,i)=>{const x=l+w*i/(points.length-1),y=t+h*(max-p[field])/(max-min);i?c.lineTo(x,y):c.moveTo(x,y);});c.strokeStyle=color;c.lineWidth=field==='equity'?2:1.5;c.stroke();}
  c.fillStyle=textColor;c.textAlign='left';c.fillText(points[0].date,l,height-8);c.textAlign='right';c.fillText(points.at(-1).date,l+w,height-8);
}
function paper(){
  state.pageToken++;state.paperStream?.close();state.paperStream=null;
  $('#content').classList.remove('paper-open');
  $('#content').innerHTML=heading('PAPER TRADING / SECURITIES TERMINAL','模拟交易 · 自动交易','查看账户权益，管理自动交易参数、手动订单与每次执行记录。')+
  `<div class="notice warn">模拟成交参考自动抓取的真实源报价，加上设定滑点与手续费。报价时间超过 90 秒、抓取超过 30 秒或接口失败时禁止即时模拟成交。延迟超过该阈值的港股公开报价仅供查看。后台同时核对交易日历、交易时段、申报股数、A 股次日可卖及港美股交收。集合竞价与特殊证券资料未核验时禁止成交。资金及成交仍为模拟计算。</div><div class="grid"><section class="panel"><h2>创建模拟账户</h2><form id="account-form">${field('name','账户名称','我的模拟账户','text','required maxlength="80"')}<div class="form-grid">${field('currency','账户币种','CNY','text','required pattern="[A-Z]{3}" maxlength="3"')}${field('initialCash','初始虚拟资金',100000,'number','required min="100" max="1000000000"')}</div><button class="primary" type="submit">创建模拟账户</button></form></section><section class="panel"><h2>选择账户</h2>${state.accounts.length?`<div class="field"><label for="account-select">模拟账户</label><select id="account-select">${options(state.accounts,state.account?.id)}</select></div><button id="load-account">打开账户 →</button>`:empty('创建一个模拟账户开始验证执行流程。')}</section></div><div id="account-detail"></div>`;
  $('#account-detail').insertAdjacentHTML('beforebegin','<section class="panel" id="execution-latency"><h2>交易响应耗时</h2><p class="sub">正在读取实际本地耗时…</p></section>');
  $('#currency').outerHTML='<select id="currency" name="currency" required><option value="CNY">A 股 · CNY</option><option value="HKD">港股 · HKD</option><option value="USD">美股 · USD</option></select>';
  renderTradeLatency().catch(e=>{if($('#execution-latency'))$('#execution-latency').textContent=e.message;});
  $('#account-form').onsubmit=async e=>{e.preventDefault();e.submitter.disabled=true;try{const fields=Object.fromEntries(new FormData(e.target));fields.initialCash=Number(fields.initialCash);const value=await api('/api/paper/accounts','POST',fields);await refresh();state.account=await api('/api/paper/accounts/'+value.id);paper();toast('模拟账户已创建。');}catch(err){toast(err.message);}finally{e.submitter.disabled=false;}};
  if($('#load-account'))$('#load-account').onclick=async()=>{try{state.account=await api('/api/paper/accounts/'+$('#account-select').value);showAccount();}catch(e){toast(e.message);}};
  if(state.account)showAccount();
  const token=state.pageToken;const poll=async()=>{if(token!==state.pageToken||location.pathname!=='/paper')return;try{if(state.account){const identity=state.account.id,value=await api('/api/paper/accounts/'+identity);if(token!==state.pageToken||state.account?.id!==identity)return;state.account=value;if(token===state.pageToken)showAccount();}}catch(e){toast(e.message);}if(token===state.pageToken)setTimeout(poll,30000);};setTimeout(poll,30000);
}
function connectPaperEvents(){
  if(state.paperStream&&state.paperStreamAccount===state.account.id)return;
  state.paperStream?.close();const identity=state.account.id,token=state.pageToken;
  const stream=new EventSource('/api/paper/accounts/'+identity+'/events');state.paperStream=stream;state.paperStreamAccount=identity;
  let refreshing=false,pending=false;
  const update=async()=>{
    if(refreshing){pending=true;return;}refreshing=true;
    try{
      const account=await api('/api/paper/accounts/'+identity);
      if(token===state.pageToken&&state.account?.id===identity){state.account=account;showAccount();}
    }catch(error){if(token===state.pageToken)toast(error.message);}
    finally{refreshing=false;if(pending){pending=false;update();}}
  };
  stream.addEventListener('account',update);
}
function classicAccountMarkup(a,compatible){return `<div class="page-head"><div><h2>${escape(a.name)}</h2><p class="sub">${escape(a.currency)} · 虚拟资金</p></div><button id="export-account">导出账户记录</button></div><div class="stats">${stat('总权益',money(a.equity),'现金 + 源报价持仓估值')}${stat('可用现金',money(a.cash),'待交收 '+money(a.unsettledCash||0))}${stat('账户收益',pct(a.equity/a.initial_cash-1),'已计入成交手续费',a.equity>=a.initial_cash?'green':'red')}${stat('模拟成交',a.orders.length,'每笔保留下单时间与价格')}</div><div id="auto-control"></div><section class="panel"><h2>手动模拟订单</h2><form id="order-form"><div class="form-grid"><div class="field"><label for="order-dataset">真实来源标的</label><select name="datasetId" id="order-dataset" required>${options(compatible)}</select></div><div class="field"><label for="side">方向</label><select name="side" id="side"><option value="buy">买入</option><option value="sell">卖出</option></select></div>${field('quantity','数量（整数股）',100,'number','min="1" max="100000000" required')}${field('feeBps','券商佣金假设（基点）',3,'number','min="0" max="1000" step="0.1" required')}${field('slippageBps','单边滑点（基点）',5,'number','min="0" max="1000" step="0.1" required')}</div><div class="notice" id="order-preview"></div><div class="error" id="order-error" role="alert"></div><button class="primary" type="submit" ${!compatible.length?'disabled':''}>提交模拟订单</button></form></section><section class="panel"><h2>持仓</h2>${a.positions.length?`<div class="table-scroll"><table><thead><tr><th>标的</th><th>持有 / 可卖</th><th>总成本（含买入费用）</th><th>估值日期</th><th>市值</th><th>未实现盈亏</th></tr></thead><tbody>${a.positions.map(p=>`<tr data-live-key="${escape(p.symbol)}"><td>${escape(p.symbol)}</td><td>${p.quantity} / ${p.availableQuantity??p.quantity}<div class="mini-label">锁定 ${p.lockedQuantity||0} 股</div></td><td>${money(p.cost)}</td><td>${escape(p.markDate)}<div class="mini-label">${p.valuationMode==='public_quote'?'源报价估值':'历史收盘估值'}${p.quote?.error?' · 更新失败':''}</div></td><td>${money(p.marketValue)}</td><td class="${p.unrealizedPnl>=0?'green':'red'}">${money(p.unrealizedPnl)}</td></tr>`).join('')}</tbody></table></div>`:empty('暂无持仓。')}</section>${a.pendingSettlements?.length?`<section class="panel"><h2>待交收资金</h2>${a.pendingSettlements.map(x=>`<p>${escape(x.market)} · ${money(x.amount)} · 预计交收 ${escape(x.settlement_date)}</p>`).join('')}<p class="sub">现金账户保守策略：卖出所得交收完成后才可再次买入；待交收资金仍计入总权益。模拟资金按预计交收日当地 17:00 后释放，实际券商可用时间可能不同。</p></section>`:''}<section class="panel"><h2>模拟成交记录</h2>${a.orders.length?`<div class="table-scroll"><table><thead><tr><th>提交时间</th><th>价格日期</th><th>标的</th><th>方向</th><th>数量</th><th>价格</th><th>手续费</th></tr></thead><tbody>${a.orders.map(o=>`<tr data-live-key="${escape(o.id)}"><td>${escape(new Date(o.filled_at).toLocaleString('zh-CN'))}</td><td>${escape(o.price_date)}</td><td>${escape(o.symbol)}</td><td>${o.side==='buy'?'买入':'卖出'}</td><td>${o.quantity}</td><td>${money(o.price)}</td><td>${money(o.fee)}${o.feeBreakdown?`<div class="mini-label">${Object.entries(o.feeBreakdown).filter(([key,value])=>key!=='total'&&typeof value==='number'&&value!==0).map(([key,value])=>`${escape(({commission:'券商佣金假设',stampDuty:'印花税',exchangeHandlingFee:'经手费',securitiesManagementFee:'证管费',transferFee:'过户费',tradingFee:'交易费',sfcLevy:'SFC征费',afrcLevy:'AFRC征费',secSection31:'SEC Section 31',finraTaf:'FINRA TAF'})[key]||key)} ${money(value)}`).join(' · ')}</div>`:''}</td></tr>`).join('')}</tbody></table></div>`:empty('暂无成交记录。')}</section>`;}
function renderClassicAccount(){
  const a=state.account;const compatible=state.data.filter(d=>d.currency===a.currency);
  $('#account-detail').innerHTML=classicAccountMarkup(a,compatible);
  loadAutoControl(a.id).catch(e=>toast(e.message));
  connectPaperEvents();
  const preview=async()=>{const d=state.data.filter(d=>d.currency===a.currency).find(d=>d.id===$('#order-dataset').value);if(!d){$('#order-preview').textContent='账户币种下暂无行情数据，请先接入。';return;}try{const value=await api('/api/datasets/'+d.id);if($('#order-dataset')?.value!==d.id)return;$('#order-preview').innerHTML=ruleSummary(value.tradingRules)+'<br>当前市场：'+escape(value.marketSession?.phase||'未知')+' · 提交时后台再次校验。按交易方向计入规则内市场费；券商佣金及滑点仍为可配置假设，逐笔费用明细保存在成交记录。';}catch(e){toast(e.message);}};preview();$('#order-dataset').onchange=preview;
  $('#export-account').onclick=()=>download(state.account,'paper-account.json');
  $('#order-form').onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.setAttribute('data-paper-busy','');button.disabled=true;const values=Object.fromEntries(new FormData(event.target));values.accountId=a.id;for(const key of ['quantity','feeBps','slippageBps'])values[key]=Number(values[key]);const fingerprint=JSON.stringify(values);let key=state.retryOrders.get(fingerprint)||crypto.randomUUID();state.retryOrders.set(fingerprint,key);try{await api('/api/paper/orders','POST',{...values,idempotencyKey:key});state.retryOrders.delete(fingerprint);const updated=await api('/api/paper/accounts/'+a.id);if(state.account?.id===a.id&&$('#account-detail')){state.account=updated;showAccount();}toast('模拟订单已成交，现金与持仓已更新。');}catch(e){if(e.status && e.status<500)state.retryOrders.delete(fingerprint);if(state.account?.id===a.id&&$('#order-error'))$('#order-error').textContent=e.message;else toast(e.message);}finally{button.removeAttribute('data-paper-busy');button.disabled=false;}};
}
function loadAutoControl(accountId,syncConfig=false){
 const token=state.pageToken,epoch=state.authEpoch,pending=state.autoControlLoad;
 if(!syncConfig&&pending?.accountId===accountId&&pending.token===token&&pending.epoch===epoch)return pending.promise;
 const request={accountId,token,epoch};state.autoControlLoad=request;
 request.promise=api('/api/paper/accounts/'+accountId+'/autopilot').then(value=>{
  if(state.autoControlLoad!==request||token!==state.pageToken||epoch!==state.authEpoch||state.account?.id!==accountId||!$('#auto-control'))return;
  applyAutoControl(accountId,value,syncConfig);
 }).finally(()=>{if(state.autoControlLoad===request)state.autoControlLoad=null;});
 return request.promise;
}
function applyAutoControl(accountId,value,syncConfig=false){
 if($('#auto-control #auto-form')&&$('#terminal-auto-slot')){updateTerminalAuto(value,syncConfig);return;}
 const c=value.config,status={stopped:'已停止',waiting:'已开启 · 等待交易条件',running:'自动检查中',risk_paused:'风控触发 · 已停止'};
 const controls=[['buyScore','买入最低综合评分',60,95],['aiBuyScore','AI 买入最低评分',50,90],['aiSellScore','AI 卖出最高评分',10,50],['maxPositionPct','单股仓位上限（%）',1,60],['reservePct','保留现金比例（%）',2,80],['maxPositions','最大持仓只数',1,10],['stopLossPct','单股止损（%）',1,30],['takeProfitPct','单股止盈上限（%）',2,500],['trailingPct','从持仓峰值回落（%）',1,30],['maxDrawdownPct','账户最大回撤停止线（%）',2,50],['dailyLossPct','当日亏损停止线（%）',1,25],['maxDailyTrades','每日最多自动成交笔数',1,40],['intervalSeconds','无新报价时兜底间隔（秒）',60,3600],['feeBps','佣金假设（基点）',0,100],['slippageBps','滑点假设（基点）',0,100]];
 const aiModeVal=c.aiMode||'potential';
 $('#auto-control').innerHTML=`<section class="panel"><div class="panel-head"><h2>自动交易系统 · 模拟账户</h2><span class="badge ${value.enabled?'confirmed':'pending'}">${escape(status[value.status]||value.status)}</span></div><p class="sub">支持稳健轮动或「⚡ 全攻全守狂暴进攻」（进攻期满仓集中 Top 2~3 龙头 + 浮盈顺势金字塔加仓 + 取消 20% 低止盈封顶，一旦跌破 MA10 / 1.8x ATR 或成本保护线立即冷血砍仓）。A 股账户还可在「合约与实盘引擎」页绑定迅投 MiniQMT 自动同步实盘跟单。</p><div class="notice"><strong>模拟结果不保证接近真实交易盈亏</strong><br>只有真实报价新鲜且处于常规连续交易时段才执行。遵守申报数量、次日可卖、涨跌停和资金交收规则；开启后在本地服务后台运行，关闭页面仍运行；停止后持仓保留，可手动管理。</div><form id="auto-form"><div class="form-grid"><div class="field" id="auto-mode-field"><label for="auto-aiMode">交易信号源（策略模式）</label><select id="auto-aiMode" name="aiMode" ${value.enabled?'disabled':''}><option value="turbo_offense" ${aiModeVal==='turbo_offense'?'selected':''}>⚡ 全攻全守狂暴进攻（重仓突破 + 浮盈加仓 + 破位冷血砍仓）</option><option value="ai_fusion" ${aiModeVal==='ai_fusion'?'selected':''}>AI 融合模型（Kronos + LightGBM）</option><option value="topk_rotation" ${aiModeVal==='topk_rotation'?'selected':''}>横截面 Top-K 轮动 + 波动率配权（迷你幻方）</option><option value="hybrid" ${aiModeVal==='hybrid'?'selected':''}>八维评分 + AI 模型双确认</option><option value="potential" ${aiModeVal==='potential'?'selected':''}>原有八维综合评分</option></select></div><div class="mode-guide-wrap" id="auto-mode-guide-wrap">${autoModeGuideMarkup(aiModeVal)}</div>${controls.map(([key,label,min,max])=>field('auto-'+key,label,c[key]??(key==='aiBuyScore'?55:key==='aiSellScore'?45:0),'number',`min="${min}" max="${max}" step="${['maxPositions','maxDailyTrades','intervalSeconds'].includes(key)?'1':'0.1'}" required ${value.enabled?'disabled':''}`)).join('')}</div><div class="toolbar"><button type="button" id="auto-turbo-preset" ${value.enabled?'disabled':''}>⚡ 一键套用「全攻全守」参数</button><button type="submit" ${value.enabled?'disabled':''}>保存参数</button><button type="button" class="primary" id="auto-start" ${value.enabled?'disabled':''}>${value.status==='risk_paused'?'恢复自动交易（重设风控基准）':'开启自动交易'}</button><button type="button" id="auto-stop" ${!value.enabled?'disabled':''}>停止自动交易</button></div><p class="footer-note">账户回撤或当日亏损达到停止线时暂停自动交易，不强制清仓。恢复时重新计算风险基准。行情断连、停牌、价格跳空或锁定持仓可能导致止损无法及时执行。新报价入库后立即触发检查；无新报价时默认每 60 秒兜底检查。账户变更通过事件通知刷新。</p><div id="auto-error" class="error" role="alert"></div></form><p class="sub" id="auto-ai-status">AI 请求排队：${Number(value.aiStatus?.pending||0)}${value.aiStatus?.lastError?' · '+escape(value.aiStatus.lastError.message):''}</p><p class="sub auto-runtime-meta">最近检查：<time id="auto-last-run">${value.last_run?escape(new Date(value.last_run*1000).toLocaleString('zh-CN')):'尚未运行'}</time> · 运行期间权益峰值：<span id="auto-high-water">${value.high_water==null?'—':money(value.high_water)} ${escape(state.account.currency)}</span></p><h3 class="auto-log-heading">自动操作与跳过原因</h3><div class="auto-log">${terminalDecisionMarkup(value)}</div></section>`;
 const config=()=>({aiMode:$('#auto-aiMode')?.value||'potential',...Object.fromEntries(controls.map(([key])=>[key,Number($('#auto-'+key).value)]))});
 const change=async(enabled,withConfig)=>{if(withConfig&&!$('#auto-form').reportValidity())return;try{await api('/api/paper/accounts/'+accountId+'/autopilot','POST',{enabled,...(withConfig?{config:config()}:{})});await loadAutoControl(accountId,true);toast(enabled?'自动模拟交易已开启。':'自动模拟交易已停止，持仓保留。');}catch(e){$('#auto-error').textContent=e.message;}};
 $('#auto-aiMode').onchange=e=>window.syncAutoModeGuide(e.target.value);
 $('#auto-turbo-preset').onclick=()=>{
  const preset={aiMode:'turbo_offense',aiBuyScore:58,aiSellScore:46,maxPositionPct:45,reservePct:5,maxPositions:3,stopLossPct:6,takeProfitPct:200,trailingPct:8,maxDrawdownPct:22,dailyLossPct:8,maxDailyTrades:18};
  for(const [k,v] of Object.entries(preset)){const el=$('#auto-'+k);if(el){el.value=v;el.dispatchEvent(new Event('input'));}}
  window.syncAutoModeGuide('turbo_offense');
  toast('已填入「全攻全守」集中进攻 + 冷血止损预设，点击「保存参数」或「开启自动交易」生效。');
 };
 $('#auto-form').onsubmit=async e=>{e.preventDefault();try{await api('/api/paper/accounts/'+accountId+'/autopilot','POST',{enabled:false,config:config()});await loadAutoControl(accountId,true);toast('自动交易参数已保存。');}catch(error){$('#auto-error').textContent=error.message;}};
 $('#auto-start').onclick=()=>change(true,true);$('#auto-stop').onclick=()=>change(false,false);
 if(typeof decorateTerminalAuto==='function')decorateTerminalAuto(value);
}
function terminalDecisionMarkup(value){return value.events.length?`<table><thead><tr><th>时间</th><th>操作</th><th>原因与结果</th></tr></thead><tbody>${value.events.map(e=>`<tr data-live-key="${escape(e.created_at+'|'+e.kind+'|'+e.message)}"><td>${escape(new Date(e.created_at).toLocaleString('zh-CN'))}</td><td>${escape(({filled:'自动成交',wait:'等待',skip:'跳过',risk:'风控停止',cycle:'检查完成',control:'运行控制',error:'异常'})[e.kind]||e.kind)}</td><td class="wrap"><strong>${escape(e.message)}</strong><div class="mini-label">${[e.detail.symbol,e.detail.side?e.detail.side==='buy'?'买入':'卖出':null,e.detail.quantity?e.detail.quantity+' 股':null,e.detail.phase,e.detail.reason,e.detail.equity!=null?'权益 '+money(e.detail.equity):null,e.detail.order?.price!=null?'成交价 '+money(e.detail.order.price):null].filter(x=>x!=null).map(escape).join(' · ')}</div></td></tr>`).join('')}</tbody></table>`:empty('尚未产生自动操作记录。保存参数后，点击“开启自动交易”。');}
async function review(path){
  const mapping={'/strategy/role':['strategy','question'],'/strategy/scope':['strategy','out_of_scope'],'/execution/scope':['execution','question'],'/execution/outscope':['execution','out_of_scope'],'/data/scope':['data','question'],'/data/outscope':['data','out_of_scope'],'/summary/checklist':['all','all']};
  if(mapping[path])[state.reviewTab,state.kind]=mapping[path];
  const draftKey='quantlab-draft:'+state.user.username;let draft={};try{draft=JSON.parse(draftStorage.getItem(draftKey)||'{}');}catch{}
  $('#content').innerHTML=heading('REQUIREMENTS REVIEW','需求评审','将原始想法整理为策略、执行和数据边界，保留每项决定与来源。')+
  `<section class="panel"><div class="panel-head"><h2>记录想法，创建评审项目</h2><span class="pill">保留原文 · 未知项待确认</span></div><form id="project-form"><div class="field"><label for="idea">你的量化系统想法</label><textarea id="idea" name="idea" required maxlength="10000" placeholder="描述目标市场、策略想法、AI 角色、交易阶段与数据要求…">${escape(draft.idea||'')}</textarea><small>草稿保存在本机浏览器；最长 10000 字。生成清单中的建议需逐项评审。</small></div><div class="form-grid">${field('sourceVersion','需求版本',draft.sourceVersion||'0.1.0','text','required pattern="[0-9]+\\.[0-9]+\\.[0-9]+"')}<div class="field"><label for="generator">清单生成方式</label><select name="generator" id="generator"><option value="template">本地评审模板（无需模型）</option><option value="gateway">AI 模型网关（需后台配置）</option></select></div></div><p class="footer-note">选择 AI 网关会将原始想法发送至后台配置的模型服务，请先确认输入内容适合发送。</p><div class="error" id="project-error" role="alert"></div><button class="primary" type="submit">保存并生成评审清单 →</button></form></section><div class="grid"><section class="panel"><h2>评审项目</h2>${state.projects.length?state.projects.map(p=>`<div class="project-card" tabindex="0" role="button" data-project="${p.projectId}"><div class="item-head"><strong>${escape(p.idea.slice(0,50))}${p.idea.length>50?'…':''}</strong>${badge(p.status)}</div><div class="item-meta">版本 ${escape(p.sourceVersion)} · ${p.generator==='template'?'本地模板':'AI 网关'} · ${new Date(p.createdAt).toLocaleDateString('zh-CN')}</div></div>`).join(''):empty('暂无项目。先记录你的想法。')}</section><section class="panel"><h2>评审确认门</h2><p class="sub">每个问题、假设与范围外事项都需要决定和依据。暂缓项保留为未完成事项，全部确认后才能结束评审。</p><div class="step"><span class="step-num">S</span><div><strong>策略角色与验证</strong><p>AI 决策权限、策略来源、回测标准和风险边界。</p></div></div><div class="step"><span class="step-num">E</span><div><strong>市场与执行</strong><p>目标市场、模拟或实盘阶段、接口授权和异常处理。</p></div></div><div class="step"><span class="step-num">D</span><div><strong>数据来源与合规</strong><p>使用许可、数据范围、访问权限和上线验收。</p></div></div></section></div><div id="project-detail"></div>`;
  $('#idea').oninput=()=>{const value=Object.fromEntries(new FormData($('#project-form')));draftStorage.setItem(draftKey,JSON.stringify({...value,idempotencyKey:crypto.randomUUID()}));};
  $('#sourceVersion').oninput=$('#idea').oninput;$('#generator').onchange=$('#idea').oninput;
  $('#project-form').onsubmit=async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;try{const values=Object.fromEntries(new FormData(event.target));let stored={};try{stored=JSON.parse(draftStorage.getItem(draftKey)||'{}');}catch{}const key=stored.idempotencyKey || crypto.randomUUID();draftStorage.setItem(draftKey,JSON.stringify({...values,idempotencyKey:key}));const result=await api('/api/projects','POST',{...values,idempotencyKey:key});state.project=result.projectId;draftStorage.removeItem(draftKey);await refresh();await review(path);await showProject(result.projectId);toast('项目已保存。');}catch(e){$('#project-error').textContent=e.message;}finally{button.disabled=false;}};
  document.querySelectorAll('[data-project]').forEach(button=>{const open=()=>showProject(button.dataset.project).catch(e=>toast(e.message));button.onclick=open;button.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}};});
  if(state.project)await showProject(state.project);
}
async function showProject(project){
  state.project=project;const token=state.pageToken;const [p,list,audit]=await Promise.all([api('/api/projects/'+project),api('/api/projects/'+project+'/checklist'),api('/api/projects/'+project+'/audit')]);
  if(token!==state.pageToken || state.project!==project || !$('#project-detail'))return;
  const items=[...list.items,...(list.outOfScopeItems||[])];const visible=items.filter(i=>(state.reviewTab==='all'||state.reviewTab===i.direction)&&(state.kind==='all'||state.kind===i.kind));
  $('#project-detail').innerHTML=`<section class="panel"><div class="panel-head"><h2>项目评审清单</h2>${badge(p.status)}</div><p>${escape(p.idea)}</p><p class="sub">${escape(p.promptVersion)} · ${p.generator==='template'?'本地模板建议，未经 AI 推理':'AI 网关结构化输出，需人工核对'} · ${p.confirmedCount}/${p.totalCount} 项已确认</p><progress value="${p.confirmedCount}" max="${p.totalCount||1}"></progress><div class="toolbar"><button id="export-project">导出需求 JSON</button><button id="export-markdown">导出评审 Markdown</button><button class="primary" id="confirm-project" ${p.status!=='waiting_confirmation'||p.confirmedCount!==p.totalCount?'disabled':''}>完成评审</button></div>${p.error?`<div class="notice warn">${escape(p.error)} <button id="template-takeover">用本地模板创建评审副本</button></div>`:''}</section><section class="panel"><div class="tabs">${['all','strategy','execution','data'].map(d=>`<button data-tab="${d}" class="${state.reviewTab===d?'selected':''}">${labels[d]||'全部方向'}</button>`).join('')}</div><div class="tabs">${['all','question','assumption','out_of_scope'].map(d=>`<button data-kind="${d}" class="${state.kind===d?'selected':''}">${labels[d]||'全部类型'}</button>`).join('')}</div>${visible.length?visible.map(i=>`<article class="item"><div class="item-head"><h3>${escape(i.title)}</h3>${badge(i.status)}</div><div class="item-meta">${labels[i.direction]} · ${labels[i.kind]} · 来源 ${escape(i.sourceScenarioId)}</div><p>${escape(i.reason)}</p><label class="mini-label" for="note-${i.id}">决定与依据</label><textarea id="note-${i.id}" maxlength="2000" placeholder="填写明确的决定、验收要求或暂缓理由…" ${p.status!=='waiting_confirmation'?'disabled':''}>${escape(savedNote(project,i))}</textarea><div class="toolbar">${['confirmed','deferred','pending'].map(s=>`<button data-item="${i.id}" data-status="${s}" data-revision="${i.revision}" ${p.status!=='waiting_confirmation'?'disabled':''}>${s==='confirmed'?'确认并保存':s==='deferred'?'暂缓并保存':'恢复待确认'}</button>`).join('')}</div></article>`).join(''):empty(p.status==='queued'||p.status==='running'?'正在生成清单，完成后自动刷新。':'当前分组暂无清单项。')}</section><section class="panel"><h2>项目审计轨迹</h2><div class="table-scroll"><table><thead><tr><th>时间</th><th>事件</th><th>详情（不记录原文或凭证）</th></tr></thead><tbody>${audit.events.map(e=>`<tr><td>${escape(new Date(e.occurred_at).toLocaleString('zh-CN'))}</td><td>${escape({project_created:'项目创建',status_changed:'状态变更',checklist_updated:'清单变更'}[e.event_type]||e.event_type)}</td><td class="wrap mono">${escape(e.detail)}</td></tr>`).join('')}</tbody></table></div></section>`;
  document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{state.reviewTab=b.dataset.tab;showProject(project).catch(e=>toast(e.message));});
  document.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{state.kind=b.dataset.kind;showProject(project).catch(e=>toast(e.message));});
  document.querySelectorAll('#project-detail textarea').forEach(input=>input.oninput=()=>draftStorage.setItem(noteKey(project,input.id.replace('note-','')),input.value));
  document.querySelectorAll('[data-item]').forEach(b=>b.onclick=async()=>{b.disabled=true;try{await api(`/api/projects/${project}/checklist/${b.dataset.item}`,'PATCH',{status:b.dataset.status,note:$('#note-'+b.dataset.item).value,revision:Number(b.dataset.revision)});draftStorage.removeItem(noteKey(project,b.dataset.item));await showProject(project);toast('评审决定已保存。');}catch(e){toast(e.message);b.disabled=false;}});
  $('#confirm-project').onclick=async()=>{try{await api('/api/projects/'+project+'/confirm','POST',{});await refresh();await showProject(project);toast('全部清单已确认，评审完成。');}catch(e){toast(e.message);}};
  if($('#template-takeover'))$('#template-takeover').onclick=async()=>{try{const next=await api('/api/projects','POST',{idea:p.idea,sourceVersion:p.sourceVersion,generator:'template',idempotencyKey:crypto.randomUUID()});await refresh();await showProject(next.projectId);toast('已创建模板评审副本，原失败项目仍保留。');}catch(e){toast(e.message);}};
  $('#export-project').onclick=async()=>{try{download(await api('/api/projects/'+project+'/export'),'requirements-'+project+'.json');}catch(e){toast(e.message);}};
  $('#export-markdown').onclick=()=>download(`# 量化需求评审\n\n原始想法：${p.idea}\n\n状态：${labels[p.status]}\n\n生成方式：${p.generator}\n\n`+items.map(i=>`## ${labels[i.direction]} · ${i.title}\n\n类型：${labels[i.kind]}；状态：${labels[i.status]}；来源：${i.sourceScenarioId}\n\n说明：${i.reason}\n\n决定：${i.note || '尚未填写'}\n`).join('\n'),'requirements-review.md','text/markdown');
  if(['queued','running'].includes(p.status))setTimeout(()=>{if(token===state.pageToken&&state.project===project&&$('#project-detail'))showProject(project).catch(e=>toast(e.message));},1000);
}
(async()=>{const epoch=state.authEpoch;try{const user=await api('/api/auth/me');state.user=user;state.csrf=user.csrfToken;await render();}catch{if(epoch===state.authEpoch)authPage();}})();
