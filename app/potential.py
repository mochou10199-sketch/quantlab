"""Explainable screening and scenario engine; scores are not calibrated probabilities."""
import json
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from statistics import mean, pstdev
from public_data import finite, iso_now

MODEL_VERSION='multifactor-review-v1'
WEIGHTS={'cashflow':22,'financial':20,'growth':12,'valuation':10,'momentum':12,'market':8,'policy':10,'governance':6}
NAMES={'cashflow':'现金流质量','financial':'财务健康','growth':'成长能力','valuation':'估值水平','momentum':'趋势与波动','market':'市场环境','policy':'政策 / 政治','governance':'治理与新闻风险'}


def clip(value,lo=0,hi=100):return min(hi,max(lo,value))


def date_time(value):
    if not value:return None
    try:
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (ValueError,TypeError):
        try:
            parsed=parsedate_to_datetime(value)
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
        except (ValueError,TypeError):return None


def analyze(snapshot,events=None,horizon=20,as_of=None):
    if horizon not in (20,60,120):raise ValueError('预测期限需为 20、60 或 120 个交易日')
    as_of=as_of or datetime.now(timezone.utc)
    stock=snapshot.get('stock')or{};quote=snapshot.get('quote')or{};f=snapshot.get('fundamentals')or{};metrics=dict(f.get('metrics')or{})
    warnings=list(snapshot.get('warnings')or[])+list(f.get('warnings')or[])
    source_bars=(snapshot.get('history')or{}).get('bars')or[]
    if '未复权' in ((snapshot.get('history')or{}).get('source')or''):warnings.append('备用日线未复权，分红、拆股等企业行动可能影响趋势、波动及价格情景')
    # Future bars / future financial reports must never enter a current screen.
    bars=[b for b in source_bars if b.get('date','')<=as_of.date().isoformat() and finite(b.get('close')) is not None and b['close']>0]
    bars=sorted({b['date']:b for b in bars}.values(),key=lambda b:b['date'])
    report_date=date_time(metrics.get('reportDate'))
    disclosed=date_time(metrics.get('disclosedAt'))
    if (report_date and report_date>as_of) or (disclosed and disclosed>as_of):
        metrics={};warnings.append('财报报告期或披露日期晚于分析时间，已排除')
    elif report_date and (as_of-report_date).days>540:
        metrics={};warnings.append('财报报告期超过 540 天，未用于评分')
    elif report_date and (as_of-report_date).days>240:warnings.append('财报报告期已超过 240 天，注意时效')
    if metrics and not metrics.get('disclosedAt'):warnings.append('财报披露日期缺失，不能将本次评分用于历史时点回测')
    for date_key,keys in [('balanceDate',['totalAssets','totalLiabilities','equity','debtRatio']),('cashflowDate',['operatingCashFlow','capex','freeCashFlow','cashMargin'])]:
        stamp=date_time(metrics.get(date_key))
        if stamp and stamp>as_of:
            for key in keys:metrics[key]=None
            warnings.append('未来报表字段已排除：'+date_key)
    quote_stamp=date_time(quote.get('asOf'))
    if quote_stamp and quote_stamp>as_of:
        quote={};warnings.append('未来报价已排除')
    factor_metrics={key:[] for key in WEIGHTS}
    def add(key,title,value,score,unit='',rule=''):
        if value is not None and finite(value) is not None:
            factor_metrics[key].append({'label':title,'value':value,'score':round(clip(score),2),'unit':unit,'rule':rule})
    margin=metrics.get('cashMargin');fcf=metrics.get('freeCashFlow');cfo=metrics.get('operatingCashFlow')
    if margin is not None:add('cashflow','经营现金流 / 收入',margin,50+margin*150,'ratio','0 为 50 分；每增加 10 个百分点加 15 分，上下限 0–100')
    if fcf is not None:add('cashflow','近报告期自由现金流',fcf,75 if fcf>0 else 25,'money','经营现金流减已确认资本开支绝对值；缺资本开支则不计算')
    if cfo is not None:add('cashflow','经营现金流',cfo,70 if cfo>0 else 20,'money','正现金流 70 分，负值 20 分；期间累计口径')
    financial_sector=any(word in (f.get('sector')or stock.get('sector')or stock.get('name')or'') for word in ['银行','保险','证券','Bank','Insurance','Financial'])
    debt=metrics.get('debtRatio');net_margin=metrics.get('netMargin');equity=metrics.get('equity')
    if debt is not None and not financial_sector:add('financial','资产负债率',debt,100-debt*100,'ratio','仅非金融企业，资产负债率越高该分项越低')
    if net_margin is not None:add('financial','净利润率',net_margin,50+net_margin*200,'ratio','每增加 10 个百分点加 20 分；不宣称行业可比')
    if equity is not None:add('financial','净资产',equity,65 if equity>0 else 0,'money','负净资产标为高风险；正值本身不证明优质')
    if financial_sector:warnings.append('金融企业已跳过普通企业资产负债率评分；未进行银行专属资本充足率分析')
    for key,title in [('revenueGrowth','营业收入同比'),('profitGrowth','净利润同比')]:
        value=metrics.get(key)
        if value is not None:add('growth',title,value,50+value*100,'ratio','同会计期间同比；上期非正值或期间不匹配则不计算')
    pe,pb=finite(quote.get('pe')),finite(quote.get('pb'))
    if pe is not None and pe>0:add('valuation','报价源市盈率',pe,100-pe*2,'multiple','通用阈值，未做行业及成长溢价调整；亏损 PE 不用于估值')
    if pb is not None and pb>0:add('valuation','报价源市净率',pb,100-pb*12,'multiple','仅通用估值启发式，不等于内在价值')
    returns=[];vol=None;ret20=None;ret60=None;drawdown=None
    if len(bars)>=21:
        closes=[b['close']for b in bars];returns=[math.log(closes[i]/closes[i-1])for i in range(1,len(closes))]
        ret20=closes[-1]/closes[-21]-1
        add('momentum','20 交易日涨跌',ret20,50+ret20*150,'ratio','近期趋势分项，不代表未来趋势延续')
        if len(closes)>=61:
            ret60=closes[-1]/closes[-61]-1;add('momentum','60 交易日涨跌',ret60,50+ret60*100,'ratio')
        vol=pstdev(returns[-60:])*math.sqrt(252);add('momentum','历史年化波动',vol,100-vol*100,'ratio','252 日年化，日对数收益总体标准差')
        peak=closes[0];drawdown=0
        for price in closes:peak=max(peak,price);drawdown=max(drawdown,1-price/peak)
        add('momentum','区间价格最大回撤',drawdown,100-drawdown*150,'ratio','价格序列回撤，不是策略账户回撤')
        if (as_of.date()-datetime.fromisoformat(bars[-1]['date']).date()).days>10:warnings.append('历史行情最后日期超过 10 天，价格情景暂不可用')
    benchmark=(snapshot.get('benchmark')or{}).get('bars')or[]
    bench={b['date']:b['close']for b in benchmark if finite(b.get('close'))is not None and b['close']>0}
    common=[]
    if bars:
        common=[(b['close'],bench[b['date']])for b in bars if b['date']in bench]
        if len(common)>=21:
            market_return=common[-1][1]/common[-21][1]-1
            relative=common[-1][0]/common[-21][0]-1-market_return
            add('market','市场基准 20 日涨跌',market_return,50+market_return*150,'ratio','与个股共同交易日期对齐')
            add('market','相对基准强弱',relative,50+relative*150,'ratio','同日期个股涨跌减基准涨跌')
    recent_news=[]
    for news in snapshot.get('news')or[]:
        published=date_time(news.get('publishedAt'))
        if published and published<=as_of and (as_of-published).days<=30:recent_news.append(news)
    # Headlines are evidence links only. No autonomous claim that a policy benefits a company.
    applicable=[]
    for event in events or[]:
        published=date_time(event.get('published_at'));expires=date_time(event.get('expires_at'))
        if event.get('market')!=stock.get('market') or event.get('symbol')not in ('*',stock.get('symbol')):continue
        if not published or not expires or not published<=as_of<=expires:continue
        applicable.append(event)
    for key in ('policy','governance'):
        relevant=[e for e in applicable if e['category']==key]
        if relevant:
            impact=sum(e['impact']for e in relevant)/len(relevant)
            add(key,'人工核对事件平均影响',impact,50+impact*15,'impact','人工影响 -2…+2，非客观因果估计；事件到期后自动排除')
    if recent_news and not factor_metrics['governance']:
        negative=('调查','诉讼','欺诈','违规','违约','退市','investigation','fraud','lawsuit')
        count=sum(any(k in n['title'].lower()for k in negative)for n in recent_news)
        if count:add('governance','待核对负面新闻标题数',count,max(20,50-count*5),'count','仅关键词命中，不认定事件真实或因果影响')
    policy_words=('政策','监管','关税','制裁','央行','财政','贸易','地缘','政府','policy','regulation','tariff','sanction','government')
    policy_evidence=[n for n in recent_news if any(word in n['title'].lower()for word in policy_words)]
    reasons={
        'momentum':'已取得 %d 根有效日线；趋势计算至少需要 21 根，完整方向研判需要 61 根。'%len(bars),
        'market':'个股与市场基准仅有 %d 个共同交易日；比较至少需要 21 个。'%len(common),
        'policy':'已取得 %d 条政策相关标题线索；尚无适用于该股票的有效影响评估，新闻标题不会自动变成利好或利空评分。'%len(policy_evidence),
        'governance':'已取得 %d 条近 30 天相关新闻；尚无已核对治理评估或负面标题命中，未将“没有命中”当作零风险。'%len(recent_news)
    }
    evidence={'policy':policy_evidence,'governance':recent_news}
    factors=[];weight_sum=0;total=0
    for key,weight in WEIGHTS.items():
        items=factor_metrics[key];score=round(mean(i['score']for i in items),2)if items else None
        factors.append({'key':key,'name':NAMES[key],'weight':weight,'score':score,'metrics':items,'status':'available' if items else 'evidence_pending' if evidence.get(key) else 'missing','missingReason':reasons.get(key,'当前没有足够的可核对数据，未参与综合评分。') if not items else None,'evidence':sorted(evidence.get(key,[]),key=lambda n:date_time(n.get('publishedAt')),reverse=True)[:8],'evidenceCount':len(evidence.get(key,[]))})
        if score is not None:total+=score*weight;weight_sum+=weight
    coverage=weight_sum/sum(WEIGHTS.values())
    overall=round(total/weight_sum,1)if weight_sum else None
    sufficient=coverage>=.65 and bool(factor_metrics['cashflow']) and bool(factor_metrics['financial']) and len(bars)>=61
    if not factor_metrics['policy']:warnings.append('政策 / 政治影响尚未人工核对，此维度未计分；缺失不是中性或低风险')
    quote_time=date_time(quote.get('asOf'));quote_age=(as_of-quote_time).total_seconds()if quote_time else None
    quote_status='source_error' if quote.get('error') else 'recent' if quote_age is not None and 0<=quote_age<=90 else 'delayed_or_closed' if quote_age is not None and quote_age>=0 else 'unknown'
    if quote_status!='recent':warnings.append('报价为历史快照、延迟或休市数据，请以报价时间为准')
    label='资料不足' if not sufficient else '较强研究信号' if overall>=70 else '中等研究信号' if overall>=45 else '偏弱研究信号'
    forecasts=[];quote_price=finite(quote.get('price'))
    freshness=bool(bars)and(as_of.date()-datetime.fromisoformat(bars[-1]['date']).date()).days<=10
    if len(returns)>=60 and quote_price and quote_price>0 and freshness and quote_age is not None and 0<=quote_age<=10*86400:
        sample=returns[-120:];drift=clip(mean(sample),-.003,.003);sigma=pstdev(sample)
        # Score does not become price drift: projections use only observed history, with explicit assumptions.
        for title,z in [('压力情景',-1.5),('历史漂移情景',0),('乐观情景',1.5)]:
            projected=quote_price*math.exp(clip(drift*horizon+z*sigma*math.sqrt(horizon),-2,2))
            forecasts.append({'name':title,'price':round(projected,4),'return':projected/quote_price-1})
    risk=[]
    if equity is not None and equity<=0:risk.append('负净资产')
    if cfo is not None and cfo<0:risk.append('经营现金流为负')
    if metrics.get('netIncome')is not None and metrics['netIncome']<0:risk.append('近报告期亏损')
    if vol is not None and vol>.6:risk.append('历史价格波动较高')
    if debt is not None and debt>.8 and not financial_sector:risk.append('非金融企业资产负债率较高')
    return {'stock':stock,'dataKind':'derived_heuristic','modelVersion':MODEL_VERSION,'analyzedAt':as_of.isoformat(),'quote':quote,'quoteStatus':quote_status,'score':overall,'coverage':round(coverage,4),'sufficient':sufficient,'label':label,'riskFlags':risk,'factors':factors,'financials':metrics,'financialStatements':f.get('statements')or{},'news':recent_news,'events':applicable,'warnings':list(dict.fromkeys(warnings)), 'history':bars[-260:],'historySource':(snapshot.get('history')or{}).get('source'),'benchmarkSource':(snapshot.get('benchmark')or{}).get('source'),'forecast':{'horizon':horizon,'scenarios':forecasts,'method':'基于近 120 个日对数收益的截断历史均值和波动构造 ±1.5 波动情景。不是目标价、概率预测或置信区间；没有将财务评分擅自转换为预期收益。','validated':False},'methodology':'各维度为可解释的通用启发式，缺失维度不计入分母；覆盖度单独展示。未做行业中性化、样本外验证、公司特有深度研究或投资适当性判断。'}


