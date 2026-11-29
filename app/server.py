#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import secrets
from storage_security import sqlite3, StorageSecurity
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from performance import Latencies
from paper_events import PaperEvents
from paper_equity import observe

from generator import PROMPT_VERSION, generate
from quant import backtest, number, parse_csv
from potential import date_time
from ai_client import AIClient, AIUnavailable
import trading_rules as trading

ROOT = Path(__file__).resolve().parent

def uid(prefix):
    return prefix + '_' + uuid.uuid4().hex

def now():
    return datetime.now(timezone.utc).isoformat()

class APIError(Exception):
    def __init__(self, status, message, path=None, retry=False):
        self.status, self.message, self.path, self.retry = status, message, path, retry

class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.security=StorageSecurity(path)
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            for migration in sorted((ROOT / 'migrations').glob('*.sql')):
                if int(migration.name.split('_')[0]) > db.execute('PRAGMA user_version').fetchone()[0]:
                    db.executescript(migration.read_text())
        os.chmod(self.path, 0o600)
        self.limits = defaultdict(deque)
        self.limit_lock = threading.Lock()

    @contextmanager
    def db(self):
        db = self.security.connect(timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def throttle(self, key, count=120, period=60):
        with self.limit_lock:
            q = self.limits[key]
            current = time.time()
            while q and q[0] < current - period:
                q.popleft()
            if len(q) >= count:
                raise APIError(429, '请求过于频繁，请稍后重试', retry=True)
            q.append(current)

    def audit(self, db, project, event, actor=None, detail=None):
        db.execute('INSERT INTO audit_events VALUES (?,?,?,?,?,?)',
            (uid('evt'), project, event, actor, now(), json.dumps(detail or {}, ensure_ascii=False)))

    def transition(self, db, project, event, actor=None):
        transitions = {('draft', 'submit'): 'queued', ('queued', 'worker_started'): 'running',
            ('running', 'quality_gate_passed'): 'waiting_confirmation', ('running', 'model_error'): 'failed',
            ('waiting_confirmation', 'confirm'): 'succeeded'}
        row = db.execute('SELECT status FROM projects WHERE id=?', (project,)).fetchone()
        target = transitions.get((row['status'], event))
        if not target:
            raise APIError(409, '当前状态不允许此操作')
        if event == 'confirm':
            if db.execute("SELECT count(*) FROM checklist_items WHERE project_id=? AND status!='confirmed'", (project,)).fetchone()[0] or not db.execute('SELECT 1 FROM checklist_items WHERE project_id=?', (project,)).fetchone():
                raise APIError(409, '必须逐项确认全部问题、假设和范围外事项；暂缓项仍阻止完成评审')
        db.execute('UPDATE projects SET status=?,updated_at=? WHERE id=?', (target, now(), project))
        self.audit(db, project, 'status_changed', actor, {'from': row['status'], 'to': target, 'event': event})

    def project(self, db, project, user):
        row = db.execute('SELECT * FROM projects WHERE id=? AND tenant_id=?', (project, user['tenant_id'])).fetchone()
        if not row:
            raise APIError(404, '资源不存在')
        return row

    def process_one(self, generator=generate):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM projects WHERE status IN ('queued','running') ORDER BY created_at LIMIT 1").fetchone()
            if not row:
                return False
            project = row['id']
            if row['status'] == 'queued':
                self.transition(db, project, 'worker_started')
        try:
            from generator import validate_output
            items = validate_output({'items': generator(row['idea'], row['generator'])})
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                for item in items:
                    db.execute('INSERT INTO checklist_items (id,project_id,direction,kind,title,reason,status,source_scenario_id) VALUES (?,?,?,?,?,?,?,?)',
                        (uid('item'), project, item['direction'], item['kind'], item['title'], item['reason'], 'pending', item['sourceScenarioId']))
                version = uid('ver')
                db.execute('INSERT INTO project_versions VALUES (?,?,?,?)', (version, project, row['source_version'], now()))
                db.execute('UPDATE projects SET current_version_id=? WHERE id=?', (version, project))
                self.transition(db, project, 'quality_gate_passed')
        except Exception:
            # Never store provider error bodies, prompts, tokens or unvalidated output in audit logs.
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('UPDATE projects SET error=? WHERE id=?', ('清单生成失败，输入已保留；请检查模型配置或创建模板评审副本。', project))
                self.transition(db, project, 'model_error')
        return True


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return 'pbkdf2_sha256$600000$'+salt+'$'+hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),600000).hex()

def password_matches(password,stored):
    try:
        if stored.startswith('pbkdf2_sha256$'):
            algorithm,rounds,salt,digest=stored.split('$')
            if int(rounds)!=600000:return False
            expected=hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),int(rounds)).hex()
        else:
            salt,digest=stored.split(':');expected=hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),210000).hex()
        return hmac.compare_digest(expected,digest)
    except (ValueError,TypeError):return False


def public_project(row):
    return dict(projectId=row['id'], idea=row['idea'], status=row['status'], currentVersionId=row['current_version_id'],
        sourceVersion=row['source_version'], promptVersion=row['prompt_version'], generator=row['generator'], error=row['error'], createdAt=row['created_at'], updatedAt=row['updated_at'])


def checklist_item(row):
    return dict(id=row['id'], direction=row['direction'], kind=row['kind'], title=row['title'], reason=row['reason'], status=row['status'],
        sourceScenarioId=row['source_scenario_id'], note=row['note'], revision=row['revision'])

