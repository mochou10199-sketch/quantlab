'use strict';
const paperMarkets={CN:{name:'A 股',currency:'CNY'},HK:{name:'港股',currency:'HKD'},US:{name:'美股',currency:'USD'}};
const terminalState={market:'CN',range:'all',metric:'equity',query:'',rows:[],poolMarket:null,request:0,accountByMarket:{},timerToken:null,renewedAt:0};
const initialTerminalState=JSON.stringify(terminalState);
window.addEventListener('workspace-reset',()=>{const request=terminalState.request+1;for(const key of Object.keys(terminalState))delete terminalState[key];Object.assign(terminalState,JSON.parse(initialTerminalState),{request});});
const terminalPercent=value=>value==null?'—':(value*100).toFixed(2)+'%';
const terminalPrice=(value,market=terminalState.market)=>value==null?'—':Number(value).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:market==='HK'?3:2});
const terminalDirection=value=>value>0?'quote-rise':value<0?'quote-fall':'quote-flat';
function terminalMarketButtons(){return `<div class="terminal-markets" aria-label="模拟交易市场">${Object.entries(paperMarkets).map(([key,m])=>`<button data-paper-market="${key}" aria-pressed="${terminalState.market===key}" class="${terminalState.market===key?'selected':''}">${m.name}<small>${m.currency}</small></button>`).join('')}</div>`;}
function bindTerminalMarkets(){document.querySelectorAll('[data-paper-market]').forEach(button=>button.onclick=()=>switchPaperMarket(button.dataset.paperMarket).catch(e=>toast(e.message)));}
async function switchPaperMarket(market){
 const config=paperMarkets[market];terminalState.market=market;terminalState.query='';terminalState.rows=[];terminalState.poolMarket=null;
 const candidates=state.accounts.filter(a=>a.currency===config.currency);
 const account=candidates.find(a=>a.id===terminalState.accountByMarket[market])||candidates[0];
 state.paperStream?.close();state.paperStream=null;
 if(account){const value=await api('/api/paper/accounts/'+account.id);if(terminalState.market!==market)return;state.account=value;showAccount();}
 else{
  state.account=null;$('#content').classList.add('paper-open');
  $('#account-detail').innerHTML=`<div class="terminal-heading"><div><div class="eyebrow">PAPER TRADING TERMINAL</div><h1>模拟交易 · ${config.name}</h1><p class="sub">${config.name}使用 ${config.currency} 模拟资金，分别记账。</p></div>${terminalMarketButtons()}<button id="paper-return">返回账户列表</button></div><section class="panel terminal-new-account"><h2>创建${config.name}模拟账户</h2><p class="sub">该市场还没有对应币种的账户。设置初始虚拟资金后即可打开交易终端，现有账户资金不进行自动换汇。</p><form id="terminal-create">${field('terminal-name','账户名称',config.name+'模拟账户','text','required maxlength="80"')}${field('terminal-cash','初始虚拟资金（'+config.currency+'）',100000,'number','required min="100" max="1000000000"')}<button class="primary" type="submit">创建并打开账户</button><div class="error" id="terminal-create-error"></div></form></section>`;
  bindTerminalMarkets();$('#paper-return').onclick=returnPaperAccounts;
  $('#terminal-create').onsubmit=async event=>{
   event.preventDefault();event.submitter.disabled=true;
   try{const created=await api('/api/paper/accounts','POST',{name:$('#terminal-name').value,currency:config.currency,initialCash:Number($('#terminal-cash').value)});await refresh();if(terminalState.market!==market)return;state.account=await api('/api/paper/accounts/'+created.id);showAccount();}
   catch(e){if($('#terminal-create-error'))$('#terminal-create-error').textContent=e.message;}
   finally{event.submitter.disabled=false;}
  };
 }
}
function returnPaperAccounts(){state.paperStream?.close();state.paperStream=null;state.account=null;terminalState.timerToken=null;paper();}
function showAccount(){
 if($('#account-detail')?.dataset.accountId===state.account?.id&&$('#account-detail .terminal-workspace')){updatePaperTerminal();return;}
 renderClassicAccount();renderPaperTerminal();
}
// Keep the mounted terminal, forms, focused controls and scrolling containers alive.
// Patch only changed text/attributes; never clear a live region before new data arrives.
function patchPaperRegion(target,markup){
 if(!target)return;
 if(target.innerHTML===markup)return;
 const scrolls=[target,...target.querySelectorAll('.table-scroll')].map(element=>{
  const top=element.scrollTop,left=element.scrollLeft,bounds=element.getBoundingClientRect();
  const anchor=top>0?[...element.querySelectorAll('tr[data-live-key]')].find(row=>row.getBoundingClientRect().bottom>bounds.top):null;
  return{element,top,left,key:anchor?.getAttribute('data-live-key'),offset:anchor?anchor.getBoundingClientRect().top-bounds.top:null};
 });
 const template=document.createElement('template');template.innerHTML=markup;
 const key=node=>node.nodeType===Node.ELEMENT_NODE?(node.getAttribute('data-live-key')||node.getAttribute('data-stock-research')):null;
 const patch=(parent,next)=>{
  let index=0;
  for(const fresh of [...next.childNodes]){
   let current=parent.childNodes[index];
   const freshKey=key(fresh);
   if(freshKey&&key(current||{})!==freshKey){
    const match=[...parent.childNodes].slice(index).find(node=>key(node)===freshKey);
    if(match){parent.insertBefore(match,current||null);current=match;}
    else{parent.insertBefore(fresh.cloneNode(true),current||null);index++;continue;}
   }
   if(!current)parent.append(fresh.cloneNode(true));
   else if(current.nodeType!==fresh.nodeType||current.nodeName!==fresh.nodeName)current.replaceWith(fresh.cloneNode(true));
   else if(current.nodeType===Node.TEXT_NODE){if(current.nodeValue!==fresh.nodeValue)current.nodeValue=fresh.nodeValue;}
   else if(current.nodeType===Node.ELEMENT_NODE&&!current.hasAttribute('data-paper-busy')){
    for(const attr of [...current.attributes])if(!(current.tagName==='DETAILS'&&attr.name==='open')&&!fresh.hasAttribute(attr.name))current.removeAttribute(attr.name);
    for(const attr of [...fresh.attributes])if(!(current.tagName==='DETAILS'&&attr.name==='open')&&current.getAttribute(attr.name)!==attr.value)current.setAttribute(attr.name,attr.value);
    patch(current,fresh);
   }
   index++;
  }
  while(parent.childNodes.length>index)parent.lastChild.remove();
 };
 patch(target,template.content);
 for(const {element,top,left,key,offset}of scrolls){
  if(!element.isConnected)continue;
  element.scrollLeft=left;element.scrollTop=top;
  if(key){const anchor=[...element.querySelectorAll('tr[data-live-key]')].find(row=>row.getAttribute('data-live-key')===key);if(anchor)element.scrollTop+=anchor.getBoundingClientRect().top-element.getBoundingClientRect().top-offset;}
 }
}
function renderTerminalDecisions(value){
 const target=$('#terminal-decision-list');if(!target)return;
 const markup=terminalDecisionMarkup(value);
 if(target.scrollTop>2&&target.querySelector('tbody tr')){
  if(target.innerHTML!==markup){terminalState.pendingDecisions={accountId:state.account.id,markup};const button=$('#terminal-latest-decisions');if(button)button.hidden=false;}
  return;
 }
 terminalState.pendingDecisions=null;const button=$('#terminal-latest-decisions');if(button)button.hidden=true;
 patchPaperRegion(target,markup);
}
function flushTerminalDecisions(){
 const pending=terminalState.pendingDecisions,target=$('#terminal-decision-list');
 if(!pending||pending.accountId!==state.account?.id||!target)return;
 terminalState.pendingDecisions=null;target.scrollTop=0;patchPaperRegion(target,pending.markup);target.scrollTop=0;
 const button=$('#terminal-latest-decisions');if(button)button.hidden=true;
}
function setPaperText(target,value){if(target&&target.textContent!==String(value)){if(target.childNodes.length===1&&target.firstChild.nodeType===Node.TEXT_NODE)target.firstChild.nodeValue=value;else target.textContent=value;}}
function setPaperDisabled(target,value){if(target&&target.disabled!==Boolean(value))target.disabled=Boolean(value);}
function terminalAssetsMarkup(a){
 const t=a.terminal||{},pnl=a.equity-a.initial_cash,day=t.daySnapshotPnl;
 return stat('账户总资产',money(a.equity),`<span class="${terminalDirection(pnl)}">${pnl>0?'+':''}${money(pnl)} · ${terminalPercent(a.equity/a.initial_cash-1)}</span>`)+
 stat('持仓市值',money(t.marketValue??a.positions.reduce((sum,p)=>sum+p.marketValue,0)),a.positions.length+' 只持仓 · 使用率 '+terminalPercent(t.capitalUsage))+
 stat('可用现金',money(a.cash),'待交收 '+money(a.unsettledCash||0))+
 stat('今日采样盈亏',day==null?'—':(day>0?'+':'')+money(day),t.dayBaselineAt?'从今日首个采样起算':'尚无当日采样基线',terminalDirection(day));
}
function updatePaperTerminal(){
 const a=state.account,market=terminalState.market,scrollX=window.scrollX,scrollY=window.scrollY;
 patchPaperRegion($('.terminal-assets'),terminalAssetsMarkup(a));
 const positions=$('#terminal-positions-slot');if(!positions.firstElementChild)positions.innerHTML='<section class="panel"></section>';
 patchPaperRegion(positions.firstElementChild,terminalPositionsMarkup(a,market));
 bindTerminalPositionResearch(positions);
 const template=document.createElement('template');template.innerHTML=classicAccountMarkup(a,[]);
 for(const [title,id]of [['模拟成交记录','terminal-orders-slot'],['待交收资金','terminal-settlements-slot']]){
  const section=[...template.content.querySelectorAll('section')].find(s=>s.querySelector('h2')?.textContent===title);
  if(title==='模拟成交记录')section?.querySelectorAll('tbody tr').forEach((row,i)=>row.cells[5].textContent=terminalPrice(a.orders[i].price,market));
  patchPaperRegion($('#'+id),section?.outerHTML||'');
 }
 const select=$('#order-dataset'),selected=select.value,compatible=state.data.filter(d=>d.currency===a.currency);
 patchPaperRegion(select,options(compatible,selected));if(compatible.some(d=>d.id===selected))select.value=selected;
 const submit=$('#order-form button[type=submit]');if(!submit.hasAttribute('data-paper-busy'))submit.disabled=!compatible.length;
 renderTerminalChart();renderTerminalRisk();loadAutoControl(a.id).catch(e=>toast(e.message));loadTerminalProAnalytics(a.id).catch(()=>{});loadTerminalConditionals(a.id).catch(()=>{});
 if(window.scrollX!==scrollX||window.scrollY!==scrollY)window.scrollTo(scrollX,scrollY);
}
function renderPaperTerminal(){
 const a=state.account,t=a.terminal||{},market=t.market||Object.keys(paperMarkets).find(k=>paperMarkets[k].currency===a.currency);
 if(!market)return;
 terminalState.market=market;terminalState.accountByMarket[market]=a.id;
 $('#content').classList.add('paper-open');const root=$('#account-detail');
 root.dataset.accountId=a.id;terminalState.control=null;terminalState.pendingDecisions=null;
 $('#content > #execution-latency')?.remove();
 const manual=root.querySelector('section:has(#order-form)'),auto=root.querySelector('#auto-control'),exportButton=root.querySelector('#export-account');
 const sections=[...root.querySelectorAll(':scope>section')],positions=sections.find(s=>s.querySelector('h2')?.textContent==='持仓'),orders=sections.find(s=>s.querySelector('h2')?.textContent==='模拟成交记录'),settlements=sections.find(s=>s.querySelector('h2')?.textContent==='待交收资金');
 const pnl=a.equity-a.initial_cash,day=t.daySnapshotPnl,matching=state.accounts.filter(x=>x.currency===a.currency);
 root.innerHTML=`<div class="terminal-heading"><div><div class="eyebrow">PAPER TRADING TERMINAL</div><h1>模拟交易 · 自动交易</h1><p class="sub">${escape(a.name)} · ${paperMarkets[market].name} · ${a.currency} 虚拟资金（已启用阶梯分批止盈 + 反马丁动态火力）</p></div><div class="terminal-heading-actions">${terminalMarketButtons()}<select class="terminal-account-select" id="terminal-account-select" aria-label="切换当前市场账户">${options(matching,a.id)}</select><button type="button" class="btn-nuclear" id="paper-panic-flatten" title="停止自动机、撤销全部挂单并市价清仓可卖持仓">🚨 一键清仓避险</button><button id="paper-return">账户列表</button><span id="terminal-export-slot"></span></div></div><div class="terminal-workspace"><div class="terminal-main"><div class="stats terminal-assets">${stat('账户总资产',money(a.equity),`<span class="${terminalDirection(pnl)}">${pnl>0?'+':''}${money(pnl)} · ${terminalPercent(a.equity/a.initial_cash-1)}</span>`)}${stat('持仓市值',money(t.marketValue??a.positions.reduce((sum,p)=>sum+p.marketValue,0)),a.positions.length+' 只持仓 · 使用率 '+terminalPercent(t.capitalUsage))}${stat('可用现金',money(a.cash),'待交收 '+money(a.unsettledCash||0))}${stat('今日采样盈亏',day==null?'—':(day>0?'+':'')+money(day),t.dayBaselineAt?'从今日首个采样起算':'尚无当日采样基线',terminalDirection(day))}</div><section class="panel terminal-equity"><div class="panel-head"><h2>账户净值曲线</h2><div class="terminal-chart-tabs">${[['equity','总资产'],['return','累计收益率'],['drawdown','采样回撤'],['usage','资金使用率']].map(([key,label])=>`<button data-equity-metric="${key}" class="${terminalState.metric===key?'selected':''}">${label}</button>`).join('')}</div><div class="terminal-chart-tabs">${[['30','近一月'],['90','近三月'],['365','近一年'],['all','全部']].map(([key,label])=>`<button data-equity-range="${key}" class="${terminalState.range===key?'selected':''}">${label}</button>`).join('')}</div></div><div id="terminal-equity-chart"></div><p class="footer-note">${escape(t.historyNote||'尚无可用的实际采样记录。')} 当前展示最多最近 3000 个存档采样及本次估值。</p></section><div class="terminal-lower"><div id="terminal-positions-slot"></div><section class="panel terminal-watch"><div class="panel-head"><h2>${paperMarkets[market].name} · 股票池</h2><span class="pill">真实来源</span></div><form id="paper-terminal-search"><input id="terminal-query" aria-label="搜索当前市场股票" placeholder="搜索名称或代码" value="${escape(terminalState.query)}" maxlength="100"><button type="submit">搜索</button></form><div id="terminal-stock-pool"></div><p class="footer-note">加入交易后读取真实日线，作为可下单标的。报价保留源时间。</p></section><section class="panel terminal-decisions"><div class="panel-head"><h2>最近交易决策</h2><button id="terminal-latest-decisions" hidden>有新记录 · 查看最新</button><button id="terminal-show-records">成交记录 ↓</button></div><div id="terminal-decision-list">${empty('正在读取实际操作记录…')}</div></section></div><div id="terminal-orders-slot"></div><div id="terminal-settlements-slot"></div><details class="terminal-details"><summary>模拟执行说明与响应耗时</summary><p class="sub">模拟成交仅在已核验的常规交易时段、新鲜报价及有效证券规则下执行。A股次日可卖，港美股卖出资金按交收规则释放。账户资金与成交均为模拟计算。</p><section class="panel" id="execution-latency"></section></details></div><aside class="terminal-side"><div id="terminal-auto-slot"></div><section class="panel terminal-risk"><div class="panel-head"><h2>实战归因 & 反马丁火力</h2><span id="terminal-sizing-badge" class="badge confirmed">1.00x</span></div><div id="terminal-pro-analytics"><p class="sub">正在核算盈亏归因…</p></div></section><section class="panel terminal-risk"><div class="panel-head"><h2>风险状态</h2><span id="terminal-risk-status" class="pill">等待检查</span></div><div id="terminal-risk-metrics"></div></section><div id="terminal-manual-slot"></div><section class="panel" id="terminal-cond-panel"><div class="panel-head"><h2>🎯 智能条件单 / 预埋狙击</h2><span class="pill">休市可挂</span></div><div id="terminal-cond-form-slot"></div><div id="terminal-cond-list-slot"></div></section></aside></div>`;
 if(!root.querySelector('#market-feed-status'))root.querySelector('.terminal-heading')?.insertAdjacentHTML('afterend','<section class="panel feed-status-panel" id="market-feed-status"><div class="panel-head"><h2>行情接入与延迟</h2><div class="feed-status-actions"><span class="pill warn">公开快照 · 非交易所直连</span><button type="button" id="market-feed-toggle" aria-expanded="true">收起行情状态</button></div></div><div class="feed-status-body"><p class="sub">正在读取行情来源状态…</p></div></section>');
 $('#terminal-export-slot').append(exportButton);$('#terminal-auto-slot').append(auto);$('#terminal-manual-slot').append(manual);
 if(positions)$('#terminal-positions-slot').append(positions);if(orders)$('#terminal-orders-slot').append(orders);if(settlements)$('#terminal-settlements-slot').append(settlements);
 if(positions){patchPaperRegion(positions,terminalPositionsMarkup(a,market));bindTerminalPositionResearch(positions);}
 orders?.querySelectorAll('tbody tr').forEach((row,i)=>{if(a.orders[i]&&row.cells[5])row.cells[5].textContent=terminalPrice(a.orders[i].price,market);});
 bindTerminalMarkets();$('#paper-return').onclick=returnPaperAccounts;
 $('#paper-panic-flatten').onclick=async()=>{
  if(!confirm('确定执行「一键清仓避险」？将立即停止自动交易、撤销全部未触发条件挂单，并市价卖出全部可卖持仓（当日买入 T+1 锁定部分将保留）。'))return;
  try{
   const res=await api('/api/paper/accounts/'+a.id+'/flatten','POST',{});
   toast(`已避险：停机 + 撤单 ${res.cancelledConditionals} 笔 + 市价平仓 ${res.closedPositions.length} 只`);
   state.account=await api('/api/paper/accounts/'+a.id);showAccount();
  }catch(e){toast(e.message);}
 };
 $('#terminal-account-select').onchange=async event=>{const identity=event.target.value;try{const value=await api('/api/paper/accounts/'+identity);if($('#terminal-account-select')?.value!==identity)return;state.account=value;showAccount();}catch(e){toast(e.message);}};
 document.querySelectorAll('[data-equity-metric]').forEach(b=>b.onclick=()=>{terminalState.metric=b.dataset.equityMetric;renderTerminalChart();});
 document.querySelectorAll('[data-equity-range]').forEach(b=>b.onclick=()=>{terminalState.range=b.dataset.equityRange;renderTerminalChart();});
 $('#terminal-show-records').onclick=()=>$('#terminal-orders-slot').scrollIntoView({behavior:'smooth',block:'start'});
 $('#terminal-latest-decisions').onclick=flushTerminalDecisions;
 $('#terminal-decision-list').addEventListener('scroll',()=>{if($('#terminal-decision-list')?.scrollTop<=2)flushTerminalDecisions();},{passive:true});
 $('#paper-terminal-search').onsubmit=event=>{event.preventDefault();terminalState.query=$('#terminal-query').value;loadTerminalPool().catch(e=>toast(e.message));};
 renderTerminalChart();renderTerminalRisk();renderTradeLatency().catch(()=>{});renderMarketFeedStatus().catch(()=>{});renderTerminalCondForm(a.id,market);loadTerminalProAnalytics(a.id).catch(()=>{});loadTerminalConditionals(a.id).catch(()=>{});
 if(terminalState.poolMarket===market)renderTerminalPool();else loadTerminalPool().catch(e=>toast(e.message));
 startTerminalPoolUpdates();
}
function renderTerminalChart(){
 const a=state.account,t=a?.terminal;if(!$('#terminal-equity-chart')||!t)return;
 const history=t.history||[],signature=JSON.stringify([a.id,terminalState.metric,terminalState.range,a.equity,t.currentDrawdown,t.marketValue,history.length,history[0]?.observed_at,history.at(-1)?.observed_at,a.positions.map(p=>Boolean(p.quote?.fresh)),terminalState.range==='all'?0:Math.floor(Date.now()/60000)]);
 if(terminalState.chartSignature===signature&&$('#terminal-equity-chart svg'))return;
 terminalState.chartSignature=signature;
 let rows=[...(t.history||[])];rows.push({observed_at:t.currentObservedAt,equity:a.equity,drawdown:t.currentDrawdown,market_value:t.marketValue});
 if(terminalState.range!=='all'){const cutoff=Date.now()-Number(terminalState.range)*86400000;rows=rows.filter(r=>Date.parse(r.observed_at)>=cutoff);}
 rows=rows.filter(r=>r.observed_at&&Number.isFinite(r.equity));
 const value=r=>terminalState.metric==='return'?100*(r.equity/a.initial_cash-1):terminalState.metric==='drawdown'?100*r.drawdown:terminalState.metric==='usage'?(r.equity?100*r.market_value/r.equity:0):r.equity;
 const data=rows.map(r=>({...r,value:value(r)})).filter(r=>Number.isFinite(r.value));
 document.querySelectorAll('[data-equity-metric]').forEach(b=>b.classList.toggle('selected',b.dataset.equityMetric===terminalState.metric));document.querySelectorAll('[data-equity-range]').forEach(b=>b.classList.toggle('selected',b.dataset.equityRange===terminalState.range));
 if(!data.length){patchPaperRegion($('#terminal-equity-chart'),empty('所选期间没有实际账户采样。'));return;}
 const lo=Math.min(...data.map(p=>p.value)),hi=Math.max(...data.map(p=>p.value)),pad=(hi-lo)*.15||Math.max(Math.abs(hi)*.02,.5),boundsKey=[a.id,terminalState.metric,terminalState.range].join(':'),previous=terminalState.chartBounds;
 const stable=previous?.key===boundsKey&&lo>=previous.min&&hi<=previous.max,min=stable?previous.min:lo-pad,max=stable?previous.max:hi+pad;
 terminalState.chartBounds={key:boundsKey,min,max};
 const first=Date.parse(data[0].observed_at),last=Date.parse(data.at(-1).observed_at),x=p=>80+880*(last>first?(Date.parse(p.observed_at)-first)/(last-first):.5),y=p=>20+220*(max-p.value)/(max-min);
 const line=data.map((p,i)=>(i?'L':'M')+x(p).toFixed(2)+','+y(p).toFixed(2)).join(' '),end=data.at(-1),unit=terminalState.metric==='equity'?' '+a.currency:'%';
 patchPaperRegion($('#terminal-equity-chart'),`<svg viewBox="0 0 1000 285" role="img" aria-label="账户真实估值采样曲线"><defs><linearGradient id="terminal-area" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#f5a33b" stop-opacity=".25"/><stop offset="1" stop-color="#f5a33b" stop-opacity="0"/></linearGradient></defs>${[0,1,2,3,4].map(i=>{const yy=20+220*i/4;return `<line x1="80" y1="${yy}" x2="960" y2="${yy}" class="terminal-gridline"/><text x="67" y="${yy+4}" text-anchor="end">${money(max-(max-min)*i/4)}</text>`;}).join('')}${data.length>1?`<path d="${line} L${x(end)},240 L${x(data[0])},240 Z" fill="url(#terminal-area)"/><path d="${line}" fill="none" stroke="#f5a33b" stroke-width="2"/>`:''}<circle cx="${x(end)}" cy="${y(end)}" r="4" fill="#ffb454"/><text x="80" y="269">${escape(new Date(data[0].observed_at).toLocaleString('zh-CN'))}</text><text x="960" y="269" text-anchor="end">${escape(new Date(end.observed_at).toLocaleString('zh-CN'))}</text></svg><div class="terminal-chart-summary"><span>${data.length} 个实际观测点</span><strong>${money(end.value)}${unit}</strong><span>${a.positions.some(p=>!p.quote?.fresh)?'包含历史 / 延迟报价估值':'当前账户估值'}</span></div>`);
}
function decorateTerminalAuto(value){
 const root=$('#auto-control');if(!root||!$('#terminal-auto-slot'))return;
 terminalState.control=value;
 const panel=root.querySelector('.panel');panel.classList.add('terminal-auto-panel');panel.querySelector('h2').textContent='自动交易控制';
 const form=$('#auto-form'),grid=form.querySelector('.form-grid'),toolbar=form.querySelector('.toolbar');form.prepend(toolbar);
 const core=document.createElement('div');core.className='terminal-core-parameters';
 const modeField=$('#auto-mode-field'),modeGuide=$('#auto-mode-guide-wrap');
 if(modeField)core.append(modeField);
 if(modeGuide)core.append(modeGuide);
 for(const key of ['reservePct','maxPositionPct']){
  const input=$('#auto-'+key),field=input.closest('.field'),label=field.querySelector('label');input.type='range';label.insertAdjacentHTML('beforeend',`<b>${input.value}%</b>`);input.oninput=()=>label.querySelector('b').textContent=input.value+'%';core.append(field);
 }
 core.insertAdjacentHTML('beforeend',`<div class="terminal-capital-limit"><span>按现金保留比例推导的总仓位上限</span><strong id="terminal-capital-budget">${100-value.config.reservePct}%</strong></div>`);
 form.insertBefore(core,grid);$('#auto-reservePct').addEventListener('input',()=>$('#terminal-capital-budget').textContent=(100-Number($('#auto-reservePct').value))+'%');
 const details=document.createElement('details');details.className='terminal-parameters';details.innerHTML='<summary>策略与风控参数</summary>';grid.replaceWith(details);details.append(grid);
 const explanation=document.createElement('details');explanation.className='terminal-parameters';explanation.innerHTML='<summary>策略方法与执行规则</summary>';
 const description=panel.querySelector(':scope>.sub'),notice=panel.querySelector(':scope>.notice'),footnote=form.querySelector('.footer-note');if(description)explanation.append(description);if(notice)explanation.append(notice);if(footnote)explanation.append(footnote);panel.insertBefore(explanation,form);
 const scan=document.createElement('p');scan.id='auto-market-scan';scan.className='footer-note';explanation.append(scan);renderTerminalScan(value);
 const log=panel.querySelector('.auto-log');$('#terminal-decision-list').innerHTML=log?.innerHTML||empty('暂无自动决策。');log?.remove();panel.querySelector('.auto-log-heading')?.remove();
 renderTerminalRisk(value);
}
function updateTerminalAuto(value,syncConfig=false){
 const previous=terminalState.control,controlChanged=syncConfig||!previous||JSON.stringify([previous.enabled,previous.status,previous.config])!==JSON.stringify([value.enabled,value.status,value.config]);
 terminalState.control=value;
 const panel=$('#auto-control .panel'),form=$('#auto-form');if(!panel||!form)return;
 if(controlChanged){
 const status={stopped:'已停止',waiting:'已开启 · 等待交易条件',running:'自动检查中',risk_paused:'风控触发 · 已停止'};
 const badge=panel.querySelector('.panel-head .badge');setPaperText(badge,status[value.status]||value.status);const badgeClass='badge '+(value.enabled?'confirmed':'pending');if(badge.className!==badgeClass)badge.className=badgeClass;
 for(const [key,number]of Object.entries(value.config)){
  const input=$('#auto-'+key);if(!input)continue;
  if((syncConfig||value.enabled)&&input.value!==String(number))input.value=number;
  setPaperDisabled(input,value.enabled);
  const label=input.closest('.field').querySelector('label b');if(label)setPaperText(label,input.value+'%');
 }
 setPaperText($('#terminal-capital-budget'),(100-Number($('#auto-reservePct').value))+'%');
 window.syncAutoModeGuide?.($('#auto-aiMode')?.value);
 setPaperDisabled(form.querySelector('button[type=submit]'),value.enabled);setPaperDisabled($('#auto-start'),value.enabled);setPaperDisabled($('#auto-stop'),!value.enabled);setPaperDisabled($('#auto-turbo-preset'),value.enabled);
 setPaperText($('#auto-start'),value.status==='risk_paused'?'恢复自动交易（重设风控基准）':'开启自动交易');
 if(syncConfig)$('#auto-error').textContent='';
 }
 setPaperText($('#auto-ai-status'),`AI 请求排队：${Number(value.aiStatus?.pending||0)}${value.aiStatus?.lastError?' · '+value.aiStatus.lastError.message:''}`);
 setPaperText($('#auto-last-run'),value.last_run?new Date(value.last_run*1000).toLocaleString('zh-CN'):'尚未运行');
 setPaperText($('#auto-high-water'),(value.high_water==null?'—':money(value.high_water))+' '+state.account.currency);
 renderTerminalScan(value);
 renderTerminalDecisions(value);renderTerminalRisk(value);
}
function renderTerminalScan(value){
 const scan=value.marketScan,coverage=value.scanCoverage;
 setPaperText($('#auto-market-scan'),coverage?`市场目录 ${coverage.directory} 只 · 已有分析 ${coverage.analyzed} 只；后台每批最多 25 只，6 小时后可重评。${scan?`最近扫描批次 ${scan.progress}/${scan.total}，失败 ${scan.failed_count}，状态 ${scan.status}`:'尚无自动扫描批次。'} 分析数量不代表资料充分或可交易。`:'等待市场扫描状态。');
}
function renderTerminalRisk(control=terminalState.control){
 const a=state.account,t=a?.terminal||{};if(!$('#terminal-risk-metrics'))return;
 const largest=a.positions.length?Math.max(...a.positions.map(p=>p.marketValue))/a.equity:0;
 setPaperText($('#terminal-risk-status'),control?control.enabled?'监控已开启':'自动交易已停止':'等待读取');
 patchPaperRegion($('#terminal-risk-metrics'),`<dl>${[['采样最大回撤',terminalPercent(t.maxRecordedDrawdown)],['当前采样回撤',terminalPercent(t.currentDrawdown)],['持仓集中度（最大单股）',terminalPercent(largest)],['资金使用率',terminalPercent(t.capitalUsage)],['报价新鲜度',a.positions.length?(a.positions.every(p=>p.quote?.fresh)?'持仓报价新鲜':'存在延迟 / 缺失'):'暂无持仓'],['流动性风险','尚未评估'],['自动回撤停止线',control?control.config.maxDrawdownPct+'%':'—']].map(([label,value])=>`<div><dt>${label}</dt><dd>${value}</dd></div>`).join('')}</dl><p class="footer-note">回撤依据实际采样；未采样时段不推算。自动风控按开启时的运行基准计算。</p>`);
}
async function loadTerminalPool(){
 const market=terminalState.market,query=terminalState.query,request=++terminalState.request,token=state.pageToken;
 const data=await api('/api/potential/stocks?'+new URLSearchParams({market,search:query,sort:'score',page:1,limit:8}));
 if(token!==state.pageToken||market!==terminalState.market||request!==terminalState.request||!$('#terminal-stock-pool'))return;
 terminalState.rows=data.stocks;terminalState.poolMarket=market;renderTerminalPool();
 if(terminalState.subscribedMarket!==market||Date.now()-terminalState.renewedAt>20000){await api('/api/live/subscribe','POST',{market,symbols:data.stocks.map(s=>s.symbol)});terminalState.subscribedMarket=market;terminalState.renewedAt=Date.now();}
}
function renderTerminalPool(){
 const target=$('#terminal-stock-pool');if(!target)return;
 patchPaperRegion(target,terminalState.rows.length?`<div class="table-scroll"><table><colgroup><col class="pool-name-col"><col class="pool-quote-col"><col class="pool-change-col"><col class="pool-action-col"></colgroup><thead><tr><th>股票名称 / 代码</th><th>最新源报价</th><th>涨跌</th><th></th></tr></thead><tbody>${terminalState.rows.map(s=>`<tr data-live-key="${escape(s.symbol)}"><td><strong class="terminal-pool-name">${escape(s.name)}</strong><div class="mini-label">${escape(s.symbol)}</div></td><td><span class="terminal-pool-price">${terminalPrice(s.quote?.price)}</span><div class="mini-label">${s.quote?.asOf?escape(new Date(s.quote.asOf).toLocaleString('zh-CN')):'未获取'}${s.quote_error?' · 更新失败':s.quote?.asOf&&Date.now()-Date.parse(s.quote.asOf)>90000?' · 延迟 / 休市':''}</div></td><td class="${terminalDirection(s.quote?.changePct)}">${s.quote?.changePct==null?'—':s.quote.changePct.toFixed(2)+'%'}</td><td><button data-terminal-research="${escape(s.symbol)}" title="查看股票详细资料">详情</button><button data-terminal-stock="${escape(s.symbol)}">加入</button></td></tr>`).join('')}</tbody></table></div>`:empty('所选市场没有匹配股票。'));
 target.querySelectorAll('[data-terminal-research]').forEach(button=>{const open=()=>window.openStockResearchDialog?.(terminalState.market,button.dataset.terminalResearch);button.onclick=open;if(button.tagName==='TR')button.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();open();}};});
 target.querySelectorAll('[data-terminal-stock]').forEach(button=>button.onclick=async()=>{
  const market=terminalState.market,symbol=button.dataset.terminalStock,account=state.account?.id;if(!account)return;
  button.setAttribute('data-paper-busy','');button.disabled=true;button.textContent='读取中…';
  try{
   let dataset=state.data.find(d=>d.symbol===market+':'+symbol&&d.currency===state.account.currency);
   if(!dataset){const imported=await api('/api/live/datasets','POST',{market,symbol});await refresh();dataset=state.data.find(d=>d.id===imported.id);}
   if(state.account?.id!==account||terminalState.market!==market)return;
   showAccount();$('#order-dataset').value=dataset.id;$('#order-dataset').dispatchEvent(new Event('change'));$('#terminal-manual-slot').scrollIntoView({behavior:'smooth'});toast('已加入当前市场的模拟下单标的。');
  }catch(e){toast(e.message);}finally{button.removeAttribute('data-paper-busy');button.disabled=false;button.textContent='加入交易';}
 });
}
function terminalPositionsMarkup(a,market){if(!a.positions.length)return '<h2>持仓股票（0）</h2>'+empty('暂无持仓。');return `<h2>持仓股票（${a.positions.length}）</h2><div class="table-scroll"><table><thead><tr><th>股票名称 / 代码</th><th>持有 / 可卖</th><th>成本价</th><th>源报价 / 日期</th><th>市值</th><th>浮动盈亏</th><th>闪电操作</th></tr></thead><tbody>${a.positions.map(p=>{const rawCode=p.symbol.split(':').slice(1).join(':'),avail=p.availableQuantity??p.quantity,avgPx=(p.cost/p.quantity);return `<tr data-live-key="${escape(p.symbol)}" class="terminal-position-row" data-terminal-research="${escape(rawCode)}" tabindex="0" role="link" aria-label="查看 ${escape(p.name||p.symbol)} 详细资料"><td><strong>${escape(p.name||p.symbol)}</strong><div class="mini-label">${escape(p.symbol)}</div></td><td>${p.quantity} / ${avail}</td><td>${terminalPrice(avgPx,market)}</td><td>${terminalPrice(p.markPrice,market)}<div class="mini-label">${escape(p.markDate)}${p.quote?.fresh?'':' · 延迟 / 历史'}</div></td><td>${money(p.marketValue)}</td><td class="${terminalDirection(p.unrealizedPnl)}">${money(p.unrealizedPnl)}<div class="mini-label">${p.cost?terminalPercent(p.unrealizedPnl/p.cost):'—'}</div></td><td class="pos-quick-actions"><button type="button" data-pos-half="${escape(p.symbol)}" data-pos-avail="${avail}" ${avail<=0?'disabled':''} title="市价卖出 50% 可卖整手">减半</button><button type="button" data-pos-be="${escape(rawCode)}" data-pos-qty="${p.quantity}" data-pos-entry="${avgPx.toFixed(4)}" title="预埋成本价+0.2%保本止损条件单">保本单</button><button type="button" data-pos-close="${escape(p.symbol)}" data-pos-avail="${avail}" ${avail<=0?'disabled':''} title="市价清仓全部可卖股数">全平</button></td></tr>`;}).join('')}</tbody></table></div>`;}
function bindTerminalPositionResearch(root){
 root?.querySelectorAll('[data-terminal-research]').forEach(row=>{const open=ev=>{if(ev?.target?.closest?.('button'))return;window.openStockResearchDialog?.(terminalState.market,row.dataset.terminalResearch);};row.onclick=open;row.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){if(event.target?.closest?.('button'))return;event.preventDefault();open(event);}};});
 root?.querySelectorAll('[data-pos-half],[data-pos-close]').forEach(btn=>btn.onclick=async ev=>{
  ev.stopPropagation();
  const sym=btn.dataset.posHalf||btn.dataset.posClose,avail=Number(btn.dataset.posAvail||0),isHalf=Boolean(btn.dataset.posHalf);
  const ds=state.data.find(d=>d.symbol===sym&&d.currency===state.account?.currency);
  if(!ds){toast('未找到该持仓对应的数据集');return;}
  const step=terminalState.market==='US'?1:100;
  let qty=isHalf?Math.floor((avail/2)/step)*step:avail;
  if(qty<step)qty=avail;
  if(qty<=0){toast('当前无今日可卖股数（A 股当日买入次日可卖）');return;}
  btn.disabled=true;
  try{
   await api('/api/paper/orders','POST',{accountId:state.account.id,datasetId:ds.id,side:'sell',quantity:qty,feeBps:3,slippageBps:5,idempotencyKey:crypto.randomUUID()});
   toast(`${sym} 已闪电卖出 ${qty} 股！`);
   state.account=await api('/api/paper/accounts/'+state.account.id);showAccount();
  }catch(e){toast(e.message);btn.disabled=false;}
 });
 root?.querySelectorAll('[data-pos-be]').forEach(btn=>btn.onclick=async ev=>{
  ev.stopPropagation();btn.disabled=true;
  const code=btn.dataset.posBe,qty=Number(btn.dataset.posQty||0),bePx=Number((Number(btn.dataset.posEntry)*1.002).toFixed(2));
  try{
   await api(`/api/paper/accounts/${state.account.id}/conditional-orders`,'POST',{symbol:code,orderType:'stop_loss',quantity:qty,triggerPrice:bePx,note:'🛡️ 一键保本止损单'});
   toast(`🛡️ 已为 ${code} 挂出 ${bePx} 保本止损条件单！`);
   await loadTerminalConditionals(state.account.id);
  }catch(e){toast(e.message);}finally{btn.disabled=false;}
 });
}
function startTerminalPoolUpdates(){
 const token=state.pageToken;if(terminalState.timerToken===token)return;terminalState.timerToken=token;
 const tick=async()=>{if(token!==state.pageToken||location.pathname!=='/paper'||!state.account){if(terminalState.timerToken===token)terminalState.timerToken=null;return;}try{await loadTerminalPool();await renderMarketFeedStatus();}catch(e){if($('#terminal-stock-pool'))$('#terminal-stock-pool').dataset.updateError=e.message;}if(token===state.pageToken)setTimeout(tick,5000);};setTimeout(tick,5000);
}
async function loadTerminalProAnalytics(accountId){
 const target=$('#terminal-pro-analytics');if(!target)return;
 const d=await api('/api/paper/accounts/'+accountId+'/analytics');
 if(state.account?.id!==accountId||!$('#terminal-pro-analytics'))return;
 const sz=d.sizing||{multiplier:1,label:'标准火力 1.00x',regime:'normal'};
 const badge=$('#terminal-sizing-badge');
 if(badge){
  setPaperText(badge,sz.label);
  badge.className='badge '+(sz.regime==='hot_hand'?'confirmed':sz.regime==='normal'?'waiting_confirmation':'failed');
 }
 const doc=d.tradeDoctor||{};
 patchPaperRegion(target,`<dl>${[
  ['完成回合胜率',d.winRate==null?'尚无平仓':(d.winRate*100).toFixed(1)+'% ('+d.winCount+'胜/'+d.lossCount+'负)'],
  ['盈亏比 / 半凯利 f*',(d.profitFactor==null?'—':d.profitFactor.toFixed(2))+' / '+(sz.halfKellyPct!=null?sz.halfKellyPct+'%':'—')],
  ['单笔平均期望值',money(d.expectancy)+' '+state.account.currency],
  ['已实现净盈亏',(d.realizedNetPnl>=0?'+':'')+money(d.realizedNetPnl)+' '+state.account.currency],
  ['MFE 最高浮盈 / MAE 浮亏',(doc.avgMfePct==null?'—':'+'+doc.avgMfePct+'%')+' / '+(doc.avgMaePct==null?'—':doc.avgMaePct+'%')],
  ['最长连胜 / 连亏',d.maxWinStreak+' 连胜 / '+d.maxLossStreak+' 连亏'],
 ].map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl><div class="notice" style="margin-top:8px;font-size:12px">${escape(doc.diagnosis||'半凯利 + 反马丁复利引擎在线：胜率与盈亏比提升时平滑放大头寸，连亏自动触发护盾缩仓。')}</div>`);
}
function renderTerminalCondForm(accountId,market){
 const slot=$('#terminal-cond-form-slot');if(!slot)return;
 const defSym=market==='CN'?'sz300750':market==='HK'?'00700':'NVDA';
 const defLot=market==='US'?10:100;
 const condNotes={
  limit_buy:'回踩限价低吸：当源报价跌至 ≤ 触发价时自动买入，适合埋伏强势股均线回踩。',
  stop_buy:'放量突破追入：当源报价向上涨破 ≥ 触发价时自动追入，适合狙击平台/前高突破瞬间。',
  take_profit:'目标价止盈：当源报价涨至 ≥ 触发价时自动卖出锁定利润。',
  stop_loss:'破位保护止损：当源报价跌破 ≤ 触发价时自动冷血止损离场。',
  oco:'OCO 二选一双边保护：同时挂出上方止盈单与下方止损单，任一端触发成交立即自动撤销另一端！'
 };
 slot.innerHTML=`<form id="paper-cond-form"><div class="form-grid"><div class="field" style="grid-column:1/-1"><label for="pc-type">挂单策略类型</label><select id="pc-type"><option value="stop_buy">突破前高追入 (Stop Buy ≥)</option><option value="limit_buy">回踩均线低吸 (Limit Buy ≤)</option><option value="oco">OCO 止盈+止损二选一保护</option><option value="take_profit">单边目标止盈 (TP ≥)</option><option value="stop_loss">单边破位止损 (SL ≤)</option></select><small class="mode-inline-note" id="pc-type-note">${condNotes.stop_buy}</small></div>${field('pc-sym','股票代码',defSym,'text','required maxlength="16"')}${field('pc-qty','委托股数',defLot,'number','min="1" max="10000000" step="1" required')}${field('pc-trig','主触发价',100,'number','min="0.01" step="0.01" required')}<div class="field" id="pc-sec-wrap" hidden><label for="pc-sec">第二触发价（OCO 止损价）</label><input id="pc-sec" type="number" min="0.01" step="0.01" value="90"></div></div><div class="error" id="pc-err"></div><button type="submit" class="primary" style="width:100%;margin-top:8px">🎯 提交预埋条件单</button></form>`;
 $('#pc-type').onchange=e=>{
  const v=e.target.value;
  $('#pc-type-note').textContent=condNotes[v]||'';
  $('#pc-sec-wrap').hidden=(v!=='oco');
 };
 $('#paper-cond-form').onsubmit=async e=>{
  e.preventDefault();
  try{
   const otype=$('#pc-type').value;
   await api('/api/paper/accounts/'+accountId+'/conditional-orders','POST',{
    symbol:$('#pc-sym').value.trim(),
    orderType:otype,
    quantity:Number($('#pc-qty').value),
    triggerPrice:Number($('#pc-trig').value),
    secondaryPrice:otype==='oco'?Number($('#pc-sec').value):undefined,
   });
   $('#pc-err').textContent='';
   toast('🎯 智能条件挂单已生效，开盘满足条件自动触发！');
   await loadTerminalConditionals(accountId);
  }catch(err){$('#pc-err').textContent=err.message;}
 };
}
async function loadTerminalConditionals(accountId){
 const slot=$('#terminal-cond-list-slot');if(!slot)return;
 const res=await api('/api/paper/accounts/'+accountId+'/conditional-orders');
 if(state.account?.id!==accountId||!$('#terminal-cond-list-slot'))return;
 const rows=res.orders||[];
 const typeLabel={limit_buy:'低吸买≤',stop_buy:'突破买≥',take_profit:'止盈卖≥',stop_loss:'止损卖≤'};
 const stLabel={open:'盯盘中',triggered:'已触发',cancelled:'已撤单',cancelled_oco:'OCO联动撤'};
 slot.innerHTML=rows.length?`<div class="pro-cond-list">${rows.slice(0,12).map(r=>`<div class="pro-cond-item"><div><strong>${escape(r.symbol)}</strong> · ${escape(typeLabel[r.order_type]||r.order_type)} <b>${r.trigger_price}</b> (${r.quantity}股)<div class="mini-label">${escape(stLabel[r.status]||r.status)}${r.oco_group?' · OCO组':''}</div></div>${r.status==='open'?`<button type="button" data-pc-cancel="${escape(r.id)}">撤单</button>`:''}</div>`).join('')}</div>`:'<p class="footer-note">暂无预埋条件挂单。休市期间也可提前设好次日开盘狙击价。</p>';
 slot.querySelectorAll('[data-pc-cancel]').forEach(btn=>btn.onclick=async()=>{
  btn.disabled=true;
  try{await api(`/api/paper/accounts/${accountId}/conditional-orders/${btn.dataset.pcCancel}/cancel`,'POST',{});toast('条件挂单已撤销');await loadTerminalConditionals(accountId);}
  catch(e){toast(e.message);btn.disabled=false;}
 });
}
