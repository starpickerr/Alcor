"""Commit a portable revision in the owner transaction, only for domains that enabled replication."""
import hashlib
import json
from urllib.parse import quote

from business import peer_organizer as adapter


def _attach(service, db):
    if not any(row[1] == 'peer_meta' for row in db.execute('PRAGMA database_list')):
        db.execute('ATTACH DATABASE ? AS peer_meta', (str(service.db_path.parent / 'projection.sqlite3'),))


def setup(business, domain):
    service = adapter._service(business, domain)
    with service._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if adapter._exists(db, 'peer_outbox'):
            return
        _attach(service, db)
        db.execute('CREATE TABLE peer_outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT,key TEXT NOT NULL,value TEXT NOT NULL)')
        db.execute('CREATE TABLE peer_dirty(key TEXT PRIMARY KEY)')
        db.execute('CREATE TABLE peer_facts(key TEXT PRIMARY KEY,digest TEXT NOT NULL)')
        tasks = domain == 'tasks'
        tables = [(service.APPLE_ITEMS, 'id', 'item:'), (service.APPLE_CATEGORIES, 'id', 'category:')]
        if tasks:
            tables += [('todo_dependencies', 'task_id', 'links:'), ('todo_completions', 'todo_id', 'item:'),
                       ('todo_checklist_completions', 'todo_id', 'item:')]
        else:
            tables.append(('calendar_occurrence_exclusions', 'series_id', 'item:'))
        # Bindings and container changes can affect which descendants/dependencies become read-only.
        tables += [('apple_bindings', None, '*'), ('apple_operations', None, '*')]
        for table, column, prefix in tables:
            for op, row in [('INSERT', 'NEW'), ('UPDATE', 'NEW'), ('DELETE', 'OLD')]:
                value = f"'{prefix}' || {row}.{column}" if column else "'*'"
                db.execute(f'''CREATE TRIGGER peer_track_{table}_{op} AFTER {op} ON {table}
                    BEGIN INSERT INTO peer_dirty VALUES ({value}) ON CONFLICT DO NOTHING; END''')
        scope = ['category_id', 'source_type', 'apple_data'] + (['parent_id'] if tasks else [])
        tests = ' OR '.join(f'OLD.{field} IS NOT NEW.{field}' for field in scope)
        db.execute(f'''CREATE TRIGGER peer_track_ownership AFTER UPDATE ON {service.APPLE_ITEMS}
            WHEN {tests} BEGIN INSERT INTO peer_dirty VALUES ('*') ON CONFLICT DO NOTHING; END''')
        db.execute(f'''CREATE TRIGGER peer_track_list_name AFTER UPDATE ON {service.APPLE_CATEGORIES}
            WHEN OLD.name<>NEW.name BEGIN INSERT INTO peer_dirty VALUES ('*') ON CONFLICT DO NOTHING; END''')
        db.execute("INSERT INTO peer_dirty VALUES ('*')")
        flush(service, db, publish=False)


def flush(service, db, *, publish=True):
    """Run inside the owner transaction. Polls, receipts and ordinary reads do not create versions."""
    if not db.in_transaction or not adapter._exists(db, 'peer_dirty'):
        return
    dirty = [r[0] for r in db.execute('SELECT key FROM peer_dirty')]
    if not dirty:
        return
    _attach(service, db)
    blocked = adapter._restricted(service, db)
    excluded = adapter._blocked_keys(blocked)
    if '*' in dirty:
        changed = adapter._maps(db, service, blocked)
        keys = changed.keys() | {r[0] for r in db.execute('SELECT key FROM peer_facts')}
    else:
        changed, keys = {}, set(dirty)
        for key in dirty:
            changed.update(adapter._maps(db, service, blocked, only=key))
            if key.startswith('item:'):
                keys.add('source:' + quote(key[5:], safe=''))
    for key in sorted(keys - excluded):
        if key.startswith('source:') and ':' in key[7:]:
            continue  # A mirrored source is never authored by this device.
        value = changed.get(key)
        document = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        digest = hashlib.sha256(document.encode()).hexdigest() if value is not None else None
        old = db.execute('SELECT digest FROM peer_facts WHERE key=?', (key,)).fetchone()
        if digest == (old[0] if old else None):
            continue
        if publish:
            db.execute('INSERT INTO peer_outbox(key,value) VALUES (?,?)', (key, document))
        if digest is None:
            db.execute('DELETE FROM peer_facts WHERE key=?', (key,))
        else:
            db.execute('INSERT OR REPLACE INTO peer_facts VALUES (?,?)', (key, digest))
    db.execute('DELETE FROM peer_dirty')