class Handler(BaseHTTPRequestHandler):
    server_version = 'QuantLab/1.0'

    def log_message(self, fmt, *args):
        # Access logs intentionally exclude paths, usernames, ideas, query strings and cookies.
        pass

    def response(self, status, value, cookie=None, content_type='application/json; charset=utf-8'):
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode() if content_type.startswith('application/json') else value
        if status < 400 and getattr(self, 'active_db', None):
            self.active_db.commit()
        elapsed_ms = (time.perf_counter_ns() - self.request_started_ns) / 1000000
        tenant = getattr(self, 'metric_tenant', None)
        path = urlparse(self.path).path
        if tenant and path.startswith('/api/paper/'):
            operation = 'order' if path == '/api/paper/orders' else 'autopilot_control' if path.endswith('/autopilot') else 'account'
            self.server.timings.record(tenant, self.command + ' ' + operation, status, elapsed_ms)
            if status < 400 and path == '/api/paper/orders' and self.command == 'POST':
                self.server.paper_events.publish(tenant,self.request_body['accountId'])
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        if tenant:
            self.send_header('X-Workspace-Id', tenant)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.send_header('X-Request-Id', self.request_id)
        self.send_header('Server-Timing', 'local;dur=%.3f' % elapsed_ms)
        if cookie:
            self.send_header('Set-Cookie', cookie)
        if status == 429:
            self.send_header('Retry-After', '60')
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0 or length > 4000000:
                raise APIError(413, '请求内容为空或超过 4 MB 限制')
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, json.JSONDecodeError):
            raise APIError(400, '请求必须是合法 JSON 对象') from None

    def auth(self, db):
        try:
            cookie = SimpleCookie(self.headers.get('Cookie', ''))
            token = cookie['quant_session'].value
        except (KeyError, Exception):
            raise APIError(401, '请先登录') from None
        digest = hashlib.sha256(token.encode()).hexdigest()
        user = db.execute('SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id WHERE token_hash=? AND expires_at>?', (digest, time.time())).fetchone()
        if not user:
            raise APIError(401, '登录已过期，请重新登录')
        if self.command != 'GET' and not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), user['csrf']):
            raise APIError(403, '请求校验失败，请刷新页面')
        # Quote-triggered paper updates read account and control together, up to
        # two requests per second. Keep their read budget separate from writes.
        path=urlparse(self.path).path
        if self.command=='GET'and(path=='/api/paper/accounts'or path.startswith('/api/paper/accounts/')):
            self.server.store.throttle('paper-read:'+user['id'],300)
        else:self.server.store.throttle(user['id'])
        self.metric_tenant = user['tenant_id']
        return user, digest

    def handle_request(self):
        self.request_started_ns = time.perf_counter_ns()
        self.metric_tenant = None
        self.request_id = uid('req')
        self.active_db = None
        try:
            # Reject DNS rebinding and browser cross-origin mutations on the local service.
            host = self.headers.get('Host', '')
            allowed = {'localhost:' + str(self.server.server_port), '127.0.0.1:' + str(self.server.server_port)}
            if host not in allowed:
                raise APIError(403, '仅允许通过本机地址访问')
            origin = self.headers.get('Origin')
            if self.command != 'GET' and origin and origin not in {'http://' + h for h in allowed}:
                raise APIError(403, '拒绝跨域请求')
            self.dispatch()
        except APIError as exc:
            self.response(exc.status, {'error': {'message': exc.message, 'fields': [{'path': exc.path, 'message': exc.message}] if exc.path else [], 'retryable': exc.retry}, 'requestId': self.request_id})
        except (ValueError, TypeError, KeyError) as exc:
            self.response(400, {'error': {'message': str(exc), 'retryable': False}, 'requestId': self.request_id})
        except Exception:
            self.response(500, {'error': {'message': '服务处理失败，请重试', 'retryable': True}, 'requestId': self.request_id})

    do_GET = handle_request
    do_POST = handle_request
    do_PATCH = handle_request

    def dispatch(self):
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)
        store = self.server.store
        body = self.read_json() if self.command != 'GET' else {}
        self.request_body = body
        if path == '/api/health' and self.command == 'GET':
            return self.response(200, {'status': 'ok', 'mode': 'local_research', 'modelConfigured': bool(os.environ.get('MODEL_GATEWAY_URL'))})
        stream=re.fullmatch(r'/api/(paper|futures)/accounts/([^/]+)/events',path)
        if stream and self.command=='GET':
            tbl = 'paper_accounts' if stream[1] == 'paper' else 'futures_accounts'
            with store.db()as db:
                user,_=self.auth(db)
                if not db.execute(f'SELECT 1 FROM {tbl} WHERE id=? AND tenant_id=?',(stream[2],user['tenant_id'])).fetchone():raise APIError(404,'账户不存在')
            return self.server.paper_events.stream(self,user['tenant_id'],stream[2],self.server.stop_worker)
        if not path.startswith('/api/') and self.command == 'GET':
            assets = {'/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/paper-terminal.js': ('paper-terminal.js', 'text/javascript; charset=utf-8'), '/potential.js': ('potential.js', 'text/javascript; charset=utf-8'), '/ai.js': ('ai.js', 'text/javascript; charset=utf-8'), '/live.js': ('live.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if path=='/protected-storage.js':assets[path]=('protected-storage.js','text/javascript; charset=utf-8')
            name, kind = assets.get(path, ('index.html', 'text/html; charset=utf-8'))
            return self.response(200, (ROOT / 'static' / name).read_bytes(), content_type=kind)
        with store.db() as db:
            self.active_db = db
            if path in ('/api/auth/register', '/api/auth/login') and self.command == 'POST':
                store.throttle('auth:' + self.client_address[0], 15, 60)
                username, password = body.get('username', ''), body.get('password', '')
                if not isinstance(username, str) or not re.fullmatch(r'[a-zA-Z0-9_\-]{3,40}', username):
                    raise APIError(400, '用户名需为 3–40 位字母、数字、下划线或短横线', 'username')
                minimum_password_length = 10 if path.endswith('register') else 1
                if not isinstance(password, str) or not minimum_password_length <= len(password) <= 128:
                    raise APIError(400, '注册密码需为 10–128 位' if path.endswith('register') else '请输入有效密码', 'password')
                if path.endswith('register'):
                    user_id = uid('usr')
                    try:
                        db.execute('INSERT INTO users VALUES (?,?,?,?,?)', (user_id, username, password_hash(password), uid('tenant'), now()))
                    except sqlite3.IntegrityError:
                        raise APIError(409, '此用户名已使用') from None
                else:
                    row = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
                    stored = row['password_hash'] if row else password_hash('constant-fallback', 'constant-salt')
                    if not password_matches(password,stored) or not row:
                        raise APIError(401, '用户名或密码错误')
                    user_id = row['id']
                    if not stored.startswith('pbkdf2_sha256$600000$'):
                        db.execute('UPDATE users SET password_hash=? WHERE id=?',(password_hash(password),user_id))
                token, csrf = secrets.token_urlsafe(40), secrets.token_urlsafe(32)
                db.execute('DELETE FROM sessions WHERE expires_at<?', (time.time(),))
                db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), user_id, csrf, time.time() + 43200))
                tenant_id=db.execute('SELECT tenant_id FROM users WHERE id=?',(user_id,)).fetchone()[0]
                return self.response(200, {'username': username, 'csrfToken': csrf, 'workspaceId': tenant_id}, cookie='quant_session=' + token + '; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200')
            user, session_digest = self.auth(db)
            tenant = user['tenant_id']
            expected_workspace=self.headers.get('X-Workspace-Id')
            if expected_workspace and expected_workspace!=tenant:
                raise APIError(409,'登录用户已切换，请重新登录当前工作区')
            if path=='/api/security/status'and self.command=='GET':
                return self.response(200,dict(storageEncrypted=True,storageAlgorithm='SQLCipher AES-256-CBC',integrity='Per-page HMAC-SHA512',passwordHash='PBKDF2-HMAC-SHA256',passwordIterations=600000,keysOutsideProject=True,encryptedDownloads=True,draftsEncryptedAtRest=True))
            if path=='/api/security/drafts':
                if self.command=='GET':return self.response(200,{'drafts':{r['key']:r['value']for r in db.execute('SELECT key,value FROM protected_drafts WHERE tenant_id=?',(tenant,))}})
                if self.command=='POST':
                    key,value=body.get('key'),body.get('value')
                    if not isinstance(key,str)or not 1<=len(key)<=250 or value is not None and(not isinstance(value,str)or len(value.encode())>65536):raise APIError(400,'草稿键或内容超出限制')
                    if value is None:db.execute('DELETE FROM protected_drafts WHERE tenant_id=? AND key=?',(tenant,key))
                    else:
                        total=db.execute('SELECT coalesce(sum(length(cast(value AS BLOB))),0),count(*) FROM protected_drafts WHERE tenant_id=? AND key<>?',(tenant,key)).fetchone()
                        if total[0]+len(value.encode())>1048576 or total[1]>=500:raise APIError(413,'草稿存储已达到上限')
                        db.execute('INSERT INTO protected_drafts VALUES(?,?,?,?) ON CONFLICT(tenant_id,key)DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',(tenant,key,value,now()))
                    return self.response(200,{'ok':True})
            if path=='/api/security/export'and self.command=='POST':
                store.throttle('encrypted-export:'+user['id'],15)
                name,content=body.get('name'),body.get('content')
                if not isinstance(name,str)or not 1<=len(name)<=200 or not isinstance(content,str)or len(content.encode())>3000000:raise APIError(400,'导出内容或名称无效')
                return self.response(200,store.security.export(content.encode(),name))
            if path == '/api/auth/me' and self.command == 'GET':
                return self.response(200, {'username': user['username'], 'csrfToken': user['csrf'], 'workspaceId': tenant})
            if path == '/api/auth/logout' and self.command == 'POST':
                db.execute('DELETE FROM sessions WHERE token_hash=?', (session_digest,))
                return self.response(200, {'ok': True}, cookie='quant_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
            if path == '/api/projects':
                if self.command == 'GET':
                    return self.response(200, {'projects': [public_project(r) for r in db.execute('SELECT * FROM projects WHERE tenant_id=? ORDER BY updated_at DESC', (tenant,))]})
                if self.command == 'POST':
                    store.throttle('create:' + user['id'], 10)
                    for name, maximum in [('idea', 10000), ('idempotencyKey', 128), ('sourceVersion', 30)]:
                        value = body.get(name)
                        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
                            raise APIError(400, name + ' 缺失或长度不合法', name)
                    if not re.fullmatch(r'\d+\.\d+\.\d+', body['sourceVersion']):
                        raise APIError(400, '版本格式需为 x.y.z', 'sourceVersion')
                    if body.get('direction', 'all') not in ('all', 'strategy', 'execution', 'data'):
                        raise APIError(400, '方向非法', 'direction')
                    mode = body.get('generator', 'template')
                    if mode not in ('template', 'gateway') or (mode == 'gateway' and not os.environ.get('MODEL_GATEWAY_URL')):
                        raise APIError(400, '模型网关尚未配置', 'generator')
                    db.execute('BEGIN IMMEDIATE')
                    existing = db.execute('SELECT * FROM projects WHERE tenant_id=? AND user_id=? AND idempotency_key=?', (tenant, user['id'], body['idempotencyKey'])).fetchone()
                    if existing:
                        if (existing['idea'], existing['source_version'], existing['generator']) != (body['idea'], body['sourceVersion'], mode):
                            raise APIError(409, '幂等键已用于不同请求')
                        return self.response(202, {'projectId': existing['id'], 'status': existing['status'], 'requestId': self.request_id, 'reused': True})
                    project = uid('prj')
                    db.execute('INSERT INTO projects (id,tenant_id,user_id,idea,source_version,idempotency_key,status,prompt_version,generator,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (project, tenant, user['id'], body['idea'], body['sourceVersion'], body['idempotencyKey'], 'draft', PROMPT_VERSION, mode, now(), now()))
                    store.audit(db, project, 'project_created', user['id'])
                    store.transition(db, project, 'submit', user['id'])
                    db.commit()
                    return self.response(202, {'projectId': project, 'status': 'queued', 'requestId': self.request_id})
            match = re.fullmatch(r'/api/projects/([^/]+)(?:/(checklist|confirm|audit|export))?', path)
            if match:
                project, action = match.groups()
                row = store.project(db, project, user)
                if self.command == 'POST' and action == 'confirm':
                    db.execute('BEGIN IMMEDIATE')
                    store.transition(db, project, 'confirm', user['id'])
                    return self.response(200, {'status': 'succeeded'})
                if self.command == 'GET':
                    if action == 'audit':
                        return self.response(200, {'events': [dict(r) for r in db.execute('SELECT * FROM audit_events WHERE project_id=? ORDER BY occurred_at', (project,))]})
                    items = [checklist_item(r) for r in db.execute('SELECT * FROM checklist_items WHERE project_id=? ORDER BY rowid', (project,))]
                    if action == 'checklist':
                        direction = query.get('direction', ['all'])[0]
                        if direction not in ('all', 'strategy', 'execution', 'data'):
                            raise APIError(400, '方向非法', 'direction')
                        if direction != 'all':
                            items = [x for x in items if x['direction'] == direction]
                        result = {'projectId': project, 'items': [x for x in items if x['kind'] != 'out_of_scope']}
                        if query.get('includeOutOfScope', ['true'])[0] not in ('true', 'false'):
                            raise APIError(400, '布尔值必须为 true/false', 'includeOutOfScope')
                        if query.get('includeOutOfScope', ['true'])[0] == 'true':
                            result['outOfScopeItems'] = [x for x in items if x['kind'] == 'out_of_scope']
                        return self.response(200, result)
                    if action == 'export':
                        return self.response(200, {'project': public_project(row), 'items': items, 'exportedAt': now()})
                    if action is None:
                        source_version = query.get('sourceVersion', [None])[0]
                        if source_version is not None and not re.fullmatch(r'\d+\.\d+\.\d+', source_version):
                            raise APIError(400, '版本格式需为 x.y.z', 'sourceVersion')
                        if source_version is not None and source_version != row['source_version']:
                            raise APIError(409, '请求版本与项目版本不一致')
                        if query.get('includeChecklist', ['true'])[0] not in ('true', 'false'):
                            raise APIError(400, '布尔值必须为 true/false', 'includeChecklist')
                        result = public_project(row)
                        result['checklistSummary'] = {d: sum(x['direction'] == d for x in items) for d in ('strategy', 'execution', 'data')}
                        result['confirmedCount'] = sum(x['status'] == 'confirmed' for x in items)
                        result['totalCount'] = len(items)
                        return self.response(200, result)
            match = re.fullmatch(r'/api/projects/([^/]+)/checklist/([^/]+)', path)
            if match and self.command == 'PATCH':
                project, item_id = match.groups()
                db.execute('BEGIN IMMEDIATE')
                row = store.project(db, project, user)
                if row['status'] != 'waiting_confirmation':
                    raise APIError(409, '项目当前不可修改')
                status, note = body.get('status'), body.get('note', '')
                if status not in ('pending', 'confirmed', 'deferred') or not isinstance(note, str) or len(note) > 2000:
                    raise APIError(400, '条目状态或评审说明非法')
                if status in ('confirmed', 'deferred') and not note.strip():
                    raise APIError(400, '确认或暂缓前请填写决定和依据', 'note')
                revision = number(body.get('revision'), 'revision', 0, 1e9, True)
                changed = db.execute('UPDATE checklist_items SET status=?,note=?,revision=revision+1 WHERE id=? AND project_id=? AND revision=?', (status, note, item_id, project, revision)).rowcount
                if not changed:
                    raise APIError(409, '条目已更新或不存在，请刷新')
                store.audit(db, project, 'checklist_updated', user['id'], {'itemId': item_id, 'status': status})
                return self.response(200, {'ok': True})
            if '/autopilot' in path and path.startswith('/api/paper/'):
                return self.server.autopilot.api(self,db,user,path,body)
            if path.startswith('/api/paper/accounts/') and any(seg in path for seg in ('/conditional-orders', '/flatten', '/analytics')):
                return self.server.autopilot.pro_api(self, db, user, path, body)
            if path == '/api/command/overview' and self.command == 'GET':
                return self.command_overview(db, user)
            if path.startswith(('/api/alerts/', '/api/risk/', '/api/execution/', '/api/optimize/', '/api/arena/')) or path == '/api/security/backups':
                return self.server.risk_ops.api(self, db, user, path, body)
            if path == '/api/performance' and self.command == 'GET':
                return self.response(200, self.server.timings.summary(user['tenant_id']))
            if path.startswith('/api/live/'):
                return self.server.live.api(self, db, user, path, body)
            if path.startswith('/api/potential/'):
                return self.server.potential.api(self, db, user, path, body)
            if path.startswith('/api/futures/'):
                return self.server.futures.api(self, db, user, path, body)
            if path.startswith('/api/qmt/'):
                return self.server.qmt.api(self, db, user, path, body)
            if path.startswith('/api/ai/'):
                return self.ai_routes(db, user, path, body)
            self.quant_routes(db, user, path, body)

    def command_overview(self, db, user):
        tenant = user['tenant_id']
        # 1. Spot / Paper accounts summary
        spot_accounts = []
        active_autopilots = 0
        for acc in db.execute('SELECT * FROM paper_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,)).fetchall():
            pos_rows = db.execute('SELECT symbol,quantity,cost FROM paper_positions WHERE account_id=? AND quantity>0', (acc['id'],)).fetchall()
            mkt_val = 0.0
            for pr in pos_rows:
                parts = pr['symbol'].split(':', 1)
                q = self.server.live.fresh_quote(db, *parts) if (len(parts) == 2 and getattr(self.server, 'live', None)) else None
                px = float(q['price']) if q and q.get('price') else (pr['cost'] / max(1, pr['quantity']))
                mkt_val += px * pr['quantity']
            ctrl = db.execute('SELECT enabled,status,config FROM paper_autopilot WHERE account_id=?', (acc['id'],)).fetchone()
            en = bool(ctrl and ctrl['enabled'])
            if en:
                active_autopilots += 1
            eq = float(acc['cash']) + mkt_val
            spot_accounts.append({
                'id': acc['id'],
                'name': acc['name'],
                'currency': acc['currency'],
                'equity': round(eq, 2),
                'returnPct': round((eq / max(1.0, float(acc['initial_cash'])) - 1.0) * 100.0, 2),
                'positionsCount': len(pos_rows),
                'autopilotEnabled': en,
                'aiMode': json.loads(ctrl['config']).get('aiMode', 'potential') if ctrl else 'potential',
            })
        open_cond_count = db.execute("SELECT count(*) FROM paper_conditional_orders WHERE tenant_id=? AND status='open'", (tenant,)).fetchone()[0]

        # 2. Futures accounts summary
        futures_accounts = []
        if getattr(self.server, 'futures', None):
            try:
                f_rows = db.execute('SELECT * FROM futures_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,)).fetchall()
                if f_rows:
                    try:
                        live_map = self.server.futures.client.public_market_map(cache_ttl=10.0)
                    except Exception:
                        live_map = {}
                    for fr in f_rows:
                        sn = self.server.futures._account_snapshot(db, fr, live_map=live_map)
                        futures_accounts.append({
                            'id': sn['id'],
                            'name': sn['name'],
                            'mode': sn['mode'],
                            'leverage': sn['leverage'],
                            'equity': sn['equity'],
                            'returnPct': sn['totalReturnPct'],
                            'unrealizedPnl': sn['unrealizedPnl'],
                            'positionsCount': len(sn['positions']),
                            'autopilotEnabled': sn['autopilotEnabled'],
                        })
            except Exception:
                pass
        f_cond_count = db.execute("SELECT count(*) FROM futures_conditional_orders WHERE tenant_id=? AND status='open'", (tenant,)).fetchone()[0]
        qmt_active_count = db.execute('SELECT count(*) FROM qmt_mirror_bindings WHERE tenant_id=? AND enabled=1', (tenant,)).fetchone()[0]

        # 3. Three-market 4-Stage Macro Regime, Hot Sector Mainlines & Full-Market AI Top 3 Leaders
        from auto_trader import compute_market_regime, rank_sector_leaders
        regimes = {}
        top_leaders = {}
        sector_leaders = {}
        bench_names = {'CN': '沪深 300', 'HK': '恒生指数', 'US': '标普 500'}
        for m in ('CN', 'HK', 'US'):
            reg = self.server.autopilot.market_regime(m, db=db, force_eval=True) if getattr(self.server, 'autopilot', None) else compute_market_regime([])
            regimes[m] = {'benchmarkName': bench_names[m], **reg}
            sector_leaders[m] = rank_sector_leaders(db, m, top_n=3)

            leaders = []
            if getattr(self.server, 'potential', None):
                ai_map, ai_total, ai_as_of = self.server.potential.ai_rankings_map(m)
                if ai_map:
                    top_syms = sorted(ai_map.keys(), key=lambda s: ai_map[s]['rank'])[:3]
                    for sym in top_syms:
                        st = db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?', (m, sym)).fetchone()
                        leaders.append({
                            'symbol': sym,
                            'name': st['name'] if st else sym,
                            'rank': ai_map[sym]['rank'],
                            'total': ai_total,
                            'score': ai_map[sym]['score'],
                            'asOfDate': ai_as_of,
                        })
            top_leaders[m] = leaders

        active_twaps = db.execute("SELECT count(*) FROM twap_plans WHERE tenant_id=? AND status IN ('active','paused_slippage')", (tenant,)).fetchone()[0]
        webhook_count = db.execute('SELECT count(*) FROM alert_webhooks WHERE tenant_id=? AND enabled=1', (tenant,)).fetchone()[0]
        now_cmd = now()
        active_shields = db.execute('SELECT count(*) FROM macro_blackout_windows WHERE tenant_id=? AND starts_at<=? AND ends_at>=?', (tenant, now_cmd, now_cmd)).fetchone()[0]
        open_arb_count = db.execute("SELECT count(*) FROM futures_arb_pairs WHERE tenant_id=? AND status='open'", (tenant,)).fetchone()[0]

        return self.response(200, {
            'spotAccounts': spot_accounts,
            'activeSpotAutopilots': active_autopilots,
            'openConditionalOrders': open_cond_count + f_cond_count,
            'futuresAccounts': futures_accounts,
            'qmtActiveMirrors': qmt_active_count,
            'activeTwapPlans': active_twaps,
            'enabledWebhooks': webhook_count,
            'activeMacroShields': active_shields,
            'openArbPairs': open_arb_count,
            'marketRegimes': regimes,
            'sectorLeaders': sector_leaders,
            'aiTopLeaders': top_leaders,
        })

    def ai_routes(self, db, user, path, body):
        tenant = user['tenant_id']
        if path == '/api/ai/status' and self.command == 'GET':
            return self.response(200, self.server.ai.status())
        if path == '/api/ai/train/status' and self.command == 'GET':
            return self.response(200, self.server.ai.train_status())
        if path == '/api/ai/portfolio/rankings' and self.command == 'GET':
            q = parse_qs(urlparse(self.path).query)
            market = self.server.potential.validate_market((q.get('market', ['CN'])[0] or 'CN').upper())
            try:
                return self.response(200, self.server.ai.portfolio_rankings(market, cache_ttl=15))
            except AIUnavailable as exc:
                raise APIError(404 if '尚未生成' in str(exc) else 503, str(exc)) from None
        if path == '/api/ai/portfolio/backtest' and self.command == 'POST':
            self.server.store.throttle('ai-portfolio:' + user['id'], 6)
            market = self.server.potential.validate_market(str(body.get('market', 'CN')).upper())
            weighting = str(body.get('weighting', 'inv_vol'))
            if weighting not in ('inv_vol', 'equal', 'alpha_tilt'):
                raise APIError(400, '配权方式必须为 inv_vol、equal 或 alpha_tilt', 'weighting')
            fundamentals_map = {}
            for row in db.execute('SELECT symbol, data FROM potential_cache WHERE market=?', (market,)):
                try:
                    snap = json.loads(row['data'])
                    fm = (snap.get('fundamentals') or {}).get('metrics') or {}
                    q_info = snap.get('quote') or {}
                    entry = {k: fm.get(k) for k in ('cashMargin', 'netMargin', 'revenueGrowth', 'profitGrowth', 'debtRatio') if fm.get(k) is not None}
                    for k in ('pe', 'pb'):
                        if q_info.get(k) is not None:
                            entry[k] = q_info.get(k)
                    if len(entry) >= 2:
                        fundamentals_map[row['symbol']] = entry
                except Exception:
                    pass
            params = {
                'market': market,
                'topK': number(body.get('topK', 8), 'topK', 2, 25, True),
                'nDrop': number(body.get('nDrop', 2), 'nDrop', 1, 10, True),
                'rebalanceDays': number(body.get('rebalanceDays', 15), 'rebalanceDays', 1, 30, True),
                'horizon': number(body.get('horizon', 5), 'horizon', 1, 20, True),
                'weighting': weighting,
                'useGru': bool(body.get('useGru', True)),
                'neutralize': bool(body.get('neutralize', True)),
                'feeBps': number(body.get('feeBps', 3), 'feeBps', 0, 100),
                'slippageBps': number(body.get('slippageBps', 5), 'slippageBps', 0, 100),
                'stepDays': number(body.get('stepDays', 120), 'stepDays', 40, 250, True),
                'refreshData': bool(body.get('refreshData', False)),
                'fundamentalsMap': fundamentals_map,
            }
            try:
                return self.response(200, self.server.ai.portfolio_backtest(params))
            except AIUnavailable as exc:
                raise APIError(503, str(exc)) from None
        if path == '/api/ai/train' and self.command == 'POST':
            self.server.store.throttle('ai-train:' + user['id'], 5)
            market = str(body.get('market', 'ALL')).upper()
            if market not in ('CN', 'HK', 'US', 'ALL'):
                raise APIError(400, '市场必须为 CN、HK、US 或 ALL', 'market')
            horizon = number(body.get('horizon', 5), 'horizon', 1, 20, True)
            try:
                return self.response(202, self.server.ai.train(market=market, horizon=horizon))
            except AIUnavailable as exc:
                raise APIError(503, str(exc)) from None
        if path == '/api/ai/predict' and self.command == 'POST':
            self.server.store.throttle('ai-predict:' + user['id'], 30)
            dataset_id = body.get('datasetId')
            bars = None
            market = None
            symbol = None
            if dataset_id:
                row = db.execute('SELECT * FROM datasets WHERE id=? AND tenant_id=?', (dataset_id, tenant)).fetchone()
                if not row:
                    raise APIError(404, '数据集不存在')
                bars = json.loads(row['bars'])
                market = row['market']
                symbol = row['symbol'].split(':', 1)[-1]
            else:
                market = self.server.potential.validate_market(body.get('market', ''))
                symbol = str(body.get('symbol', '')).strip()
                if not symbol or len(symbol) > 20:
                    raise APIError(400, '请提供有效股票代码', 'symbol')
                row = db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? ORDER BY imported_at DESC LIMIT 1', (tenant, market + ':' + symbol)).fetchone()
                if row:
                    bars = json.loads(row['bars'])
                else:
                    stock = self.server.potential.stock(db, market, symbol)
                    try:
                        hist = self.server.live.trading_history(stock)
                        bars = hist.get('ohlcv') or []
                    except Exception as exc:
                        raise APIError(503, f'未能读取 {market}:{symbol} 真实日线：{exc}') from None
            if not bars or len(bars) < 20:
                raise APIError(409, '历史日线不足 20 根，无法执行 AI 推理')
            horizon = number(body.get('horizon', 5), 'horizon', 1, 20, True)
            use_kronos = bool(body.get('useKronos', True))
            lgbm_weight = number(body.get('lgbmWeight', 0.6), 'lgbmWeight', 0.0, 1.0)
            buy_threshold = number(body.get('buyThreshold', 0.008), 'buyThreshold', -0.1, 0.2)
            sell_threshold = number(body.get('sellThreshold', -0.008), 'sellThreshold', -0.2, 0.1)
            try:
                res = self.server.ai.predict(
                    market=market, symbol=symbol, bars=bars, horizon=horizon,
                    use_kronos=use_kronos, lgbm_weight=lgbm_weight,
                    buy_threshold=buy_threshold, sell_threshold=sell_threshold, cache_ttl=30,
                )
                return self.response(200, res)
            except AIUnavailable as exc:
                raise APIError(503, str(exc)) from None
        raise APIError(404, 'AI 接口不存在')

    def quant_routes(self, db, user, path, body):
        tenant = user['tenant_id']
        def owned(table, identity):
            row = db.execute('SELECT * FROM ' + table + ' WHERE id=? AND tenant_id=?', (identity, tenant)).fetchone()
            if not row:
                raise APIError(404, '资源不存在')
            if self.server.strict_data and table=='datasets' and not db.execute('SELECT 1 FROM dataset_sources WHERE dataset_id=?',(identity,)).fetchone():raise APIError(409, '数据来源未核验，禁止用于研究或模拟成交')
            return row
        if path == '/api/trading/rules' and self.command == 'GET':
            return self.response(200, {'version':trading.VERSION,'markets':[trading.session(m) for m in ('CN','HK','US')], 'profiles':[trading.profile('CN','sh600000'),trading.profile('CN','sh688001'),trading.profile('CN','sz300001'),trading.profile('CN','bj920001'),trading.profile('HK','00700'),trading.profile('US','AAPL')]})
        if path == '/api/datasets':
            if self.command == 'POST':
                if self.server.strict_data:raise APIError(403, '真实数据模式仅允许服务器直接读取数据源；未经核验的 CSV 已禁用')
                for field in ('symbol', 'market', 'currency', 'source'):
                    if not isinstance(body.get(field), str) or not body[field].strip() or len(body[field]) > 200:
                        raise APIError(400, '请填写有效的 ' + field, field)
                if not re.fullmatch(r'[A-Z]{3}', body['currency']):
                    raise APIError(400, '币种需为三位大写代码', 'currency')
                if not isinstance(body.get('csv'), str):
                    raise APIError(400, '请上传 CSV 内容', 'csv')
                db.execute('BEGIN IMMEDIATE')
                existing_symbol = db.execute('SELECT market,currency FROM datasets WHERE tenant_id=? AND symbol=? LIMIT 1', (tenant, body['symbol'].strip())).fetchone()
                if existing_symbol and (existing_symbol['market'], existing_symbol['currency']) != (body['market'].strip(), body['currency']):
                    raise APIError(409, '同名代码已用于其他市场或币种，请使用含市场前缀的唯一代码')
                bars = parse_csv(body['csv'])
                identity = uid('data')
                db.execute('INSERT INTO datasets VALUES (?,?,?,?,?,?,?,?)', (identity, tenant, body['symbol'].strip(), body['market'].strip(), body['currency'], body['source'].strip(), now(), json.dumps(bars)))
                return self.response(201, {'id': identity, 'barCount': len(bars)})
            if self.command == 'GET':
                rows = db.execute('SELECT d.*,s.source_url,s.fetched_at,s.content_hash,s.error,s.checked_at,s.market AS provider_market,s.symbol AS provider_symbol FROM datasets d LEFT JOIN dataset_sources s ON s.dataset_id=d.id WHERE d.tenant_id=? '+('AND s.dataset_id IS NOT NULL ' if self.server.strict_data else '')+'ORDER BY d.imported_at DESC', (tenant,))
                result = []
                for row in rows:
                    value = dict(row)
                    bars = json.loads(value.pop('bars'))
                    value.pop('tenant_id')
                    value.update(barCount=len(bars), firstDate=bars[0]['date'], lastDate=bars[-1]['date'], lastClose=bars[-1]['close'])
                    result.append(value)
                return self.response(200, {'datasets': result})
        match = re.fullmatch(r'/api/datasets/([^/]+)', path)
        if match and self.command == 'GET':
            value = dict(owned('datasets', match[1]))
            value['bars'] = json.loads(value['bars'])
            source=db.execute('SELECT * FROM dataset_sources WHERE dataset_id=?',(value['id'],)).fetchone()
            if source:value['provenance']=dict(source)
            value.pop('tenant_id')
            if self.server.strict_data:
                stock=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(value['market'],value['symbol'].split(':')[-1])).fetchone()
                value['tradingRules']=trading.instrument_profile(db,value['market'],value['symbol'],stock['name'] if stock else '')
                value['marketSession']=trading.session(value['market'])
            return self.response(200, value)
        if path == '/api/backtests':
            if self.command == 'POST':
                self.server.store.throttle('backtest:' + user['id'], 15)
                dataset = owned('datasets', body.get('datasetId', ''))
                stock=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(dataset['market'],dataset['symbol'].split(':')[-1])).fetchone()
                rule=trading.profile(dataset['market'],dataset['symbol'],stock['name'] if stock else '') if self.server.strict_data else None
                bars_list = json.loads(dataset['bars'])
                params = body.get('parameters', {}) or {}
                ai_signals = None
                if params.get('strategy') in ('ai_fusion', 'ai_lgbm', 'turbo_offense'):
                    default_th = 0.002 if params.get('strategy') == 'ai_lgbm' else (0.006 if params.get('strategy') == 'turbo_offense' else 0.008)
                    try:
                        ai_signals = self.server.ai.backtest_signals(
                            market=dataset['market'],
                            bars=bars_list,
                            horizon=int(params.get('aiHorizon', 5)),
                            use_kronos=(params.get('strategy') in ('ai_fusion', 'turbo_offense')),
                            lgbm_weight=float(params.get('aiLgbmWeight', 0.6)),
                            buy_threshold=float(params.get('aiBuyThreshold', default_th)),
                            sell_threshold=float(params.get('aiSellThreshold', -default_th)),
                        )
                    except AIUnavailable as exc:
                        raise APIError(503, str(exc)) from None
                report = backtest(bars_list, params, rule, ai_signals=ai_signals)
                source=db.execute('SELECT * FROM dataset_sources WHERE dataset_id=?',(dataset['id'],)).fetchone()
                if source:report['dataProvenance']=dict(source)
                identity = uid('bt')
                db.execute('INSERT INTO backtests VALUES (?,?,?,?,?,?)', (identity, tenant, dataset['id'], json.dumps(report['parameters']), json.dumps(report), now()))
                return self.response(201, {'id': identity, 'datasetId': dataset['id'], 'symbol': dataset['symbol'], 'currency': dataset['currency'], 'report': report})
            if self.command == 'GET':
                values = []
                for row in db.execute('SELECT b.*,d.symbol,d.currency FROM backtests b JOIN datasets d ON d.id=b.dataset_id WHERE b.tenant_id=? '+('AND EXISTS (SELECT 1 FROM dataset_sources s WHERE s.dataset_id=d.id) 'if self.server.strict_data else '')+'ORDER BY b.created_at DESC', (tenant,)):
                    values.append({'id': row['id'], 'symbol': row['symbol'], 'currency': row['currency'], 'createdAt': row['created_at'], 'parameters': json.loads(row['parameters']), 'metrics': json.loads(row['report'])['metrics']})
                return self.response(200, {'backtests': values})
        match = re.fullmatch(r'/api/backtests/([^/]+)', path)
        if match and self.command == 'GET':
            row = owned('backtests', match[1])
            dataset = owned('datasets', row['dataset_id'])
            return self.response(200, {'id': row['id'], 'datasetId': dataset['id'], 'symbol': dataset['symbol'], 'currency': dataset['currency'], 'report': json.loads(row['report'])})
        if path == '/api/paper/accounts':
            if self.command == 'POST':
                name, currency = body.get('name', ''), body.get('currency', '')
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency):
                    raise APIError(400, '账户名称或币种非法')
                cash = number(body.get('initialCash'), 'initialCash', 100, 1e9)
                identity = uid('paper')
                db.execute('INSERT INTO paper_accounts VALUES (?,?,?,?,?,?,?)', (identity, tenant, name.strip(), currency, cash, cash, now()))
                created=db.execute('SELECT created_at FROM paper_accounts WHERE id=?',(identity,)).fetchone()[0]
                db.execute('INSERT INTO paper_equity_snapshots VALUES(?,?,?,?,?,?,?)',(identity,created,cash,cash,0,cash,0))
                return self.response(201, {'id': identity})
            if self.command == 'GET':
                return self.response(200, {'accounts': [dict(r) for r in db.execute('SELECT id,name,currency,initial_cash,cash,created_at FROM paper_accounts WHERE tenant_id=? ORDER BY created_at DESC', (tenant,))]})
        match = re.fullmatch(r'/api/paper/accounts/([^/]+)', path)
        if match and self.command == 'GET':
            if self.server.strict_data:db.execute('BEGIN IMMEDIATE')
            row = owned('paper_accounts', match[1])
            pending_cash=trading.settle_cash(db,row['id']) if self.server.strict_data else 0
            row = owned('paper_accounts', match[1])
            result = dict(row)
            result.pop('tenant_id')
            positions = []
            market_value = 0
            for position in db.execute('SELECT * FROM paper_positions WHERE account_id=? AND quantity>0', (row['id'],)):
                value = dict(position)
                marks = db.execute('SELECT bars FROM datasets WHERE tenant_id=? AND symbol=? AND currency=? ORDER BY imported_at DESC', (tenant, position['symbol'], row['currency'])).fetchall()
                last = max((json.loads(mark['bars'])[-1] for mark in marks), key=lambda bar: bar['date'])
                mark_quote=None
                if self.server.strict_data:
                    source=db.execute('SELECT s.* FROM dataset_sources s JOIN datasets d ON d.id=s.dataset_id WHERE d.tenant_id=? AND d.symbol=? LIMIT 1',(tenant,position['symbol'])).fetchone()
                    if source:mark_quote=self.server.live.fresh_quote(db,source['market'],source['symbol'])
                    if mark_quote:last={**last,'close':mark_quote['price'],'date':mark_quote['asOf']}
                source_market=source['market'] if self.server.strict_data and source else None
                stock_name=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(source_market,source['symbol'])).fetchone() if source_market and source else None
                value['name']=stock_name['name'] if stock_name else position['symbol']
                value['availableQuantity']=max(0,position['quantity']-trading.locked_quantity(db,row['id'],position['symbol'],source_market,trading.local_time(source_market).date().isoformat())) if source_market else position['quantity']
                value['lockedQuantity']=position['quantity']-value['availableQuantity']
                value['quote']=mark_quote
                value['valuationMode']='public_quote'if mark_quote else 'historical_close'
                value.update(markPrice=last['close'], markDate=last['date'], marketValue=last['close'] * position['quantity'], unrealizedPnl=last['close'] * position['quantity'] - position['cost'])
                market_value += value['marketValue']
                positions.append(value)
            orders=[]
            for order in db.execute('SELECT id,symbol,side,quantity,price,fee,filled_at,price_date,note FROM paper_orders WHERE account_id=? ORDER BY rowid DESC',(row['id'],)):
                item=dict(order)
                try:item['feeBreakdown']=json.loads(item.pop('note')or'{}').get('fees')
                except (ValueError,TypeError):item['feeBreakdown']=None
                orders.append(item)
            result.update(positions=positions, unsettledCash=pending_cash, equity=row['cash'] + pending_cash + market_value,
                pendingSettlements=[dict(r) for r in db.execute('SELECT market,amount,settlement_date FROM paper_cash_pending WHERE account_id=? AND released_at IS NULL',(row['id'],))],orders=orders)
            result['terminal']=observe(db,result)
            return self.response(200, result)
        if path == '/api/paper/orders' and self.command == 'POST':
            status,value=execute_paper_order(db,self.server,user,body)
            return self.response(status,value)
        raise APIError(404, '接口不存在')


