"""Read public financial pages. No account, API key, paid endpoint or fabricated fallback."""
import csv
import http.client
import io
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from settings import QUOTE_HTTP_ATTEMPTS,QUOTE_HTTP_TIMEOUT_SECONDS,QUOTE_REQUEST_MIN_INTERVAL_SECONDS

MARKETS = {
    'CN': {'name':'中国 A 股（沪深京）','currency':'CNY','benchmark':'000001.SS'},
    'HK': {'name':'香港股票','currency':'HKD','benchmark':'^HSI'},
    'US': {'name':'美国股票（NASDAQ / NYSE 等）','currency':'USD','benchmark':'^GSPC'},
}
SOURCE_URLS = {'financial':'https://data.eastmoney.com/','quote':'https://gu.qq.com/','history':'https://finance.yahoo.com/', 'directory':'https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs','news':'https://news.google.com/'}

class DataUnavailable(Exception):
    pass


def finite(value):
    if value is None or isinstance(value,bool):return None
    try:
        value=float(value)
        return value if math.isfinite(value) else None
    except (ValueError,TypeError):return None


def first_number(row,*keys):
    for key in keys:
        value=finite(row.get(key))
        if value is not None:return value
    return None


def iso_now():return datetime.now(timezone.utc).isoformat()

class PublicData:
    def __init__(self):
        self.lock=threading.Lock()
        self.host_locks={}
        self.last_request={}
        self.memory={}

    def request(self,url,json_data=True,encoding='utf-8',maximum=12000000,timeout=12,attempts=2,minimum_interval=0.12):
        # Per-host pacing so quote polling, history, and fundamentals never block one another.
        host=urllib.parse.urlparse(url).netloc
        with self.lock:
            hlock=self.host_locks.setdefault(host,threading.Lock())
        with hlock:
            pause=max(0,minimum_interval-(time.monotonic()-self.last_request.get(host,0)))
            if pause:time.sleep(pause)
            self.last_request[host]=time.monotonic()
        for attempt in range(attempts):
            try:
                req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0 QuantLab/0.3 (local research)', 'Referer':'https://finance.sina.com.cn/'})
                with urllib.request.urlopen(req,timeout=timeout) as response:raw=response.read(maximum+1)
                if len(raw)>maximum:raise DataUnavailable('公开接口响应过大')
                text=raw.decode(encoding)
                return json.loads(text) if json_data else text
            except urllib.error.HTTPError as exc:
                if exc.code==429:raise DataUnavailable('公开数据源限流，稍后重试') from None
                if exc.code in (401,403):raise DataUnavailable('公开数据源暂时拒绝访问') from None
            except (urllib.error.URLError,http.client.HTTPException,TimeoutError,OSError,ValueError):
                pass
            if attempt+1<attempts:time.sleep(0.7)
        raise DataUnavailable('公开数据源连接或格式异常')

    def cached(self,key,ttl,loader):
        found=self.memory.get(key)
        if found and time.time()-found[0]<ttl:return found[1]
        value=loader();self.memory[key]=(time.time(),value)
        return value

    def universe(self,market,progress=lambda *args:None,cancel=lambda:False):
        if market not in MARKETS:raise ValueError('市场非法')
        stocks=[]
        if market=='US':
            for filename,exchange in [('nasdaqlisted.txt','NASDAQ'),('otherlisted.txt','US')]:
                raw=self.request('https://www.nasdaqtrader.com/dynamic/SymDir/'+filename,False)
                reader=csv.DictReader(io.StringIO(raw),delimiter='|')
                if not reader.fieldnames or not {'Security Name','ETF','Test Issue'}.issubset(reader.fieldnames):raise DataUnavailable('美股目录格式异常')
                for row in reader:
                    symbol=row.get('Symbol') or row.get('ACT Symbol')
                    name=row.get('Security Name','')
                    if not symbol or not re.fullmatch(r'[A-Z0-9.\-]{1,20}',symbol) or row.get('ETF')!='N' or row.get('Test Issue')!='N':continue
                    if any(term in name.lower() for term in ['warrant',' unit','preferred','rights','notes due']):continue
                    stocks.append(dict(market=market,symbol=symbol,name=name,exchange=exchange if exchange=='NASDAQ' else {'N':'NYSE','A':'NYSE American','P':'NYSE Arca','Z':'Cboe','V':'IEX'}.get(row.get('Exchange'),'US'),currency='USD',sector=None,source='NASDAQ Trader 证券目录'))
            stocks=list({s['symbol']:s for s in stocks}.values())
            if not stocks:raise DataUnavailable('美股目录为空')
            progress(len(stocks),len(stocks))
            return stocks,'NASDAQ Trader 公开目录；排除 ETF、测试证券、权证及部分非普通股'
        method='getHQNodeData' if market=='CN' else 'getHKStockData'
        node='hs_a' if market=='CN' else 'qbgg_hk'
        page_size=80 if market=='CN' else 60
        for page in range(1,160):
            if cancel():raise DataUnavailable('任务已取消')
            url='https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.'+method+'?'+urllib.parse.urlencode({'page':page,'num':page_size,'sort':'symbol','asc':1,'node':node,'symbol':'','_s_r_a':'page'})
            rows=self.request(url)
            if not isinstance(rows,list):raise DataUnavailable('股票目录格式异常')
            for row in rows:
                if market=='CN':
                    symbol=row.get('symbol','');exchange=symbol[:2].upper()
                    if not re.fullmatch(r'(sh|sz|bj)\d{6}',symbol):continue
                else:
                    symbol=row.get('symbol','').zfill(5);exchange='HKEX'
                    if not re.fullmatch(r'\d{5}',symbol):continue
                stocks.append(dict(market=market,symbol=symbol,name=row.get('name')or symbol,exchange=exchange,currency=MARKETS[market]['currency'],sector=None,source='新浪财经公开股票目录'))
            progress(len(stocks),None)
            if len(rows)<page_size:
                unique={s['symbol']:s for s in stocks}
                if not unique:raise DataUnavailable('股票目录为空')
                return list(unique.values()),'新浪财经公开目录，按页完整读取'
        raise DataUnavailable('目录超过安全上限，未标记为完整')

    def quote(self,stock):
        market,symbol=stock['market'],stock['symbol']
        code=symbol if market=='CN' else ('hk'+symbol if market=='HK' else 'us'+symbol)
        try:
            raw=self.request('https://qt.gtimg.cn/q='+urllib.parse.quote(code),False,'gbk',timeout=QUOTE_HTTP_TIMEOUT_SECONDS,attempts=QUOTE_HTTP_ATTEMPTS,minimum_interval=QUOTE_REQUEST_MIN_INTERVAL_SECONDS)
            return self.parse_tencent(stock,raw)
        except DataUnavailable:
            return self.yahoo(stock,quote_only=True,fast=True)['quote']

    def parse_tencent(self,stock,raw):
        match=re.search(r'="([^"]+)"',raw);fields=match[1].split('~')if match else[]
        if len(fields)<34 or finite(fields[3])is None or finite(fields[3])<=0:raise DataUnavailable('股票报价为空')
        stamp=fields[30]
        try:
            if stock['market']=='CN':
                as_of=datetime.strptime(stamp,'%Y%m%d%H%M%S').replace(tzinfo=timezone(timedelta(hours=8))).isoformat()
            elif stock['market']=='HK':
                as_of=datetime.strptime(stamp,'%Y/%m/%d %H:%M:%S').replace(tzinfo=timezone(timedelta(hours=8))).isoformat()
            else:
                as_of=datetime.strptime(stamp,'%Y-%m-%d %H:%M:%S').replace(tzinfo=ZoneInfo('America/New_York')).astimezone(timezone.utc).isoformat()
        except ValueError:raise DataUnavailable('行情缺少有效时间戳')from None
        pb_val=finite(fields[46])if stock['market']=='CN'and len(fields)>46 else(finite(fields[51])if stock['market']=='US'and len(fields)>51 else None)
        quote = {'price':finite(fields[3]),'previousClose':finite(fields[4]),'changePct':finite(fields[32]),'pe':finite(fields[39])if len(fields)>39 else None,'pb':pb_val,'asOf':as_of,'fetchedAt':iso_now(),'realtimeCertified':False,'source':'腾讯财经公开报价','sourceUrl':SOURCE_URLS['quote'],'currency':stock['currency']}
        if len(fields)>2 and fields[2]:quote['tencentCode']=fields[2].strip()
        get=lambda index: finite(fields[index]) if index<len(fields) else None
        cap_unit='亿元' if stock['market']=='CN' else ('亿港元' if stock['market']=='HK' else '亿美元')
        quote.update(open=get(5),high=get(33),low=get(34),change=get(31),volume=get(36),volumeUnit='手' if stock['market']=='CN' else '股',amount=get(37),amountUnit='万元' if stock['market']=='CN' else stock['currency'],turnoverPct=get(38) if stock['market']in ('CN','US') else None,amplitudePct=get(43),marketCap=get(45),marketCapUnit=cap_unit,orderBook={'bids':[],'asks':[],'volumeUnit':'手' if stock['market']=='CN' else '股','source':'腾讯公开报价快照'})
        if stock['market']=='CN':
            for side,start in [('bids',9),('asks',19)]:
                for level in range(5):
                    price,size=get(start+level*2),get(start+level*2+1)
                    if price is not None and price>0 and size is not None and size>0:quote['orderBook'][side].append({'level':level+1,'price':price,'size':size})
        return quote

    def batch_quotes(self,stocks):
        if not stocks:return {}
        codes=[s['symbol']if s['market']=='CN'else('hk'+s['symbol']if s['market']=='HK'else'us'+s['symbol'])for s in stocks]
        raw=self.request('https://qt.gtimg.cn/q='+','.join(codes),False,'gbk',timeout=QUOTE_HTTP_TIMEOUT_SECONDS,attempts=QUOTE_HTTP_ATTEMPTS,minimum_interval=QUOTE_REQUEST_MIN_INTERVAL_SECONDS);values={}
        lines={m.group(1):m.group(0)for m in re.finditer(r'v_([^=]+)="[^"]*"',raw)}
        for stock,code in zip(stocks,codes):
            try:values[(stock['market'],stock['symbol'])]=self.parse_tencent(stock,lines.get(code,''))
            except DataUnavailable:pass
        return values

    def yahoo_symbol(self,stock):
        if stock['market']=='HK':return str(int(stock['symbol'])).zfill(4)+'.HK'
        if stock['market']=='CN':return stock['symbol'][2:]+{'sh':'.SS','sz':'.SZ','bj':'.BJ'}[stock['symbol'][:2]]
        return stock['symbol'].replace('.','-')

    def yahoo(self,stock,quote_only=False,fast=False):
        ticker=stock.get('ticker') or self.yahoo_symbol(stock)
        chart_query='?interval=1m&range=1d' if quote_only else '?interval=1d&range=1y'
        chart_path='/v8/finance/chart/'+urllib.parse.quote(ticker,safe='')+chart_query
        options=dict(timeout=QUOTE_HTTP_TIMEOUT_SECONDS if fast else 12,attempts=QUOTE_HTTP_ATTEMPTS if fast else 2,minimum_interval=QUOTE_REQUEST_MIN_INTERVAL_SECONDS if fast else 0.35)
        try:value=self.request('https://query1.finance.yahoo.com'+chart_path,**options)
        except DataUnavailable:value=self.request('https://query2.finance.yahoo.com'+chart_path,**options)
        try:
            result=value['chart']['result'][0];meta=result['meta'];currency=meta.get('currency')
            if currency and currency!=stock['currency']:raise DataUnavailable('行情币种与股票市场不一致')
            timestamp=meta['regularMarketTime'];price=finite(meta['regularMarketPrice'])
            if price is None or price<=0:raise DataUnavailable('无有效行情')
            raw_closes=result['indicators']['quote'][0].get('close')or[]
            valid_closes=[finite(p) for p in raw_closes if finite(p) is not None]
            # Intraday chart bars are minutes, so their penultimate close is not
            # the previous trading day's close. Prefer the market metadata.
            previous_close=finite(meta.get('previousClose'))
            if not previous_close:
                previous_close=(finite(meta.get('chartPreviousClose')) if quote_only else (valid_closes[-2] if len(valid_closes)>1 else None))
            quote={'price':price,'previousClose':previous_close,'changePct':None,'pe':None,'pb':None,'asOf':datetime.fromtimestamp(timestamp,timezone.utc).isoformat(),'fetchedAt':iso_now(),'realtimeCertified':False,'source':'Yahoo Finance 公开行情','sourceUrl':'https://finance.yahoo.com/quote/'+urllib.parse.quote(ticker),'currency':currency or stock['currency']}
            quote.update(open=finite(meta.get('regularMarketOpen')),high=finite(meta.get('regularMarketDayHigh')),low=finite(meta.get('regularMarketDayLow')),volume=finite(meta.get('regularMarketVolume')),volumeUnit='股',amount=None,amountUnit=stock['currency'],turnoverPct=None,marketCap=finite(meta.get('marketCap')),marketCapUnit=stock['currency'],orderBook={'bids':[],'asks':[],'volumeUnit':'股','source':'未提供'})
            previous=quote['previousClose']
            if previous and previous>0:quote['changePct']=(price/previous-1)*100
            if quote_only:return {'quote':quote}
            indicator=result['indicators']['quote'][0];adj_list=result['indicators'].get('adjclose',[{}])[0].get('adjclose');closes=adj_list or indicator['close']
            bars=[]
            for i,ts in enumerate(result.get('timestamp')or[]):
                close=finite(closes[i]);volume=finite(indicator['volume'][i])
                if close is not None and close>0:bars.append({'date':datetime.fromtimestamp(ts,timezone.utc).date().isoformat(),'close':close,'volume':volume})
            ohlcv=[]
            has_adj=bool(adj_list)
            session=(meta.get('currentTradingPeriod')or{}).get('regular',{})
            session_start,session_end=session.get('start',0),session.get('end',0)
            for i,ts in enumerate(result.get('timestamp')or[]):
                values={k:finite((indicator.get(k)or[])[i]) for k in ('open','high','low','close','volume') if i<len(indicator.get(k)or[])}
                day=datetime.fromtimestamp(ts,timezone.utc).date().isoformat()
                quote_day=datetime.fromtimestamp(timestamp,timezone.utc).date().isoformat()
                if day==quote_day and session_start<=time.time()<session_end:continue
                if len(values)==5 and all(v is not None for v in values.values()) and all(values[k]>0 for k in ('open','high','low','close')) and values['volume']>=0:
                    if values['high']>=max(values['open'],values['close'],values['low']) and values['low']<=min(values['open'],values['close']):
                        if has_adj and i<len(adj_list):
                            adj_c=finite(adj_list[i])
                            if adj_c is not None and adj_c>0:
                                factor=adj_c/values['close']
                                if 0.01<=factor<=50.0 and abs(factor-1.0)>1e-4:
                                    values={
                                        'open':round(values['open']*factor,6),
                                        'high':round(values['high']*factor,6),
                                        'low':round(values['low']*factor,6),
                                        'close':round(adj_c,6),
                                        'volume':int(round(values['volume']/factor)) if (factor<=0.65 or factor>=1.5) else values['volume'],
                                    }
                        ohlcv.append({'date':day,**values})
            return {'bars':bars,'ohlcv':ohlcv,'quote':quote,'source':'Yahoo Finance 日线（'+('前复权 OHLCV 对齐' if has_adj else '原始 OHLCV')+'）','sourceUrl':quote['sourceUrl']}
        except (KeyError,TypeError,IndexError,ValueError):raise DataUnavailable('行情响应不完整') from None

    def sina_history(self,stock):
        url='https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?'+urllib.parse.urlencode({'symbol':stock['symbol'],'scale':240,'ma':'no','datalen':260})
        value=self.request(url);bars=[];ohlcv=[]
        for row in value if isinstance(value,list) else []:
            close=finite(row.get('close'));day=str(row.get('day',''))[:10]
            try:datetime.strptime(day,'%Y-%m-%d')
            except ValueError:continue
            if close is not None and close>0:
                bars.append({'date':day,'close':close,'volume':finite(row.get('volume'))})
                values={key:finite(row.get(key))for key in ('open','high','low','close','volume')}
                if all(v is not None for v in values.values())and min(values[k]for k in ('open','high','low','close'))>0 and values['volume']>=0 and values['high']>=max(values['open'],values['close'])and values['low']<=min(values['open'],values['close']):ohlcv.append({'date':day,**values})
        if not bars:raise DataUnavailable('新浪未提供有效历史日线')
        return {'bars':bars,'ohlcv':ohlcv,'source':'新浪财经日线（未复权，企业行动可能影响趋势）','sourceUrl':'https://finance.sina.com.cn/realstock/company/'+stock['symbol']+'/nc.shtml'}

    def tencent_history(self,symbol):
        url='https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?'+urllib.parse.urlencode({'param':symbol+',day,,,260,qfq'})
        value=self.request(url);data=(value.get('data')or{}).get(symbol)or{};adjusted=bool(data.get('qfqday'));bars=[];ohlcv=[]
        for row in data.get('qfqday')or data.get('day')or[]:
            if len(row)<6:continue
            o,close,h,l,vol=finite(row[1]),finite(row[2]),finite(row[3]),finite(row[4]),finite(row[5])
            day=str(row[0])[:10]
            try:datetime.strptime(day,'%Y-%m-%d')
            except ValueError:continue
            if close is not None and close>0:
                vol_shares=(vol*100.0 if (vol is not None and symbol.startswith(('sh','sz','bj'))) else vol)
                bars.append({'date':day,'close':close,'volume':vol_shares})
                if all(x is not None for x in (o,h,l,close,vol_shares)) and min(o,h,l,close)>0 and vol_shares>=0 and h>=max(o,close) and l<=min(o,close):
                    ohlcv.append({'date':day,'open':o,'high':h,'low':l,'close':close,'volume':vol_shares})
        if not bars:raise DataUnavailable('腾讯未提供有效历史日线')
        return {'bars':bars,'ohlcv':ohlcv,'source':'腾讯财经'+('前复权' if adjusted else '未复权')+'日线（企业行动可能影响趋势）','sourceUrl':'https://gu.qq.com/'+symbol}

    def tencent_ohlcv(self,stock,tencent_code=None):
        market,sym=stock['market'],stock['symbol']
        if market=='CN':
            if sym.startswith('bj'):return self.sina_history(stock)
            code=sym
        elif market=='HK':
            code='hk'+sym
        else:
            if not tencent_code:
                q=self.quote(stock)
                tencent_code=q.get('tencentCode')
            if not tencent_code:raise DataUnavailable('缺少美股代码映射')
            code='us'+tencent_code
        return self.tencent_history(code)

    def history(self,stock):
        # Yahoo has no dependable .BJ history; do not map Beijing symbols to another exchange.
        if stock['market']=='CN' and stock['symbol'].startswith('bj'):
            try:return self.sina_history(stock)
            except DataUnavailable:pass
        try:return self.yahoo(stock)
        except DataUnavailable:
            if stock['market']=='US':
                # Tencent sometimes uses a provider-specific code; resolve it
                # from its quote rather than assuming it matches the ticker.
                return self.tencent_ohlcv(stock)
            symbol=stock['symbol'] if stock['market']=='CN' else 'hk'+stock['symbol']
            try:
                history=self.tencent_history(symbol)
                if len(history['bars'])>=21:return history
            except DataUnavailable:history=None
            if stock['market']=='CN':
                try:return self.sina_history(stock)
                except DataUnavailable:pass
            secid=('1.' if stock['symbol'].startswith('sh') else '0.')+stock['symbol'][2:] if stock['market']=='CN' else '116.'+stock['symbol']
            url='https://push2his.eastmoney.com/api/qt/stock/kline/get?'+urllib.parse.urlencode({'secid':secid,'klt':101,'fqt':1,'lmt':260,'end':datetime.now(timezone.utc).strftime('%Y%m%d'),'fields1':'f1,f2,f3,f4,f5,f6','fields2':'f51,f52,f53,f54,f55,f56'})
            try:value=self.request(url)
            except DataUnavailable:
                if history:return history
                raise
            rows=(value.get('data')or{}).get('klines')or[];bars=[];ohlcv=[]
            for row in rows:
                fields=row.split(',')
                if len(fields)<6:continue
                o,c,h,l,v=finite(fields[1]),finite(fields[2]),finite(fields[3]),finite(fields[4]),finite(fields[5])
                if c is not None and c>0:
                    bars.append({'date':fields[0],'close':c,'volume':v})
                    if all(x is not None for x in (o,h,l,c,v)) and min(o,h,l,c)>0 and v>=0 and h>=max(o,c) and l<=min(o,c):
                        ohlcv.append({'date':fields[0],'open':o,'high':h,'low':l,'close':c,'volume':v})
            if not bars:
                if history:return history
                raise DataUnavailable('无历史日线')
            return {'bars':bars,'ohlcv':ohlcv,'source':'东方财富前复权日线','sourceUrl':'https://quote.eastmoney.com/'}

    def statement_rows(self,report,filter_expression,page_size=300):
        url='https://datacenter.eastmoney.com/securities/api/data/v1/get?'+urllib.parse.urlencode({'reportName':report,'columns':'ALL','filter':filter_expression,'pageNumber':1,'pageSize':page_size,'sortColumns':'' if report.endswith('ORGPROFILE') else 'REPORT_DATE','sortTypes':-1,'source':'F10','client':'PC'})
        value=self.request(url);result=value.get('result')or{}
        if not value.get('success') or not isinstance(result.get('data'),list):raise DataUnavailable('财报公开接口暂无该公司数据')
        return result['data']

    def fundamentals(self,stock):
        market,symbol=stock['market'],stock['symbol'];warnings=[];raw={};reports={}
        if market=='CN':
            prefix='RPT_DMSK_FN_';names={'income':prefix+'INCOME','balance':prefix+'BALANCE','cashflow':prefix+'CASHFLOW'};query='(SECURITY_CODE="'+symbol[2:]+'")'
        elif market=='HK':
            prefix='RPT_HKF10_FN_';names={'income':prefix+'INCOME_PC','balance':prefix+'BALANCE_PC','cashflow':prefix+'CASHFLOW_PC'};query='(SECUCODE="'+symbol+'.HK")'
        else:
            try:
                rows=self.statement_rows('RPT_USF10_INFO_ORGPROFILE','(SECURITY_CODE="'+symbol+'")')
                sec=rows[0]['SECUCODE']
            except DataUnavailable:
                # CIK/API credentials are not guessed; unknown symbols remain unavailable.
                raise DataUnavailable('暂无美股公司财报映射') from None
            query='(SECUCODE="'+sec+'")';names={'income':'RPT_USF10_FN_INCOME','balance':'RPT_USF10_FN_BALANCE','cashflow':'RPT_USSK_FN_CASHFLOW'}
        for kind,name in names.items():
            try:raw[kind]=self.statement_rows(name,query)
            except DataUnavailable:raw[kind]=[];warnings.append(kind+' 财报暂不可用')
        normalized=normalize_statements(market,raw)
        for kind,rows in raw.items():
            if rows:reports[kind]={'date':rows[0].get('REPORT_DATE','')[:10],'source':'东方财富公开财务报表','sourceUrl':SOURCE_URLS['financial']}
        return {'metrics':normalized,'statements':reports,'warnings':warnings,'fetchedAt':iso_now(),'sector':next((r.get('INDUSTRY_NAME')or r.get('BELONG_INDUSTRY') for rows in raw.values() for r in rows if r.get('INDUSTRY_NAME')or r.get('BELONG_INDUSTRY')),None)}

    def eastmoney_news(self,stock):
        name=re.sub(r'^(?:XD|XR|DR|\*?ST)+','',stock['name'],flags=re.I)
        parameter={'uid':'','keyword':stock['symbol'][2:] if stock['market']=='CN' else name,'type':['cmsArticleWebOld'],'client':'web','clientType':'web','clientVersion':'curr','param':{'cmsArticleWebOld':{'searchScope':'default','sort':'time','pageIndex':1,'pageSize':30}}}
        raw=self.request('https://search-api-web.eastmoney.com/search/jsonp?cb=stocknews&param='+urllib.parse.quote(json.dumps(parameter)),False)
        match=re.fullmatch(r'\s*stocknews\((.*)\);?\s*',raw,re.S)
        try:value=json.loads(match[1]) if match else json.loads(raw)
        except (ValueError,TypeError):raise DataUnavailable('东方财富新闻响应格式异常')from None
        rows=[];code=stock['symbol'][2:] if stock['market']=='CN' else stock['symbol']
        for item in (value.get('result')or{}).get('cmsArticleWebOld')or[]:
            title=re.sub(r'<[^>]*>','',item.get('title')or'');content=re.sub(r'<[^>]*>','',item.get('content')or'')
            # Search engines may return unrelated hits. Only retain explicit company/code matches.
            if name not in title+content and not re.search(r'(?<![A-Za-z0-9])'+re.escape(code)+r'(?![A-Za-z0-9])',title+content):continue
            try:published=datetime.strptime(item.get('date',''),'%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone(timedelta(hours=8))).isoformat()
            except ValueError:continue
            url=item.get('url')or''
            if urllib.parse.urlparse(url).scheme not in ('http','https'):continue
            rows.append({'title':title,'url':url,'publishedAt':published,'publisher':item.get('mediaName')or'东方财富新闻检索','verified':False})
        return rows

    def news(self,stock):
        try:
            rows=self.google_news(stock)
            if rows:return rows
        except DataUnavailable:
            if stock['market']!='CN':raise
        return self.eastmoney_news(stock) if stock['market']=='CN' else []

    def google_news(self,stock):
        query=re.sub(r'^(?:XD|XR|DR|\*?ST)+','',stock['name'],flags=re.I)+' when:30d'
        url='https://news.google.com/rss/search?'+urllib.parse.urlencode({'q':query,'hl':'zh-CN','gl':'CN','ceid':'CN:zh-Hans'})
        raw=self.request(url,False,maximum=2000000)
        try:
            tree=ET.fromstring(raw);rows=[]
            for item in tree.findall('./channel/item')[:15]:
                rows.append({'title':item.findtext('title')or'','url':item.findtext('link')or'','publishedAt':item.findtext('pubDate')or'','publisher':item.findtext('source')or'','verified':False})
            return rows
        except ET.ParseError:raise DataUnavailable('政策新闻源格式异常') from None

    def snapshot(self,stock,existing=None,force=False):
        existing=existing or {};warnings=[];snapshot=dict(existing)
        snapshot['stock']=dict(stock);snapshot['fetchedAt']=iso_now()
        for key,ttl,loader in [('quote',0,lambda:self.quote(stock)),('history',60,lambda:self.history(stock)),('fundamentals',300,lambda:self.fundamentals(stock)),('news',60,lambda:self.news(stock))]:
            try:snapshot[key]=self.cached((stock['market'],stock['symbol'],key),ttl,loader)
            except DataUnavailable as exc:warnings.append({'quote':'股票报价','history':'个股日线','fundamentals':'财务报表','news':'公司新闻'}[key]+'：'+str(exc))
        try:
            benchmark=MARKETS[stock['market']]['benchmark']
            snapshot['benchmark']=self.cached(('benchmark',stock['market']),60,lambda:self.yahoo({'market':stock['market'],'symbol':benchmark,'ticker':benchmark,'currency':stock['currency']}))
        except DataUnavailable:
            if stock['market']=='CN':
                try:snapshot['benchmark']=self.cached(('benchmark-fallback','CN'),60,lambda:self.tencent_history('sh000001'))
                except DataUnavailable:warnings.append('市场基准行情暂不可用')
            else:warnings.append('市场基准行情暂不可用')
        snapshot['warnings']=warnings
        return snapshot


def ratio(numerator,denominator):
    return numerator/denominator if numerator is not None and denominator is not None and denominator>0 else None


def normalize_statements(market,raw):
    """Align statement date AND duration; never mix US quarterly and cumulative figures."""
    metrics={};income=raw.get('income')or[];cash=raw.get('cashflow')or[];balance=raw.get('balance')or[]
    if market=='CN':
        i=income[0] if income else {};b=balance[0]if balance else {};c=next((r for r in cash if r.get('REPORT_DATE')==i.get('REPORT_DATE')), {})
        metrics={'revenue':first_number(i,'TOTAL_OPERATE_INCOME','OPERATE_INCOME'),'netIncome':first_number(i,'PARENT_NETPROFIT'),'operatingCashFlow':first_number(c,'NETCASH_OPERATE'),'capex':first_number(c,'CONSTRUCT_LONG_ASSET'),'totalAssets':first_number(b,'TOTAL_ASSETS'),'totalLiabilities':first_number(b,'TOTAL_LIABILITIES'),'equity':first_number(b,'TOTAL_EQUITY'),'revenueGrowth':ratio(first_number(i,'TOI_RATIO'),100),'profitGrowth':ratio(first_number(i,'PARENT_NETPROFIT_RATIO'),100),'reportDate':i.get('REPORT_DATE','')[:10],'cashflowDate':c.get('REPORT_DATE','')[:10],'balanceDate':b.get('REPORT_DATE','')[:10],'currency':'CNY','period':'年初至报告期累计','disclosedAt':i.get('NOTICE_DATE','')[:10]}
    else:
        latest=max((r.get('REPORT_DATE','') for r in income),default='')
        candidates=[r for r in income if r.get('REPORT_DATE')==latest]
        # Choose one duration from actual income rows. Prefer cumulative duration when available.
        start=min((r.get('START_DATE','') for r in candidates if r.get('START_DATE')),default='')
        chosen=[r for r in candidates if not start or r.get('START_DATE')==start]
        chosen_cash=[r for r in cash if r.get('REPORT_DATE')==latest and (not start or r.get('START_DATE')==start)]
        balance_date=max((r.get('REPORT_DATE','') for r in balance),default='')
        chosen_balance=[r for r in balance if r.get('REPORT_DATE')==balance_date]
        def find(rows,names):
            for name in names:
                for row in rows:
                    if (row.get('STD_ITEM_NAME')or row.get('ITEM_NAME'))==name:return finite(row.get('AMOUNT'))
            return None
        metrics={'revenue':find(chosen,['营业额','营业收入','营运收入','总收入','收入','营业总收入']),'netIncome':find(chosen,['股东应占溢利','净利润','归属于母公司股东净利润','归属于普通股股东净利润','净收益']),'operatingCashFlow':find(chosen_cash,['经营业务现金净额','经营活动产生的现金流量净额']),'capex':find(chosen_cash,['购买固定资产','购建固定资产','购建物业、厂房及设备']),'totalAssets':find(chosen_balance,['总资产','资产总额','资产总计']),'totalLiabilities':find(chosen_balance,['总负债','负债总额','负债合计']),'equity':find(chosen_balance,['总权益','股东权益合计','股东权益']),'reportDate':latest[:10],'cashflowDate':latest[:10] if chosen_cash else '', 'balanceDate':balance_date[:10],'currency':next((r.get('CURRENCY_CODE')or r.get('CURRENCY_ABBR')or r.get('CURRENCY') for r in candidates if r.get('CURRENCY_CODE')or r.get('CURRENCY_ABBR')or r.get('CURRENCY')),'未知'),'period':start[:10]+' — '+latest[:10],'disclosedAt':None}
        # Compare like-for-like prior-year duration; do not annualize a quarter or fabricate YoY.
        for key,names in [('revenueGrowth',['营业额','营业收入','营运收入','总收入','收入']),('profitGrowth',['股东应占溢利','净利润','归属于普通股股东净利润','净收益'])]:
            current=metrics['revenue' if key=='revenueGrowth' else 'netIncome']
            previous_date=str(int(latest[:4])-1)+latest[4:] if latest else ''
            previous_start=str(int(start[:4])-1)+start[4:] if start else ''
            previous=find([r for r in income if r.get('REPORT_DATE')==previous_date and (not start or r.get('START_DATE')==previous_start)],names)
            metrics[key]=(current/previous-1) if current is not None and previous is not None and previous>0 else None
    operating,capex=metrics.get('operatingCashFlow'),metrics.get('capex')
    metrics['freeCashFlow']=operating-abs(capex) if operating is not None and capex is not None else None
    metrics['cashMargin']=ratio(operating,metrics.get('revenue')) if metrics.get('reportDate')==metrics.get('cashflowDate') else None
    metrics['netMargin']=ratio(metrics.get('netIncome'),metrics.get('revenue'))
    metrics['debtRatio']=ratio(metrics.get('totalLiabilities'),metrics.get('totalAssets'))
    return metrics
