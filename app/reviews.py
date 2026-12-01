"""Applied review activity, separate from explicit owner verification.

The index is reconstructed once from the existing audit trail, using the original
timestamps. Imports, pending proposals and unchanged writes do not count.
"""
import json
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

ACTIONS = ('create', 'edit', 'apply reviewed notebook',
           'apply reviewed pipeline assessment', 'link evidence', 'accept intake')
POLICY = ('Review activity counts changed record writes through the UI or API, '
          'accepted pipeline or notebook reviews, linked accepted evidence, and '
          'explicit owner verification. Imports, reads, pending model proposals '
          'and unchanged writes do not count. Activity does not verify every '
          'field or establish an award. last_verified remains an explicit owner date.')


def qualifies(kind, action, before, after):
    if kind != 'opportunities' or action not in ACTIONS or not isinstance(after, dict):
        return False
    def values(record):
        return {k: v for k, v in (record or {}).items() if not k.startswith('_')}
    return values(before) != values(after)


def index_event(c, seq, at, kind, rid, action, actor, before, after):
    if qualifies(kind, action, before, after):
        c.execute('''INSERT INTO record_reviews(kind,record_id,at,actor,action,audit_seq)
                     VALUES(?,?,?,?,?,?) ON CONFLICT(kind,record_id) DO UPDATE SET
                     at=excluded.at,actor=excluded.actor,action=excluded.action,audit_seq=excluded.audit_seq
                     WHERE excluded.audit_seq > record_reviews.audit_seq''',
                  (kind, rid, at, actor, action, seq))


def init(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS record_reviews (
          kind TEXT NOT NULL, record_id TEXT NOT NULL, at TEXT NOT NULL,
          actor TEXT NOT NULL, action TEXT NOT NULL, audit_seq INTEGER NOT NULL,
          PRIMARY KEY(kind,record_id));
        CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY);
    ''')
    # Atomic backfill and marker; concurrent startups cannot leave a partial index.
    c.execute('BEGIN IMMEDIATE')
    if c.execute("SELECT 1 FROM schema_migrations WHERE name='review_activity_v1'").fetchone():
        return
    placeholders = ','.join('?' for _ in ACTIONS)
    for row in c.execute(f"SELECT * FROM audit WHERE kind='opportunities' AND action IN ({placeholders}) ORDER BY seq", ACTIONS):
        index_event(c, row['seq'], row['at'], row['kind'], row['record_id'],
                    row['action'], row['actor'], json.loads(row['before_json'] or 'null'),
                    json.loads(row['after_json'] or 'null'))
    c.execute("INSERT INTO schema_migrations(name) VALUES('review_activity_v1')")


def local_date(value):
    if not value:
        return None
    try:
        if len(str(value)) == 10:
            return date.fromisoformat(value).isoformat()
        moment = datetime.fromisoformat(value)
        return moment.astimezone(ZoneInfo(os.getenv('CRM_TIMEZONE', 'America/Denver'))).date().isoformat()
    except (ValueError, TypeError):
        return None


def metadata(record, row):
    activity = None
    if row['_review_at']:
        action, actor = row['_review_action'], row['_review_actor']
        basis = {'apply reviewed pipeline assessment': 'Accepted AI pipeline review',
                 'apply reviewed notebook': 'Accepted evidence update',
                 'link evidence': 'Accepted evidence link',
                 'accept intake': 'Accepted evidence creation'}.get(action)
        if not basis:
            basis = 'API update' if actor.startswith('api:') else 'Workspace update'
        activity = {'at': row['_review_at'], 'date': local_date(row['_review_at']),
                    'basis': basis, 'actor': actor, 'action': action,
                    'audit_seq': row['_review_seq']}
    verified = local_date(record.get('last_verified'))
    if verified and (not activity or verified > (activity['date'] or '')):
        activity = {'at': verified, 'date': verified, 'basis': 'Explicit owner verification',
                    'actor': None, 'action': 'last_verified', 'audit_seq': None}
    if activity:
        activity['owner_verified_date'] = verified
    return activity


def review_date(record):
    return (record.get('_review') or {}).get('date') or local_date(record.get('last_verified'))
