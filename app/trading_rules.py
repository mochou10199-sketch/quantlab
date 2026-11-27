"""Exchange constraints for the supported long-only, cash-account simulator.
Calendar coverage and unknown instrument metadata are explicit, never inferred open.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
from zoneinfo import ZoneInfo
import re
import json
from hk_instruments import SOURCE as HK_INSTRUMENT_SOURCE

VERSION = '2026-10-10.1'
SOURCES = {
 'CN': 'https://www.sse.com.cn/disclosure/dealinstruc/closed/',
 'HK': 'https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/ce_SEHK_CT_075_2025.pdf',
 'US': 'https://www.nyse.com/trade/hours-calendars'}
RULE_SOURCES = {
 'CN': 'https://www.sse.com.cn/lawandrules/sselawsrules2025/fund/trading/c/c_20260424_10817739.shtml',
 'BJ': 'https://www.bse.cn/jygl_list/200028217.html',
 'SZ': 'https://investor.szse.cn/lawrules/rule/trade/t20260424_620190.html',
 'HK': 'https://www.hkex.com.hk/Global/Exchange/FAQ/Securities-Market/Trading/Securities-Market-Operations?sc_lang=en',
 'US': 'https://www.sec.gov/compliance/risk-alerts/shortening-securities-transaction-settlement-cycle'}
FEE_SOURCES={
 'CN':['https://www.sse.com.cn/lawandrules/sselawsrules2025/charge/','https://www.hkex.com.hk/Services/Rules-and-Forms-and-Fees/Fees/Securities-%28Stock-Connect%29/Trading/Transactions?sc_lang=en','https://www.mof.gov.cn/caizhengshipin/caizhengxinwen2/202308/t20230828_3904230.htm'],
 'HK':['https://www.hkex.com.hk/Services/Rules-and-Forms-and-Fees/Fees/Securities-%28Hong-Kong%29/Trading/Transactions?sc_lang=en','https://www.ird.gov.hk/eng/tax/bus_stamp.htm'],
 'US':['https://www.sec.gov/rules-regulations/fee-rate-advisories/2026-2','https://www.sec.gov/rules-regulations/fee-rate-advisories/2025-2','https://www.sec.gov/newsroom/press-releases/2024-47','https://www.govinfo.gov/content/pkg/FR-2026-09-23/html/2026-19392.htm','https://www.finra.org/sites/default/files/2024-11/sr-finra-2024-019.pdf']}
def dates_between(start, end):
 d=date.fromisoformat(start);last=date.fromisoformat(end);out=set()
 while d<=last:out.add(d.isoformat());d+=timedelta(days=1)
 return out
SUPPORTED_YEARS = {2026, 2027}
HOLIDAYS = {
 'CN': set().union(*(dates_between(a,b) for a,b in [
  ('2026-01-01','2026-01-03'),('2026-02-15','2026-02-23'),('2026-04-04','2026-04-06'),('2026-05-01','2026-05-05'),('2026-06-19','2026-06-21'),('2026-09-25','2026-09-27'),('2026-10-01','2026-10-07'),
  ('2027-01-01','2027-01-03'),('2027-02-05','2027-02-13'),('2027-04-03','2027-04-05'),('2027-05-01','2027-05-05'),('2027-06-09','2027-06-09'),('2027-09-15','2027-09-15'),('2027-10-01','2027-10-07')])),
 'HK': set((
  '2026-01-01 2026-02-17 2026-02-18 2026-02-19 2026-04-03 2026-04-06 2026-04-07 2026-05-01 2026-05-25 2026-06-19 2026-07-01 2026-10-01 2026-10-19 2026-12-25 '
  '2027-01-01 2027-02-08 2027-02-09 2027-03-26 2027-03-29 2027-04-05 2027-05-13 2027-06-09 2027-07-01 2027-09-16 2027-10-01 2027-10-08 2027-12-27').split()),
 'US': set((
  '2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25 '
  '2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24').split())}
HALF_DAYS = {
 'CN': set(),
 'HK': set('2026-02-16 2026-12-24 2026-12-31 2027-02-05 2027-12-24 2027-12-31'.split()),
 'US': set('2026-11-27 2026-12-24 2027-11-26'.split())}
US_BANK_HOLIDAYS=set('2026-10-12 2026-11-11 2027-10-11 2027-11-11'.split())
ZONES={'CN':'Asia/Shanghai','HK':'Asia/Hong_Kong','US':'America/New_York'}
def local_time(market, stamp=None):
 return (stamp or datetime.now(timezone.utc)).astimezone(ZoneInfo(ZONES[market]))
def is_business_day(market, day, settlement=False):
 if day.year not in SUPPORTED_YEARS:raise ValueError('交易日历尚未核验该年份，暂不能模拟成交或交收')
 return day.weekday()<5 and day.isoformat() not in HOLIDAYS[market] and not (settlement and ((market=='HK' and day.isoformat() in HALF_DAYS['HK']) or (market=='US' and day.isoformat() in US_BANK_HOLIDAYS)))
def settlement_date(market, day, days):
 while days:
  day+=timedelta(days=1)
  if is_business_day(market,day,settlement=True):days-=1
 return day.isoformat()
def session(market, stamp=None):
 t=local_time(market,stamp);day=t.date();minute=t.hour*60+t.minute
 result=dict(market=market,localTime=t.isoformat(),tradeDate=day.isoformat(),timezone=ZONES[market],calendarYear=day.year if day.year in SUPPORTED_YEARS else 2026,calendarSource=SOURCES[market],rulesVersion=VERSION,canFill=False)
 if day.year not in SUPPORTED_YEARS:label='日历未核验'
 elif not is_business_day(market,day):label='休市'
 elif market=='CN':
  label='连续竞价' if 570<=minute<690 or 780<=minute<897 else '集合竞价' if 555<=minute<565 or 897<=minute<900 else '午间休市' if 690<=minute<780 else '非交易时段'
 elif market=='HK':
  label='连续交易' if 570<=minute<720 or (day.isoformat() not in HALF_DAYS['HK'] and 780<=minute<960) else '集合竞价' if 540<=minute<570 or (day.isoformat() not in HALF_DAYS['HK'] and 960<=minute<970) or (day.isoformat() in HALF_DAYS['HK'] and 720<=minute<730) else '午间休市' if day.isoformat() not in HALF_DAYS['HK'] and 720<=minute<780 else '非交易时段'
 else:
  end=780 if day.isoformat() in HALF_DAYS['US'] else 960
  label='正常交易' if 570<=minute<end else '非交易时段'
 result.update(phase=label,canFill=label in ('连续竞价','连续交易','正常交易'),halfDay=day.isoformat() in HALF_DAYS[market])
 return result

def instrument_profile(db,market,symbol,name=''):
 metadata=None
 if market=='HK':
  row=db.execute('SELECT data,fetched_at FROM hk_instruments WHERE symbol=?',(symbol.split(':')[-1].zfill(5),)).fetchone()
  if row:metadata={**json.loads(row['data']),'fetchedAt':row['fetched_at']}
 return profile(market,symbol,name,metadata)

def profile(market, symbol, name='', metadata=None):
 symbol=symbol.split(':')[-1].lower();minimum=step=1;cap=1000000;band=None;board='普通股';blocked=None
 if market=='CN':
  if re.fullmatch(r'sh68\d{4}',symbol):minimum=200;step=1;cap=100000;band=.20;board='科创板'
  elif re.fullmatch(r'sz30\d{4}',symbol):minimum=step=100;band=.20;board='创业板'
  elif re.fullmatch(r'bj\d{6}',symbol):minimum=100;step=1;band=.30;board='北交所'
  elif re.fullmatch(r'(sh60|sz00)\d{4}',symbol):minimum=step=100;band=.10;board='主板'
  else:blocked='该证券品类尚未核验交易规则'
  if re.search(r'ST|退',name.upper()):blocked='风险警示或退市整理证券需核验专属状态与限价规则，暂不模拟成交';band=None
 elif market=='HK':
  minimum=step=None;band=None;blocked='港股每手股数与最小价差尚未从可靠证券资料核验，暂不模拟成交'
  if metadata:
   try:
    stamp=datetime.fromisoformat(metadata['fetchedAt']);day=date.fromisoformat(metadata['asOf']);today=local_time('HK').date()
    fresh=0<=(datetime.now(timezone.utc)-stamp).total_seconds()<=86400 and 0<=(today-day).days<=7
    valid=metadata.get('sourceUrl')==HK_INSTRUMENT_SOURCE and metadata.get('symbol')==symbol and metadata.get('category')=='Equity' and metadata.get('currency')=='HKD' and metadata.get('spreadTable')=='1' and metadata.get('stampDuty')in('Y','N') and type(metadata.get('boardLot'))is int and metadata['boardLot']>0
    if fresh and valid:minimum=step=metadata['boardLot'];blocked=None;board='港股普通股（每手 %s 股）'%minimum
    else:blocked=('港交所证券资料标注生效日期 %s，尚未生效，暂不模拟成交'%day.isoformat())if day>today else '港交所证券资料过期或证券品类未核验，暂不模拟成交'
   except (KeyError,ValueError,TypeError):pass
 elif market!='US':blocked='未知市场不能使用普通股票规则'
 return dict(market=market,symbol=symbol,board=board,buyMinimum=minimum,quantityStep=step,maxQuantity=cap,priceTick=.01 if market=='CN' else None,dailyLimit=band,sameDaySell=market!='CN',saleCashSettlementDays=0 if market=='CN' else 2 if market=='HK' else 1,blockedReason=blocked,rulesVersion=VERSION,stampDutyApplies=metadata.get('stampDuty')=='Y' if metadata else None,instrumentSource=metadata,sourceUrl=RULE_SOURCES.get('BJ' if board=='北交所' else 'SZ' if market=='CN' and symbol.startswith('sz') else market))
def validate_quantity(rule, side, quantity, available=0):
 if rule['blockedReason']:raise ValueError(rule['blockedReason'])
 minimum,step=rule['buyMinimum'],rule['quantityStep']
 if rule['market']=='HK' and quantity%step:raise ValueError('港股零股需专属盘口资料，本版本仅模拟整手成交')
 if quantity>rule['maxQuantity']:raise ValueError('超过该板块单笔申报数量上限')
 if side=='sell' and quantity>available:raise ValueError('可卖持仓不足；A 股当日买入部分不能卖出')
 if side=='sell' and quantity==available and quantity<minimum:return
 if side=='sell' and rule['market']=='CN' and step==100 and quantity>=minimum and quantity%step==available%step:return
 if quantity<minimum or quantity%step:raise ValueError('该板块申报至少 %s 股，数量按 %s 股递增；零股余额需一次卖出'%(minimum,step))
def round_tick(value, tick=.01):
 return float((Decimal(str(value))/Decimal(str(tick))).quantize(Decimal('1'),rounding=ROUND_HALF_UP)*Decimal(str(tick)))
def limit_bounds(rule, previous):
 if not rule['dailyLimit']:return None
 if not previous or previous<=0:raise ValueError('前收盘参考价缺失，不能核验涨跌停价格')
 return (round_tick(previous*(1-rule['dailyLimit'])),round_tick(previous*(1+rule['dailyLimit'])))
def fill_price(rule, side, reference, slip_bps, previous=None):
 price=reference*(1+slip_bps/10000*(1 if side=='buy' else -1))
 if rule['priceTick']:price=round_tick(price,rule['priceTick'])
 if rule['market']=='HK':
  if rule['blockedReason']:raise ValueError(rule['blockedReason'])
  for _ in range(2):price=round_tick(price,hk_tick(price))
 bounds=limit_bounds(rule,previous)
 if bounds:
  lo,hi=bounds
  if not lo<=reference<=hi:raise ValueError('报价不符合常规涨跌幅范围，可能涉及企业行动或特殊交易状态，需核验')
  if (side=='buy' and reference>=hi) or (side=='sell' and reference<=lo):raise ValueError('处于涨停买入或跌停卖出边界，缺少盘口排队证据，暂不模拟成交')
  if not lo<=price<=hi:raise ValueError('滑点后价格越过涨跌停范围')
 if price<=0:raise ValueError('模拟成交价格无效')
 return price

def hk_tick(price):
 if not .01<=price<=9995:raise ValueError('港股价格超出已核验价位表')
 for upper,tick in ((.25,.001),(10,.005),(20,.01),(50,.02),(100,.05),(200,.1),(500,.2),(1000,.5),(2000,1),(5000,2),(9995,5)):
  if price<=upper:return tick

def fees(rule, side, value, commission_bps, day, quantity=0):
 # Statutory/market charges are separated from a broker-specific commission assumption.
 market=rule['market'];commission=round_tick(value*commission_bps/10000)
 if market=='CN':
  stamp=round_tick(value*(.0005 if day>='2023-08-28' else .001)) if side=='sell' else 0
  trading_fee=round_tick(value*.0000341)
  securities_management=round_tick(value*.00002)
  transfer_fee=round_tick(value*.00001)
  total=commission+stamp+trading_fee+securities_management+transfer_fee
  return dict(commission=commission,stampDuty=stamp,exchangeHandlingFee=trading_fee,securitiesManagementFee=securities_management,transferFee=transfer_fee,total=round_tick(total),scope='券商佣金为设置的基点假设；另计A股经手费、证管费、过户费及卖方印花税。未含券商最低佣金、规费优惠等个性化条款',sources=FEE_SOURCES['CN'])
 if market=='HK':
  amount=Decimal(str(value)).quantize(Decimal('.001'),rounding=ROUND_HALF_UP)
  stamp=int((amount*Decimal('.001')).to_integral_value(rounding=ROUND_CEILING))if rule.get('stampDutyApplies')else 0
  levies={key:float((amount*Decimal(rate)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))for key,rate in [('tradingFee','.0000565'),('sfcLevy','.000027'),('afrcLevy','.0000015')]}
  return dict(commission=commission,stampDuty=stamp,**levies,total=round_tick(commission+stamp+sum(levies.values())),scope='券商佣金为假设；计入港股印花税、交易费及监管征费。未含券商清算、最低佣金及账户专属收费',sources=FEE_SOURCES['HK'])
 if market=='US':
  sec_rate=.0000206 if day>='2026-04-04' else 0 if day>='2025-05-14' else .0000278 if day>='2024-05-22' else .000008 if day>='2024-01-01' else None
  sec_fee=round_tick(value*sec_rate) if side=='sell' and sec_rate is not None else 0
  # FINRA TAF: 2024-25 $0.000166/share, capped $8.30; 2026
  # $0.000195/share, capped $9.79 through Sep, then zero in Q4.
  taf=0
  if side=='sell' and quantity:
   if ('2026-01-01'<=day<'2026-10-01') or day>='2027-01-01':taf=round_tick(min(quantity*.000195,9.79))
   elif '2024-01-01'<=day<'2026-01-01':taf=round_tick(min(quantity*.000166,8.30))
  total=round_tick(commission+sec_fee+taf)
  return dict(commission=commission,secSection31=sec_fee,finraTaf=taf,total=total,feeScheduleStatus='官方费率已配置' if day>='2024-01-01' else '较早年份费用未核验',scope='券商佣金为假设；估算计入卖出SEC Section 31费及FINRA TAF（2026年第四季度TAF为零）。券商是否转嫁及路由费因账户而异',sources=FEE_SOURCES['US'])
 return dict(commission=commission,total=commission,scope='仅含佣金假设')
def locked_quantity(db, account_id, symbol, market, day):
 if market!='CN':return 0
 total=0
 for r in db.execute("SELECT quantity,filled_at FROM paper_orders WHERE account_id=? AND symbol=? AND side='buy'",(account_id,symbol)):
  if local_time(market,datetime.fromisoformat(r['filled_at'])).date().isoformat()==day:total+=r['quantity']
 return total

def settle_cash(db, account_id):
 rows=db.execute('SELECT * FROM paper_cash_pending WHERE account_id=? AND released_at IS NULL',(account_id,)).fetchall()
 for r in rows:
  current=local_time(r['market']);today=current.date().isoformat()
  # Conservative simulated availability, not confirmation from a clearing house.
  if r['settlement_date']<today or (r['settlement_date']==today and current.hour>=17):
   db.execute('UPDATE paper_accounts SET cash=cash+? WHERE id=?',(r['amount'],account_id))
   db.execute('UPDATE paper_cash_pending SET released_at=? WHERE order_id=?',(datetime.now(timezone.utc).isoformat(),r['order_id']))
 return sum(r['amount'] for r in db.execute('SELECT amount FROM paper_cash_pending WHERE account_id=? AND released_at IS NULL',(account_id,)))
