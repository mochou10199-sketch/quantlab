import base64
import hashlib
import json
import shutil
import sqlite3 as plain_sqlite
import tempfile
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import test_potential as helpers
from server import password_hash,password_matches,Store
from storage_security import StorageSecurity,migrate

class StorageCryptoTests(unittest.TestCase):
    def test_concurrent_encrypted_connection_lifecycle_does_not_hang(self):
        script='''
import concurrent.futures,tempfile,sys
from pathlib import Path
sys.path.insert(0,'app')
from server import Store
with tempfile.TemporaryDirectory()as tmp:
 s=Store(Path(tmp)/'parallel.db')
 with s.db()as db:db.execute('CREATE TABLE counter(value INTEGER)');db.execute('INSERT INTO counter VALUES(0)')
 def worker(number):
  for i in range(150):
   with s.db()as db:
    if number<2:db.execute('UPDATE counter SET value=value+1')
    else:db.execute('SELECT value FROM counter').fetchone()
 with concurrent.futures.ThreadPoolExecutor(max_workers=12)as pool:list(pool.map(worker,range(12)))
 with s.db()as db:assert db.execute('SELECT value FROM counter').fetchone()[0]==300
'''
        result=subprocess.run([sys.executable,'-c',script],cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
    def test_encrypted_database_wal_and_page_authentication(self):
        with tempfile.TemporaryDirectory()as tmp:
            p=Path(tmp)/'data.db';security=StorageSecurity(p,key_root=Path(tmp)/'keys');db=security.connect()
            db.execute('PRAGMA journal_mode=WAL');db.execute('CREATE TABLE secrets(value TEXT)');db.execute('INSERT INTO secrets VALUES(?)',('private-financial-record-123',));db.commit()
            for file in [p,Path(str(p)+'-wal')]:self.assertNotIn(b'private-financial-record-123',file.read_bytes())
            db.close();self.assertEqual(security.check()['check'],'passed')
            with self.assertRaises(plain_sqlite.DatabaseError):
                c=plain_sqlite.connect(p)
                try:c.execute('SELECT * FROM secrets').fetchall()
                finally:c.close()
            corrupted=Path(tmp)/'corrupt.db';shutil.copyfile(p,corrupted)
            with corrupted.open('r+b')as f:f.seek(4300);v=f.read(1);f.seek(4300);f.write(bytes([v[0]^1]))
            with self.assertRaises(Exception):security.check(corrupted)
            self.assertEqual(security.check()['check'],'passed')

    def test_plaintext_migration_backup_hashes_and_missing_key_fail_closed(self):
        with tempfile.TemporaryDirectory()as tmp:
            p=Path(tmp)/'legacy.db';db=plain_sqlite.connect(p);db.execute('CREATE TABLE data(value TEXT)');db.execute('INSERT INTO data VALUES(?)',('important-record',));db.execute('PRAGMA user_version=9');db.commit();db.close()
            with self.assertRaises(RuntimeError):StorageSecurity(p,key_root=Path(tmp)/'keys')
            result=migrate(p,key_root=Path(tmp)/'keys');self.assertEqual(result['tables']['data']['rows'],1)
            security=StorageSecurity(p,key_root=Path(tmp)/'keys');db=security.connect()
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],9);self.assertEqual(db.execute('SELECT value FROM data').fetchone()[0],'important-record');db.close()
            self.assertEqual(security.check(result['encryptedBackup'])['check'],'passed')
            before=hashlib.sha256(p.read_bytes()).hexdigest();key=security.key_root/(security.key_id+'.key');raw=key.read_bytes()
            key.write_bytes(b'x'*32)
            with self.assertRaises(Exception):StorageSecurity(p,key_root=security.key_root).connect()
            key.unlink()
            with self.assertRaises(RuntimeError):StorageSecurity(p,key_root=security.key_root)
            self.assertEqual(before,hashlib.sha256(p.read_bytes()).hexdigest());key.write_bytes(raw)

    def test_password_hash_salts_strength_legacy_compatibility(self):
        a=password_hash('TestPassword123');b=password_hash('TestPassword123');self.assertNotEqual(a,b)
        self.assertTrue(a.startswith('pbkdf2_sha256$600000$'));self.assertTrue(password_matches('TestPassword123',a));self.assertFalse(password_matches('wrong',a))
        old='salt:'+hashlib.pbkdf2_hmac('sha256',b'TestPassword123',b'salt',210000).hex()
        self.assertTrue(password_matches('TestPassword123',old));self.assertFalse(password_matches('wrong',old))

class SecurityAPITests(unittest.TestCase):
    setUp=helpers.PotentialAPITests.setUp
    tearDown=helpers.PotentialAPITests.tearDown
    request=helpers.PotentialAPITests.request
    user=helpers.PotentialAPITests.user

    def test_drafts_tenant_isolation_encryption_and_delete(self):
        key='quantlab-note:alice:project:item';secret='private-research-draft-123'
        self.assertEqual(self.request('/api/security/drafts','POST',dict(key=key,value=secret),self.a)[0],200)
        self.assertEqual(self.request('/api/security/drafts',user=self.a)[1]['drafts'][key],secret)
        self.assertEqual(self.request('/api/security/drafts',user=self.b)[1]['drafts'],{})
        self.assertEqual(self.request('/api/security/drafts')[0],401)
        self.assertNotIn(secret.encode(),Path(self.server.store.path).read_bytes())
        self.assertEqual(self.request('/api/security/drafts','POST',dict(key=key,value=None),self.a)[0],200)
        self.assertEqual(self.request('/api/security/drafts',user=self.a)[1]['drafts'],{})

    def test_encrypted_export_recovery_and_authorization(self):
        secret='private-account-export-123';code,value=self.request('/api/security/export','POST',dict(name='account.json',content=secret),self.a);self.assertEqual(code,200)
        raw=base64.b64decode(value['payload']);self.assertNotIn(secret.encode(),raw);self.assertNotEqual(raw[:16],b'SQLite format 3\x00')
        with tempfile.TemporaryDirectory()as tmp:
            p=Path(tmp)/'export.db';p.write_bytes(raw);db=self.server.store.security.connect(p)
            row=db.execute('SELECT * FROM protected_payload').fetchone();self.assertEqual(row['data'],secret.encode());self.assertEqual(row['sha256'],hashlib.sha256(secret.encode()).hexdigest());db.close()
        self.assertEqual(self.request('/api/security/export','POST',dict(name='x',content=secret))[0],401)
        self.assertTrue(self.request('/api/security/status',user=self.a)[1]['storageEncrypted'])

    def test_successful_login_upgrades_legacy_hash_without_password_change(self):
        password='StrongPassword123'
        old='legacy:'+hashlib.pbkdf2_hmac('sha256',password.encode(),b'legacy',210000).hex()
        with self.server.store.db()as db:db.execute("UPDATE users SET password_hash=? WHERE username='alice'",(old,))
        self.assertEqual(self.request('/api/auth/login','POST',dict(username='alice',password=password))[0],200)
        with self.server.store.db()as db:self.assertTrue(db.execute("SELECT password_hash FROM users WHERE username='alice'").fetchone()[0].startswith('pbkdf2_sha256$600000$'))

if __name__=='__main__':unittest.main()
