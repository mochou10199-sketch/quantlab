#!/usr/bin/env python3
"""Offline encryption migration, verification and explicit encrypted-export recovery."""
import argparse
import base64
import fcntl
import hashlib
import json
import tempfile
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from storage_security import StorageSecurity,migrate,private_write

def protect_archive_files(root):
    root=Path(root);target=root/'protected-files.enc.db'
    files=[p for p in root.rglob('*')if p.is_file()and p.suffix.lower()in('.jpg','.jpeg','.png','.csv','.json','.txt','.log')and not p.name.endswith('.security.json')]
    if not files:return {'protectedFiles':0}
    security=StorageSecurity(target);db=security.connect()
    try:
        db.execute('CREATE TABLE IF NOT EXISTS archived_files(path TEXT PRIMARY KEY,data BLOB,sha256 TEXT)')
        for path in files:
            raw=path.read_bytes();name=str(path.relative_to(root));digest=hashlib.sha256(raw).hexdigest()
            db.execute('INSERT INTO archived_files VALUES(?,?,?)',(name,raw,digest))
        db.commit();security.check()
        for path in files:
            row=db.execute('SELECT data,sha256 FROM archived_files WHERE path=?',(str(path.relative_to(root)),)).fetchone()
            if hashlib.sha256(row['data']).hexdigest()!=row['sha256']or row['data']!=path.read_bytes():raise RuntimeError('归档文件加密后校验失败')
        for path in files:path.unlink()
    finally:db.close()
    return {'protectedFiles':len(files),'vault':str(target)}

def decrypt_export(path,output):
    value=json.loads(Path(path).read_text())
    if value.get('format')!='QuantLab-Encrypted-Export-1':raise ValueError('不是加密导出包')
    with tempfile.TemporaryDirectory(prefix='quantlab-export-recovery-')as directory:
        dbpath=Path(directory)/'export.db';private_write(dbpath,base64.b64decode(value['payload'],validate=True))
        private_write(Path(str(dbpath)+'.security.json'),json.dumps(dict(format='QuantLab-SQLCipher-4',keyId=value['keyId'])).encode())
        security=StorageSecurity(dbpath,create=False);security.check();db=security.connect()
        try:row=db.execute('SELECT data,sha256 FROM protected_payload').fetchone()
        finally:db.close()
        if not row or hashlib.sha256(row['data']).hexdigest()!=row['sha256']:raise ValueError('导出包内容哈希校验失败')
        private_write(Path(output),row['data'])

def restore_archive(path,output):
    security=StorageSecurity(path,create=False);security.check();db=security.connect()
    try:rows=db.execute('SELECT path,data,sha256 FROM archived_files').fetchall()
    finally:db.close()
    for row in rows:
        relative=Path(row['path'])
        if relative.is_absolute()or '..'in relative.parts or hashlib.sha256(row['data']).hexdigest()!=row['sha256']:raise ValueError('归档路径或哈希非法')
    root=Path(output);root.mkdir(mode=0o700,parents=True,exist_ok=False)
    for row in rows:
        target=root/row['path'];target.parent.mkdir(mode=0o700,parents=True,exist_ok=True);private_write(target,row['data'])

def restore_database(path,output):
    security=StorageSecurity(path,create=False);security.check()
    private_write(Path(output),Path(path).read_bytes())
    private_write(Path(str(output)+'.security.json'),security.config.read_bytes())
    StorageSecurity(output,create=False).check()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--migrate');parser.add_argument('--check');parser.add_argument('--archive-files');parser.add_argument('--decrypt-export');parser.add_argument('--restore-archive');parser.add_argument('--restore-database');parser.add_argument('--output')
    args=parser.parse_args()
    if args.migrate:
        with open(args.migrate+'.lock','a')as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            print(json.dumps(migrate(args.migrate),ensure_ascii=False))
    elif args.check:print(json.dumps(StorageSecurity(args.check,create=False).check()))
    elif args.archive_files:print(json.dumps(protect_archive_files(args.archive_files)))
    elif args.decrypt_export and args.output:decrypt_export(args.decrypt_export,args.output);print('已按显式请求恢复明文文件；输出权限 0600。')
    elif args.restore_archive and args.output:restore_archive(args.restore_archive,args.output);print('已按显式请求恢复归档文件；目录权限 0700，文件权限 0600。')
    elif args.restore_database and args.output:restore_database(args.restore_database,args.output);print('已恢复加密数据库副本，未覆盖现有数据库。')
    else:parser.error('请选择迁移、校验、归档保护或解密导出操作')