def directional_outlook(result, quote=None, as_of=None):
    """Uncalibrated screening direction; never an up/down probability."""
    as_of=as_of or datetime.now(timezone.utc)
    quote=quote or (result or {}).get('quote') or {}
    output=dict(direction='unknown',label='暂无法研判',horizon=20,validated=False,method='综合评分与趋势共同判断；未校准为涨跌概率。',reasons=[],quoteAsOf=quote.get('asOf'))
    if not result:
        output['reasons']=['尚未完成综合资料分析'];return output
    output.update(score=result.get('score'),coverage=result.get('coverage'),analyzedAt=result.get('analyzedAt'))
    if not result.get('sufficient'):
        output['reasons']=['覆盖度须达到 65%，并包含现金流、财务资料及至少 61 根日线'];return output
    stamp=date_time(quote.get('asOf'));history=result.get('history') or []
    history_day=date_time(history[-1]['date']) if history else None
    analysis_time=date_time(result.get('analyzedAt'))
    if quote.get('error') or not stamp or not 0<=(as_of-stamp).total_seconds()<=10*86400 or not history_day or not 0<=(as_of-history_day).total_seconds()<=11*86400 or not analysis_time or not 0<=(as_of-analysis_time).total_seconds()<=86400:
        output['reasons']=['报价、日线或分析记录过期 / 更新失败，需要核查最新资料'];return output
    factors={x['key']:x for x in result.get('factors',[])}
    momentum=factors.get('momentum',{}).get('score');score=result.get('score')
    if momentum is None or score is None:
        output['reasons']=['缺少趋势或综合评分'];return output
    if score>=60 and momentum>=55:direction,label='up','偏涨研判'
    elif score<45 and momentum<45:direction,label='down','偏跌研判'
    else:direction,label='mixed','震荡 / 分歧'
    output.update(direction=direction,label=label,reasons=['综合评分 %.1f / 100，趋势评分 %.1f / 100'%(score,momentum),'现金流、财务、成长、估值、趋势、市场、政策和治理按实际可用资料参与评分'])
    missing=[x['name'] for x in result.get('factors',[]) if x.get('score') is None]
    if missing:output['reasons'].append('未计入的维度：'+'、'.join(missing))
    if (as_of-stamp).total_seconds()>90:output['reasons'].append('报价延迟或休市，研判以源数据日期为准')
    if result.get('riskFlags'):output['reasons'].append('风险：'+'；'.join(result['riskFlags']))
    return output


