"""Single-instance local CRM store. Source snapshots and owner edits stay separate."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from contextvars import ContextVar
from . import reviews, taxonomy

ACTOR = ContextVar('crm_actor', default='local owner')

KINDS = ('opportunities', 'contacts', 'sources', 'actions')
DATA_DIR = Path(os.environ.get('CRM_DATA_DIR', './data'))

def now():
    return datetime.now(timezone.utc).isoformat()

@contextmanager
def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / 'crm.sqlite3', timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS records (
          kind TEXT NOT NULL, id TEXT NOT NULL, source TEXT NOT NULL,
          edits TEXT NOT NULL DEFAULT '{}', version INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          PRIMARY KEY(kind, id));
        CREATE TABLE IF NOT EXISTS imports (
          id TEXT PRIMARY KEY, filename TEXT NOT NULL, digest TEXT NOT NULL,
          payload TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL,
          created_at TEXT NOT NULL, applied_at TEXT);
        CREATE TABLE IF NOT EXISTS audit (
          seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
          kind TEXT NOT NULL, record_id TEXT NOT NULL, action TEXT NOT NULL,
          before_json TEXT, after_json TEXT);
        CREATE TABLE IF NOT EXISTS intake (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
          origin TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
          proposed TEXT, result_id TEXT);
        CREATE TABLE IF NOT EXISTS report_profiles (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, definition TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS report_runs (
          id TEXT PRIMARY KEY, title TEXT NOT NULL, template TEXT NOT NULL,
          definition TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS attachments (
          id TEXT PRIMARY KEY, intake_id TEXT NOT NULL REFERENCES intake(id),
          filename TEXT NOT NULL, mime TEXT NOT NULL, content BLOB NOT NULL,
          sha256 TEXT NOT NULL, ocr TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS api_tokens (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
          scope TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
          last_used_at TEXT, revoked_at TEXT);
        CREATE TABLE IF NOT EXISTS ai_jobs (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
          actor TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ai_job_items (
          job_id TEXT NOT NULL REFERENCES ai_jobs(id), record_id TEXT NOT NULL,
          input TEXT NOT NULL, status TEXT NOT NULL, result TEXT, error TEXT, reviewed_at TEXT,
          PRIMARY KEY(job_id,record_id));
        CREATE TABLE IF NOT EXISTS documents (
          id TEXT PRIMARY KEY, intake_id TEXT NOT NULL REFERENCES intake(id), filename TEXT NOT NULL,
          mime TEXT NOT NULL, content BLOB NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outlook_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outlook_messages (
          key TEXT PRIMARY KEY, metadata TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
          status TEXT NOT NULL, intake_id TEXT REFERENCES intake(id), attempts INTEGER NOT NULL DEFAULT 0,
          error TEXT, next_attempt REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS outlook_queue ON outlook_messages(active,status,next_attempt);
        ''')
        if 'actor' not in {r[1] for r in c.execute('PRAGMA table_info(audit)')}:
            c.execute("ALTER TABLE audit ADD COLUMN actor TEXT NOT NULL DEFAULT 'local owner'")
        from . import retention
        retention.init(c)
        reviews.init(c)

def unpack(row,conn=None):
    if not row:
        return None
    source, edits = json.loads(row['source']), json.loads(row['edits'])
    if 'refs' in edits:
        edits['refs']='; '.join(dict.fromkeys(part.strip() for part in (str(source.get('refs',''))+'; '+str(edits['refs'])).split(';') if part.strip()))
    result={**source, **edits, 'id': row['id'], '_version': row['version'],
            '_updated_at': row['updated_at'], '_created_at': row['created_at'],
            '_edited_fields': list(edits), '_source': source}
    if row['kind']=='opportunities':
        result['_service']=taxonomy.service_name(result.get('service'))
        result['_review']=reviews.metadata(result,row)
    if conn is not None and row['kind']=='opportunities' and result.get('progress_linked_versions'):
        for sid,version in result['progress_linked_versions'].items():
            current=conn.execute("SELECT version FROM records WHERE kind='sources' AND id=?",(sid,)).fetchone()
            if not current or current[0]!=version:result['_progress_sources_changed']=True;break
    return result

REVIEW_JOIN = '''SELECT r.*,v.at AS _review_at,v.actor AS _review_actor,
                v.action AS _review_action,v.audit_seq AS _review_seq
                FROM records r LEFT JOIN record_reviews v
                ON v.kind=r.kind AND v.record_id=r.id'''

def records(c, kind):
    return [unpack(r,c) for r in c.execute(REVIEW_JOIN+' WHERE r.kind=? ORDER BY r.id', (kind,))]

def record(c, kind, rid):
    return unpack(c.execute(REVIEW_JOIN+' WHERE r.kind=? AND r.id=?', (kind, rid)).fetchone(),c)

def audit(c, kind, rid, action, before, after):
    at, actor = now(), ACTOR.get()
    cursor=c.execute('INSERT INTO audit(at,kind,record_id,action,before_json,after_json,actor) VALUES(?,?,?,?,?,?,?)',
              (at, kind, rid, action, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False), actor))
    reviews.index_event(c,cursor.lastrowid,at,kind,rid,action,actor,before,after)

def next_id(c, kind):
    prefix = {'opportunities':'OPP', 'contacts':'CON', 'sources':'SRC', 'actions':'ACT'}[kind]
    ids = [r[0] for r in c.execute('SELECT id FROM records WHERE kind=? UNION SELECT id FROM expunged_records WHERE kind=?', (kind,kind))]
    nums = [int(i[len(prefix):]) for i in ids if i.startswith(prefix) and i[len(prefix):].isdigit()]
    return f'{prefix}{max(nums, default=0)+1:03d}'

def insert(c, kind, value, action='create'):
    rid = value.get('id') or next_id(c, kind)
    if c.execute('SELECT 1 FROM expunged_records WHERE kind=? AND id=?',(kind,rid)).fetchone():
        from fastapi import HTTPException
        raise HTTPException(410,'This record ID was expunged and cannot be restored through import or creation.')
    value = {**value, 'id':rid}
    ts = now()
    c.execute('INSERT INTO records(kind,id,source,created_at,updated_at) VALUES(?,?,?,?,?)',
              (kind,rid,json.dumps(value,ensure_ascii=False),ts,ts))
    audit(c, kind, rid, action, None, value)
    return record(c, kind, rid)
