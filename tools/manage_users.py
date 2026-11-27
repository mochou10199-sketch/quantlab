#!/usr/bin/env python3
"""Local workspace user administration CLI (list accounts & interactively reset passwords).

Requires read/write access to the encrypted SQLCipher database and its external key under
~/.local/share/quantlab/keys/. Never prints password hashes, session tokens, or keys.
"""
import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'app'))

import server  # noqa: E402


def list_users(db_path):
    store = server.Store(db_path)
    with store.db() as db:
        users = db.execute('SELECT id, username, tenant_id, created_at FROM users ORDER BY created_at').fetchall()
        if not users:
            print('当前数据库暂无注册用户。')
            return
        print(f"{'用户名':<20} {'工作区':<22} {'数据集数':<8} {'模拟账户数':<10} {'创建时间'}")
        print('-' * 86)
        for u in users:
            t = u['tenant_id']
            ds_cnt = db.execute('SELECT count(*) FROM datasets WHERE tenant_id=?', (t,)).fetchone()[0]
            ac_cnt = db.execute('SELECT count(*) FROM paper_accounts WHERE tenant_id=?', (t,)).fetchone()[0]
            print(f"{u['username']:<20} {t[:20]:<22} {ds_cnt:<8} {ac_cnt:<10} {u['created_at'][:19]}")


def reset_password(db_path, username):
    store = server.Store(db_path)
    with store.db() as db:
        row = db.execute('SELECT id, username FROM users WHERE username=?', (username,)).fetchone()
        if not row:
            print(f'错误：用户 "{username}" 不存在。可运行 --list 查看现有用户名。', file=sys.stderr)
            sys.exit(1)

    pw1 = getpass.getpass(f'请输入 "{username}" 的新密码（10–128 位，输入不回显）: ')
    if not (10 <= len(pw1) <= 128):
        print('错误：密码长度须在 10 到 128 位之间。', file=sys.stderr)
        sys.exit(1)
    pw2 = getpass.getpass('请再次输入新密码确认: ')
    if pw1 != pw2:
        print('错误：两次输入的密码不一致。', file=sys.stderr)
        sys.exit(1)

    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE users SET password_hash=? WHERE id=?', (server.password_hash(pw1), row['id']))
        db.execute('DELETE FROM sessions WHERE user_id=?', (row['id'],))
    print(f'用户 "{username}" 密码已重置（PBKDF2-HMAC-SHA256），旧登录会话已清理。')


def main():
    parser = argparse.ArgumentParser(description='QuantLab 本地账户与密码管理工具')
    parser.add_argument('--db', default=str(ROOT / 'runtime' / 'quant.db'), help='加密数据库路径')
    parser.add_argument('--list', action='store_true', help='列出本机所有注册账户与工作区统计')
    parser.add_argument('--reset-password', metavar='USERNAME', help='交互式重置指定用户的登录密码')
    args = parser.parse_args()

    if args.list:
        list_users(args.db)
    elif args.reset_password:
        reset_password(args.db, args.reset_password)
    else:
        parser.print_help()


if __name__ == '__main__':
    main()