def execute_paper_order(db,server,user,body,begin=True):
    tenant=user['tenant_id']
    def owned(table,identity):
        row=db.execute('SELECT * FROM '+table+' WHERE id=? AND tenant_id=?',(identity,tenant)).fetchone()
        if not row:raise APIError(404,'Resource unavailable')
        return row
    if begin:
        db.execute('PRAGMA busy_timeout=50')
        try:db.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc).lower():raise APIError(503,'交易处理繁忙，请稍后使用相同幂等键重试',retry=True) from None
            raise
    account = owned('paper_accounts', body.get('accountId', ''))
    dataset = db.execute("SELECT id,tenant_id,symbol,currency,json_extract(bars,'$[#-1]') AS last_bar,json_array_length(bars) AS bar_count FROM datasets WHERE id=? AND tenant_id=?", (body.get('datasetId', ''),tenant)).fetchone()
    if not dataset:raise APIError(404,'Resource unavailable')
    key = body.get('idempotencyKey')
    if not isinstance(key, str) or not 1 <= len(key) <= 128:
        raise APIError(400, '幂等键缺失', 'idempotencyKey')
    side = body.get('side')
    quantity = number(body.get('quantity'), 'quantity', 1, 100000000, True)
    fee_bps = number(body.get('feeBps', 3), 'feeBps', 0, 1000)
    slip_bps = number(body.get('slippageBps', 5), 'slippageBps', 0, 1000)
    note = json.dumps({'feeBps': fee_bps, 'slippageBps': slip_bps}, sort_keys=True)
    existing = db.execute('SELECT * FROM paper_orders WHERE tenant_id=? AND account_id=? AND idempotency_key=?', (tenant, account['id'], key)).fetchone()
    if existing:
        if (existing['dataset_id'], existing['side'], existing['quantity'], json.dumps({k:json.loads(existing['note']).get(k)for k in ('feeBps','slippageBps')},sort_keys=True)) != (dataset['id'], side, quantity, note):
            raise APIError(409, '幂等键已用于不同订单')
        return 200, {'id': existing['id'], 'reused': True}
    if server.strict_data:
        trading.settle_cash(db,account['id'])
        account=owned('paper_accounts',account['id'])
    if side not in ('buy', 'sell') or account['currency'] != dataset['currency']:
        raise APIError(400, '买卖方向非法或账户与行情币种不一致')
    bar = json.loads(dataset['last_bar'])
    if server.strict_data:
        source=db.execute('SELECT * FROM dataset_sources WHERE dataset_id=?',(dataset['id'],)).fetchone()
        market_session=trading.session(source['market'])
        if not market_session['canFill']:raise APIError(409,'当前为 '+market_session['phase']+'，本版本仅在常规连续交易时段模拟成交')
        stock=db.execute('SELECT name FROM market_stocks WHERE market=? AND symbol=?',(source['market'],source['symbol'])).fetchone()
        rule=trading.instrument_profile(db,source['market'],source['symbol'],stock['name'] if stock else '')
        if rule['blockedReason']:raise APIError(409,rule['blockedReason'])
        if source['market']=='CN' and dataset['bar_count']<6:raise APIError(409,'历史资料不足，无法排除新股无涨跌幅限制期间，暂不模拟成交')
        quote=server.live.fresh_quote(db,source['market'],source['symbol'],require_fresh=True)
        if trading.local_time(source['market'],date_time(quote['asOf'])).date().isoformat()!=market_session['tradeDate']:raise APIError(409,'报价日期与当前交易日不一致')
        bar={**bar,'close':quote['price'],'date':date_time(quote['asOf']).date().isoformat()}
    if not bar['volume']:
        raise APIError(409, '最近行情无成交量，不能模拟成交')
    # Paper fills are explicit manual snapshots, not live exchange execution.
    price = bar['close'] * (1 + slip_bps / 10000 * (1 if side == 'buy' else -1))
    fee = price * quantity * fee_bps / 10000
    position = db.execute('SELECT * FROM paper_positions WHERE account_id=? AND symbol=?', (account['id'], dataset['symbol'])).fetchone()
    old_qty, old_cost = (position['quantity'], position['cost']) if position else (0, 0)
    if server.strict_data:
        available=max(0,old_qty-trading.locked_quantity(db,account['id'],dataset['symbol'],source['market'],market_session['tradeDate']))
        try:
            trading.validate_quantity(rule,side,quantity,available)
            price=trading.fill_price(rule,side,quote['price'],slip_bps,quote.get('previousClose'))
        except ValueError as error:raise APIError(409,str(error)) from None
        fee_detail=trading.fees(rule,side,quantity*price,fee_bps,market_session['tradeDate'],quantity)
        fee=fee_detail['total']
    if side == 'buy':
        debit = quantity * price + fee
        if debit > account['cash'] + 1e-8:
            raise APIError(409, '可用资金不足')
        cash, new_qty, new_cost = account['cash'] - debit, old_qty + quantity, old_cost + debit
    else:
        if quantity > old_qty:
            raise APIError(409, '可卖持仓不足，模拟账户不支持做空')
        proceeds=quantity*price-fee
        if proceeds<0:raise APIError(409,'卖出所得不足以支付费用')
        cash, new_qty = account['cash'] + (0 if server.strict_data and rule['saleCashSettlementDays'] else proceeds), old_qty - quantity
        new_cost = old_cost * new_qty / old_qty
    settlement_day=trading.settlement_date(source['market'],trading.local_time(source['market']).date(),rule['saleCashSettlementDays']) if server.strict_data and side=='sell' and rule['saleCashSettlementDays'] else None
    if server.strict_data:note=json.dumps({'rulesVersion':trading.VERSION,'fees':fee_detail,'settlementDate':settlement_day,'feeBps':fee_bps,'slippageBps':slip_bps,'quoteAsOf':quote['asOf'],'quoteSource':quote['source'],'sourceUrl':quote.get('sourceUrl'),'fetchedAt':quote.get('fetchedAt')},sort_keys=True)
    identity = uid('order')
    db.execute('UPDATE paper_accounts SET cash=? WHERE id=?', (max(0, cash), account['id']))
    db.execute('INSERT INTO paper_positions VALUES (?,?,?,?) ON CONFLICT(account_id,symbol) DO UPDATE SET quantity=excluded.quantity,cost=excluded.cost', (account['id'], dataset['symbol'], new_qty, new_cost))
    db.execute('INSERT INTO paper_orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (identity, tenant, account['id'], dataset['id'], key, dataset['symbol'], side, quantity, price, fee, now(), bar['date'], note))
    if settlement_day:db.execute('INSERT INTO paper_cash_pending VALUES (?,?,?,?,?,NULL)',(identity,account['id'],source['market'],proceeds,settlement_day))
    return 201, {'id': identity, 'price': price, 'fee': fee, 'priceDate': bar['date'], 'cash': cash, 'mode': 'public_quote_simulation' if server.strict_data else 'historical_snapshot'}

class LocalServer(ThreadingHTTPServer):
    def server_close(self):
        if getattr(self, 'ai', None):
            self.ai.stop()
        super().server_close()
        if getattr(self, 'database_lock', None):
            self.database_lock.close()
            self.database_lock = None

def make_server(path, port=8765, worker=True, strict_data=True):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    database_lock = open(str(path) + '.lock', 'a')
    try:
        fcntl.flock(database_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        server = LocalServer(('127.0.0.1', port), Handler)
    except (OSError, BlockingIOError):
        database_lock.close()
        raise RuntimeError('端口或数据库已被使用，请关闭已有服务或选择其他数据库。') from None
    server.database_lock = database_lock
    try:server.store = Store(path)
    except BaseException:server.server_close();raise
    server.timings = Latencies()
    server.paper_events = PaperEvents()
    server.strict_data = strict_data
    server.daemon_threads = True
    server.stop_worker = threading.Event()
    from potential_service import PotentialService
    server.potential = PotentialService(server.store, APIError)
    from live_data import LiveData
    server.live = LiveData(server.potential)
    server.ai = AIClient(auto_start=worker)
    from futures_engine import FuturesService
    server.futures = FuturesService(server, APIError)
    from qmt_gateway import QMTGateway
    server.qmt = QMTGateway(server, APIError)
    from risk_ops import RiskOpsService
    server.risk_ops = RiskOpsService(server, APIError)
    from auto_trader import AutoTrader
    server.autopilot=AutoTrader(server,execute_paper_order,APIError)
    server.live.autopilot=server.autopilot
    if worker:
        server.autopilot.start(server.stop_worker)
        server.futures.start(server.stop_worker)
        server.risk_ops.start(server.stop_worker)
        server.potential.start(server.stop_worker)
        server.live.start(server.stop_worker)
        def work():
            while not server.stop_worker.is_set():
                try:
                    if server.store.process_one():
                        continue
                except Exception:
                    pass
                server.stop_worker.wait(0.5)
        threading.Thread(target=work, daemon=True).start()
    return server

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='本地量化研究与模拟交易系统')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--db', default=str(ROOT.parent / 'runtime' / 'quant.db'))
    args = parser.parse_args()
    server = make_server(args.db, args.port)
    print('量化工作台已启动：http://127.0.0.1:%s' % server.server_port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop_worker.set()
        server.server_close()
