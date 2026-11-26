"""Fail-closed SQLCipher storage. Keys are outside the project and never sent to browsers."""
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'.vendor'))
try:
    from sqlcipher3 import dbapi2 as sqlite3
except ImportError:
    raise RuntimeError('缺少 SQLCipher 依赖；请按 SECURITY.md 安装，不允许回退明文存储。')from None

KEY_ROOT=Path(os.environ.get('QUANTLAB_KEY_DIR',str(Path.home()/'.local/share/quantlab/keys')))
# Serialize native open/close lifecycle operations, not SQL transactions. The
# macOS binding can otherwise invert its file-descriptor mutex with Python's GIL.
LIFECYCLE_LOCK=threading.RLock()

class CipherConnection(sqlite3.Connection):
    def close(self):
        with LIFECYCLE_LOCK:return super().close()

def private_write(path,raw):
    path=Path(path);fd=os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb')as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())

class StorageSecurity:
    def __init__(self,path,create=True,key_root=None):
        self.path=Path(path);self.config=Path(str(path)+'.security.json');self.key_root=Path(key_root)if key_root else KEY_ROOT
        if self.config.exists():
            value=json.loads(self.config.read_text())
            if value.get('format')!='QuantLab-SQLCipher-4' or not re.fullmatch(r'[0-9a-f]{32}',value.get('keyId','')):raise RuntimeError('加密存储配置无效')
            self.key_id=value['keyId']
        else:
            if self.path.exists() and self.path.stat().st_size:raise RuntimeError('数据库尚未迁移或加密配置丢失；禁止明文回退或重新生成密钥。')
            if not create:raise RuntimeError('缺少加密配置')
            self.key_root.mkdir(parents=True,exist_ok=True,mode=0o700);os.chmod(self.key_root,0o700)
            self.key_id=secrets.token_hex(16)
            private_write(self.key_root/(self.key_id+'.key'),secrets.token_bytes(32))
            private_write(self.config,json.dumps(dict(format='QuantLab-SQLCipher-4',keyId=self.key_id)).encode())
        key_file=self.key_root/(self.key_id+'.key')
        try:self._key=key_file.read_bytes()
        except FileNotFoundError:raise RuntimeError('数据库密钥缺失，请恢复独立保管的密钥；系统不会重建密钥或清空数据库。')from None
        if len(self._key)!=32:raise RuntimeError('数据库密钥格式无效')
        os.chmod(key_file,0o600);os.chmod(self.config,0o600)

    def connect(self,path=None,timeout=15):
        with LIFECYCLE_LOCK:
            return self._connect(path,timeout)

    def _connect(self,path,timeout):
        db=sqlite3.connect(str(path or self.path),timeout=timeout,factory=CipherConnection)
        try:
            os.chmod(path or self.path,0o600)
            db.execute('PRAGMA key = "x\'%s\'"'%self._key.hex())
            if not db.execute('PRAGMA cipher_version').fetchone():raise RuntimeError('SQLCipher 未启用')
            db.execute('PRAGMA cipher_memory_security=ON')
            db.execute('PRAGMA temp_store=MEMORY')
            db.execute('SELECT count(*) FROM sqlite_master').fetchone()
            db.row_factory=sqlite3.Row
            return db
        except BaseException:db.close();raise

    def check(self,path=None):
        db=self.connect(path)
        try:
            if db.execute('PRAGMA cipher_integrity_check').fetchall():raise RuntimeError('数据库页 HMAC 完整性校验失败')
            if [r[0]for r in db.execute('PRAGMA integrity_check')]!=['ok']:raise RuntimeError('数据库结构完整性校验失败')
            return dict(encrypted=True,algorithm='AES-256-CBC',integrity='HMAC-SHA512 per page',cipherVersion=db.execute('PRAGMA cipher_version').fetchone()[0],check='passed')
        finally:db.close()

    def export(self,raw,name):
        with tempfile.TemporaryDirectory(prefix='quantlab-encrypted-export-')as directory:
            target=Path(directory)/'export.db';db=self.connect(target)
            try:
                db.execute('CREATE TABLE protected_payload(name TEXT,data BLOB,sha256 TEXT)')
                db.execute('INSERT INTO protected_payload VALUES(?,?,?)',(name,raw,hashlib.sha256(raw).hexdigest()));db.commit()
            finally:db.close()
            return dict(format='QuantLab-Encrypted-Export-1',keyId=self.key_id,payload=base64.b64encode(target.read_bytes()).decode())

def logical_hashes(db):
    result={}
    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        name=row[0];digest=hashlib.sha256();count=0;quoted='"'+name.replace('"','""')+'"'
        for values in db.execute('SELECT * FROM '+quoted+' ORDER BY rowid'):
            encoded=json.dumps(list(values),ensure_ascii=False,separators=(',',':'),default=lambda b:dict(blob=base64.b64encode(b).decode())).encode()
            digest.update(len(encoded).to_bytes(8,'big'));digest.update(encoded);count+=1
        result[name]=dict(rows=count,sha256=digest.hexdigest())
    return result

def migrate(path,key_root=None):
    path=Path(path)
    with path.open('rb')as source:header=source.read(16)
    if header!=b'SQLite format 3\x00':
        security=StorageSecurity(path,create=False,key_root=key_root);return dict(path=str(path),alreadyEncrypted=True,**security.check())
    config=Path(str(path)+'.security.json')
    if config.exists():raise RuntimeError('明文数据库已有加密配置，需检查上次迁移结果，禁止覆盖')
    target=Path(str(path)+'.encrypting');backup=Path(str(path)+'.pre-encryption.enc.db')
    if target.exists()or backup.exists():raise RuntimeError('迁移临时文件或备份已存在，禁止覆盖')
    security=StorageSecurity(target,key_root=key_root)
    source=sqlite3.connect(str(path),timeout=15)
    try:
        source.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        version=source.execute('PRAGMA user_version').fetchone()[0];before=logical_hashes(source)
        source.execute('ATTACH DATABASE ? AS encrypted KEY ?',(str(target),"x'%s'"%security._key.hex()))
        source.execute("SELECT sqlcipher_export('encrypted')").fetchone()
        source.execute('PRAGMA encrypted.user_version=%d'%version);source.commit();source.execute('DETACH DATABASE encrypted')
    finally:source.close()
    security.check(target);db=security.connect(target)
    try:after=logical_hashes(db)
    finally:db.close()
    if before!=after:raise RuntimeError('迁移前后数据哈希不一致，保留原数据库')
    # The recoverable backup is encrypted; no new plaintext backup is produced.
    import shutil
    shutil.copyfile(target,backup);os.chmod(backup,0o600)
    private_write(Path(str(backup)+'.security.json'),security.config.read_bytes())
    os.replace(security.config,config)
    os.replace(target,path);os.chmod(path,0o600)
    for suffix in ('-wal','-shm'):
        sidecar=Path(str(path)+suffix)
        if sidecar.exists():sidecar.unlink()
    return dict(path=str(path),tables=before,encryptedBackup=str(backup),**security.check(path))
