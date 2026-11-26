"""Regression checks use temporary encrypted databases, never real user accounts."""
import json
import unittest
import test_potential as helpers
from storage_security import sqlite3

class UserIsolationTests(unittest.TestCase):
    setUp=helpers.PotentialAPITests.setUp
    tearDown=helpers.PotentialAPITests.tearDown
    request=helpers.PotentialAPITests.request
    user=helpers.PotentialAPITests.user

    def account(self,user):
        code,value=self.request('/api/paper/accounts','POST',dict(name='private',currency='CNY',initialCash=100000),user)
        self.assertEqual(code,201)
        return value['id']

    def test_cross_user_account_control_and_independent_cash(self):
        a,b=self.account(self.a),self.account(self.b)
        before=self.request('/api/paper/accounts/'+b,user=self.b)[1]
        for suffix in ['', '/autopilot', '/events']:
            self.assertEqual(self.request('/api/paper/accounts/'+a+suffix,user=self.b)[0],404)
        self.assertEqual(self.request('/api/paper/accounts/'+a+'/autopilot','POST',dict(enabled=False),self.b)[0],404)
        self.assertEqual(self.request('/api/paper/orders','POST',dict(accountId=a,datasetId='unknown',side='buy',quantity=100,idempotencyKey='same'),self.b)[0],404)
        self.assertEqual(self.request('/api/paper/accounts/'+a+'/autopilot','POST',dict(enabled=False),self.a)[0],200)
        after=self.request('/api/paper/accounts/'+b,user=self.b)[1]
        for key in ['cash','equity','positions','orders']:
            self.assertEqual(before[key],after[key])
        self.assertEqual([r['id']for r in self.request('/api/paper/accounts',user=self.b)[1]['accounts']],[b])

    def test_database_rejects_cross_workspace_relationships_and_transfers(self):
        a,b=self.account(self.a),self.account(self.b)
        with self.server.store.db()as db:
            tenants={r['username']:r['tenant_id']for r in db.execute('SELECT username,tenant_id FROM users')}
            for name in ['alice','bob']:
                db.execute('INSERT INTO datasets VALUES(?,?,?,?,?,?,?,?)',(name+'-data',tenants[name],'TEST','CN','CNY','isolated fixture','2026-10-08','[]'))
            a_t,b_t=tenants['alice'],tenants['bob']
            statements=[
                ('UPDATE paper_accounts SET tenant_id=? WHERE id=?',(b_t,a)),
                ('UPDATE datasets SET tenant_id=? WHERE id=?',(b_t,'alice-data')),
                ('INSERT INTO backtests VALUES(?,?,?,?,?,?)',('invalid',a_t,'bob-data','{}','{}','2026-10-08')),
                ('INSERT INTO paper_autopilot(account_id,tenant_id,config,updated_at)VALUES(?,?,?,?)',(a,b_t,'{}','2026-10-08')),
                ('INSERT INTO paper_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',('invalid',a_t,a,'bob-data','same','TEST','buy',100,1,0,'2026-10-08','2026-10-08','fixture')),
                ('UPDATE users SET tenant_id=? WHERE username=?',(a_t,'bob')),
            ]
            for sql,args in statements:
                with self.assertRaises(sqlite3.IntegrityError):db.execute(sql,args)
            self.assertEqual(db.execute('SELECT cash FROM paper_accounts WHERE id=?',(b,)).fetchone()[0],100000)

    def test_workspace_header_prevents_cookie_switch_read_and_write(self):
        import http.client
        self.assertNotEqual(self.a['workspaceId'],self.b['workspaceId'])
        for method,body in [('GET',None),('POST',dict(name='must-not-create',currency='CNY',initialCash=100))]:
            connection=http.client.HTTPConnection('127.0.0.1',self.port)
            connection.request(method,'/api/paper/accounts',json.dumps(body)if body else None,
                {'Content-Type':'application/json','Cookie':self.b['cookie'],'X-CSRF-Token':self.b['csrfToken'],'X-Workspace-Id':self.a['workspaceId']})
            response=connection.getresponse()
            self.assertEqual(response.status,409)
            self.assertEqual(response.getheader('X-Workspace-Id'),self.b['workspaceId'])
            response.read();connection.close()
        self.assertEqual(self.request('/api/paper/accounts',user=self.b)[1]['accounts'],[])

    def test_same_draft_key_independent_update_and_delete(self):
        for user,value in [(self.a,'alice private'),(self.b,'bob private')]:
            self.assertEqual(self.request('/api/security/drafts','POST',dict(key='same-key',value=value),user)[0],200)
        self.request('/api/security/drafts','POST',dict(key='same-key',value=None),self.a)
        self.assertEqual(self.request('/api/security/drafts',user=self.b)[1]['drafts'],{'same-key':'bob private'})

    def test_orders_and_same_idempotency_key_do_not_affect_other_user(self):
        from test_system import CSV
        a,b=self.account(self.a),self.account(self.b)
        def dataset(user):
            code,value=self.request('/api/datasets','POST',dict(symbol='TEST',market='test-market',currency='CNY',source='isolated fixture',csv=CSV),user)
            self.assertEqual(code,201);return value['id']
        ad,bd=dataset(self.a),dataset(self.b)
        order=dict(accountId=a,datasetId=ad,side='buy',quantity=10,feeBps=0,slippageBps=0,idempotencyKey='same-order')
        self.assertEqual(self.request('/api/paper/orders','POST',{**order,'datasetId':bd},self.a)[0],404)
        code,first=self.request('/api/paper/orders','POST',order,self.a);self.assertEqual(code,201)
        bob=self.request('/api/paper/accounts/'+b,user=self.b)[1]
        self.assertEqual(bob['cash'],100000);self.assertEqual(bob['orders'],[]);self.assertEqual(bob['positions'],[])
        code,second=self.request('/api/paper/orders','POST',{**order,'accountId':b,'datasetId':bd},self.b)
        self.assertEqual(code,201);self.assertNotEqual(first['id'],second['id'])
        self.assertEqual(self.request('/api/paper/orders','POST',order,self.a)[1]['id'],first['id'])
        for account,user,identity in [(a,self.a,first['id']),(b,self.b,second['id'])]:
            value=self.request('/api/paper/accounts/'+account,user=user)[1]
            self.assertEqual([r['id']for r in value['orders']],[identity])

if __name__=='__main__':unittest.main()