def technical_observation(result, quote=None, as_of=None):
    """Display a clearly limited price-trend observation without upgrading trade eligibility."""
    as_of=as_of or datetime.now(timezone.utc);quote=quote or (result or {}).get('quote') or {}
    full=directional_outlook(result,quote,as_of)
    if full['direction']!='unknown':return {**full,'scope':'multi_factor'}
    reason=full['reasons'][0] if full['reasons'] else '资料不足'
    fallback=dict(direction='unknown',label='资料不足',scope='unavailable',validated=False,reasons=[reason],method='缺少合格综合研判及有效技术观察资料。')
    if not result:return fallback
    stamp=date_time(quote.get('asOf'));history=result.get('history')or[];history_day=date_time(history[-1].get('date'))if history else None;analysis_time=date_time(result.get('analyzedAt'))
    if quote.get('error')or not stamp or not 0<=(as_of-stamp).total_seconds()<=10*86400 or not history_day or not 0<=(as_of-history_day).total_seconds()<=11*86400 or not analysis_time or not 0<=(as_of-analysis_time).total_seconds()<=86400:
        fallback['label']='报价或分析过期';fallback['reasons']=['报价、日线或分析记录过期 / 更新失败，刷新后再看'];return fallback
    if len(history)<61:
        fallback['label']='技术资料不足';fallback['reasons']=['完整技术观察需要至少 61 根有效日线'];return fallback
    factors={factor.get('key'):factor for factor in result.get('factors',[])};momentum=factors.get('momentum',{}).get('score')
    if momentum is None:return fallback
    if momentum>=55:direction,label='up','技术观察 · 偏涨'
    elif momentum<45:direction,label='down','技术观察 · 偏跌'
    else:direction,label='mixed','技术观察 · 震荡'
    missing=[factor.get('name')for factor in result.get('factors',[])if factor.get('score')is None]
    return dict(direction=direction,label=label,scope='technical_only',validated=False,score=momentum,coverage=result.get('coverage'),analyzedAt=result.get('analyzedAt'),quoteAsOf=quote.get('asOf'),method='只按至少 61 根有效日线构成的历史趋势评分；未使用为当前综合研判所需的完整资料，不是交易信号。',reasons=['趋势评分 %.1f / 100'%momentum,'综合研判资料不足：覆盖度 %.0f%%，%s'%(100*(result.get('coverage')or 0),'、'.join(missing)or'缺少必要信息')])
