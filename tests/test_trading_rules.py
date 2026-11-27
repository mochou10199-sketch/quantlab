import sys
import unittest
from pathlib import Path
from datetime import datetime,date,timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import trading_rules as t
from quant import backtest

class ExchangeRuleTests(unittest.TestCase):
 def test_calendars_lunch_auctions_and_dst(self):
  def phase(m,s):return t.session(m,datetime.fromisoformat(s))
  self.assertEqual(phase('CN','2026-10-04T02:00:00+00:00')['phase'],'休市')
  self.assertFalse(phase('CN','2026-10-07T02:00:00+00:00')['canFill'])
  self.assertTrue(phase('CN','2026-10-08T02:00:00+00:00')['canFill'])
  self.assertEqual(phase('CN','2026-10-08T04:00:00+00:00')['phase'],'午间休市')
  self.assertEqual(phase('CN','2026-10-08T06:58:00+00:00')['phase'],'集合竞价')
  self.assertFalse(phase('HK','2026-12-24T05:00:00+00:00')['canFill'])
  self.assertTrue(phase('US','2026-07-06T13:30:00+00:00')['canFill'])
  self.assertFalse(phase('US','2026-01-05T13:30:00+00:00')['canFill'])
  self.assertTrue(phase('US','2026-01-05T14:30:00+00:00')['canFill'])
  self.assertFalse(phase('US','2026-11-27T18:00:00+00:00')['canFill'])
  self.assertEqual(phase('US','2027-01-01T15:00:00+00:00')['phase'],'休市')
  self.assertTrue(phase('US','2027-01-04T15:00:00+00:00')['canFill'])
  self.assertEqual(phase('US','2028-01-04T15:00:00+00:00')['phase'],'日历未核验')
 def test_settlement_skips_weekends_holidays_and_hk_half_days(self):
  self.assertEqual(t.settlement_date('US',date(2026,11,25),1),'2026-11-27')
  self.assertEqual(t.settlement_date('US',date(2026,11,27),1),'2026-11-30')
  self.assertEqual(t.settlement_date('US',date(2026,10,9),1),'2026-10-13')
  self.assertTrue(t.session('US',datetime.fromisoformat('2026-10-12T14:00:00+00:00'))['canFill'])
  self.assertEqual(t.settlement_date('HK',date(2026,12,23),2),'2026-12-29')
  self.assertEqual(t.settlement_date('US',date(2026,12,31),1),'2027-01-04')
  with self.assertRaises(ValueError):t.settlement_date('US',date(2027,12,31),1)
 def test_board_minimum_increment_and_odd_lot_sells(self):
  main=t.profile('CN','sh600519');star=t.profile('CN','sh688001');bj=t.profile('CN','bj920001')
  with self.assertRaises(ValueError):t.validate_quantity(main,'buy',101)
  t.validate_quantity(main,'buy',100)
  with self.assertRaises(ValueError):t.validate_quantity(star,'buy',199)
  t.validate_quantity(star,'buy',201);t.validate_quantity(bj,'buy',101)
  t.validate_quantity(main,'sell',50,50);t.validate_quantity(main,'sell',150,250)
  with self.assertRaises(ValueError):t.validate_quantity(main,'sell',100,0)
  with self.assertRaises(ValueError):t.validate_quantity(t.profile('HK','00700'),'buy',100)
  self.assertTrue(t.profile('CN','sh600001','*ST test')['blockedReason'])
 def test_limit_edges_rounding_and_tax(self):
  r=t.profile('CN','sh600519')
  self.assertEqual(t.limit_bounds(r,10.05),(9.05,11.06))
  for side,price in [('buy',110),('sell',90)]:
   with self.assertRaises(ValueError):t.fill_price(r,side,price,0,100)
  with self.assertRaises(ValueError):t.fill_price(r,'buy',109.99,10,100)
  with self.assertRaises(ValueError):t.fill_price(r,'buy',100,0,None)
  self.assertEqual(t.fees(r,'buy',10000,3,'2026-10-04')['total'],3.64)
  self.assertEqual(t.fees(r,'sell',10000,3,'2026-10-04')['total'],8.64)
 def test_backtest_forces_rules_and_retains_limit_blocked_signal(self):
  bars=[dict(date='2026-09-%02d'%(i+1),open=100,high=101,low=99,close=100,volume=1000) for i in range(9)]
  bars[5].update(open=110,high=110,low=110,close=110)
  bars[6].update(open=105,high=106,low=104,close=105)
  r=backtest(bars,dict(strategy='buy_hold',lotSize=1,settlementDays=0,feeBps=0,slippageBps=0),t.profile('CN','sh600519'))
  self.assertEqual(r['parameters']['lotSize'],100);self.assertEqual(r['parameters']['settlementDays'],1)
  self.assertEqual(r['trades'][0]['date'],bars[6]['date']);self.assertEqual(r['trades'][0]['quantity']%100,0)
  self.assertTrue(any('边界' in x['reason'] for x in r['blockedExecutions']))
  self.assertEqual(r['tradingRules']['rulesVersion'],t.VERSION)

if __name__=='__main__':unittest.main()
