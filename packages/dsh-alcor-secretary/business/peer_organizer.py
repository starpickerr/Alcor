"""Portable task/calendar facts. Delivery queues, Apple bindings and private links stay local."""
import hashlib
import json
import math
import re
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timezone
from urllib.parse import quote

from business.calendar.domain.service import CalendarService
from business.tasks.domain.service import TodoService

TASK = ('title', 'notes', 'due_on', 'due_time', 'timezone', 'priority', 'completed_at',
        'repeat_frequency', 'repeat_days', 'repeat_until', 'repeat_interval', 'planned_on',
        'tags', 'flagged', 'checklist', 'status', 'parent_id', 'sort_order', 'remind_at')
EVENT = ('title', 'description', 'start_at', 'end_at', 'all_day', 'location',
         'repeat_frequency', 'repeat_days', 'repeat_until', 'repeat_timezone')
COMMON = ('category_id', 'created_at', 'updated_at')
CATEGORY = ('name', 'color', 'created_at')
SOURCE = ('title', 'details', 'category', 'source', 'when', 'status')
ARRAYS = ('repeat_days', 'tags', 'checklist')
MISSING = object()


def _service(business, domain):
    if domain not in ('tasks', 'calendar'):
        raise ValueError('无效的同步业务域')
    return getattr(business, domain)


@contextmanager
def _database(business, domain, *, write=False, replica=False):
    service = _service(business, domain)
    with service._connect(replica=replica) as db:
        db.execute('ATTACH DATABASE ? AS peer_meta', (str(business.root / 'projection.sqlite3'),))
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        if replica:
            # Raw owner writes may have left dirty markers before this inbound transaction.
            from business.peer_organizer_outbox import flush
            flush(service, db)
        yield service, db


def _exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _identity(value):
    if not isinstance(value, str) or not 0 < len(value) <= 250 or any(ord(ch) < 32 for ch in value):
        raise ValueError('无效的同步对象标识')
    return value


def _key(domain, key):
    if domain not in ('tasks', 'calendar') or not isinstance(key, str):
        raise ValueError('无效的同步对象')
    kind, _, identity = key.partition(':')
    if kind not in ('category', 'item', 'source') and not (domain == 'tasks' and kind == 'links'):
        raise ValueError('未知的业务对象')
    if kind == 'source':
        if not identity or len(identity) > 2500 or not re.fullmatch(r'[A-Za-z0-9_%~.:\-]+', identity):
            raise ValueError('无效的来源标识')
    else:
        _identity(identity)
        if '@' in identity and kind != 'category':
            raise ValueError('不能同步展开的实例')
    return kind, identity


def _timestamp(value, naive=False):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError('无效的日期时间')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None and not naive:
        raise ValueError('缺少时区')


def _alarm_fields(data):
    # Only portable time alarms: no URLs, location metadata, accounts or native snapshots.
    alarms = [{k: alarm[k] for k in ('offset', 'absolute') if k in alarm}
              for alarm in data.get('alarms', []) if isinstance(alarm, dict)]
    for alarm in alarms:
        if 'offset' in alarm:
            # JSON numbers cross the JS gateway: preserve fractional seconds and Python's digest.
            alarm['offset'] = json.dumps(alarm['offset'], allow_nan=False)
    return {'floating': bool(data.get('floating')), 'alarms': [alarm for alarm in alarms if alarm]}


def validate(domain, key, value):
    kind, identity = _key(domain, key)
    if value is None:
        return
    if not isinstance(value, dict):
        raise ValueError('记录必须是对象')
    if kind == 'source':
        if set(value) != set(SOURCE) or any(not isinstance(v, str) or len(v) > 100000 for v in value.values()):
            raise ValueError('无效的只读来源记录')
        return
    if kind == 'category':
        if (set(value) != set(CATEGORY) or not isinstance(value['name'], str)
                or not 0 < len(value['name'].strip()) <= 200 or not isinstance(value['color'], str)
                or not re.fullmatch(r'#[0-9a-fA-F]{6}', value['color'])):
            raise ValueError('无效的清单')
        _timestamp(value['created_at'], naive=True)
        return
    if kind == 'links':
        refs = value.get('prerequisites')
        if set(value) != {'prerequisites'} or not isinstance(refs, list) or not refs:
            raise ValueError('无效的前置事务')
        for ref in refs:
            _identity(ref)
        if identity in refs or refs != sorted(set(refs)):
            raise ValueError('前置事务重复或引用自身')
        return
    tasks = domain == 'tasks'
    base = TASK if tasks else EVENT
    children = ('completions', 'checks') if tasks else ('exclusions',)
    if set(value) != set(base + COMMON + children + ('archived', 'alarms', 'floating')):
        raise ValueError('同步字段不匹配')
    _identity(value['category_id'])
    _timestamp(value['created_at'])
    _timestamp(value['updated_at'])
    if type(value['archived']) is not bool or type(value['floating']) is not bool:
        raise ValueError('无效的记录属性')
    if not isinstance(value['alarms'], list) or len(value['alarms']) > 50:
        raise ValueError('无效的闹钟')
    for alarm in value['alarms']:
        if not isinstance(alarm, dict) or not alarm or set(alarm) - {'offset', 'absolute'}:
            raise ValueError('无效的闹钟字段')
        if 'offset' in alarm:
            offset = alarm['offset']
            if not isinstance(offset, str) or len(offset) > 64:
                raise ValueError('无效的相对提醒时间')
            number = json.loads(offset)
            if type(number) not in (int, float) or not math.isfinite(number) or json.dumps(number) != offset:
                raise ValueError('无效的相对提醒时间')
        if 'absolute' in alarm:
            _timestamp(alarm['absolute'])
    for field in set(ARRAYS) & value.keys():
        if not isinstance(value[field], list):
            raise ValueError('无效的列表字段')
    if tasks:
        normalized = TodoService._validate_todo(value)
        for field in ('checklist', 'tags', 'repeat_days'):
            if json.loads(normalized[field]) != value[field]:
                raise ValueError('检查项、标签或重复规则格式无效')
        for field in ('title', 'notes', 'due_on', 'due_time', 'timezone', 'priority', 'flagged', 'planned_on',
                      'repeat_frequency', 'repeat_until', 'repeat_interval', 'remind_at'):
            if normalized[field] != value[field]:
                raise ValueError('事务字段与本地域契约不符')
        TodoService._status(value['status'])
        if type(value['sort_order']) is not int or not 0 <= value['sort_order'] < 2**53:
            raise ValueError('无效的事务顺序')
        if value['completed_at'] is not None:
            _timestamp(value['completed_at'])
        if value['parent_id'] is not None:
            _identity(value['parent_id'])
            if value['parent_id'] == identity or value['repeat_frequency'] != 'none':
                raise ValueError('无效的父事务')
    else:
        if type(value['all_day']) is not int or value['all_day'] not in (0, 1):
            raise ValueError('无效的全天标记')
        normal = CalendarService.validate_event_fields(value)
        if (normal['title'] != value['title'] or json.loads(normal['repeat_days']) != value['repeat_days']
                or value['repeat_frequency'] not in ('none', 'daily', 'weekly', 'monthly', 'yearly')):
            raise ValueError('日程字段与本地域契约不符')
    for field in children:
        rows = value[field]
        if not isinstance(rows, list):
            raise ValueError('无效的实例信息')
        if field == 'exclusions':
            for day in rows:
                date.fromisoformat(day)
            if rows != sorted(set(rows)):
                raise ValueError('重复的例外日期')
        else:
            markers = set()
            for row in rows:
                if not isinstance(row, list) or len(row) != 2:
                    raise ValueError('无效的完成记录')
                day, detail = row
                date.fromisoformat(day)
                if field == 'completions':
                    _timestamp(detail)
                    marker = day
                else:
                    _identity(detail)
                    marker = (day, detail)
                if marker in markers:
                    raise ValueError('重复的完成记录')
                markers.add(marker)


def _restricted(service, db):
    blocked = defaultdict(set)
    for row in db.execute("""SELECT entity,local_id FROM apple_bindings UNION
        SELECT entity,local_id FROM apple_operations WHERE state IN ('pending','sending','uncertain')"""):
        blocked[row['entity']].add(row['local_id'])
    blocked['item'].update(row[0] for row in db.execute(f'''SELECT id FROM {service.APPLE_ITEMS}
        WHERE category_id IN (SELECT value FROM json_each(?))
        OR source_type NOT IN ('','briefing','special_date','apple_recovered')
        OR json_extract(apple_data,'$.native_managed')=1''', (json.dumps(sorted(blocked['category'])),)))
    if service.APPLE_ITEMS == 'todos' and blocked['item']:
        children = defaultdict(list)
        for child, parent in db.execute('SELECT id,parent_id FROM todos WHERE parent_id IS NOT NULL'):
            children[parent].append(child)
        todo = list(blocked['item'])
        while todo:
            for child in children[todo.pop()]:
                if child not in blocked['item']:
                    blocked['item'].add(child)
                    todo.append(child)
        for task, prereq in db.execute('SELECT * FROM todo_dependencies'):
            if prereq in blocked['item']:
                blocked['links'].add(task)
    return blocked


def _blocked_keys(blocked):
    return ({f'{kind}:{identity}' for kind, ids in blocked.items() for identity in ids}
            | {'links:' + identity for identity in blocked['item']})


def blocked_keys(business, domain):
    with _database(business, domain) as (service, db):
        return _blocked_keys(_restricted(service, db))


def _source(row, category, tasks):
    provider = row['source_type']
    when = ' '.join(filter(None, (row['due_on'], row['due_time']))) if tasks else (
        f"{row['start_at']} — {row['end_at']}")
    provider_name = {'china_holiday': '法定节假日', 'apple_reminder': 'Apple', 'apple_calendar': 'Apple'}
    return {'title': row['title'], 'details': row['notes' if tasks else 'description'],
            'category': category, 'source': provider_name.get(provider, '外部来源'),
            'when': when, 'status': row['status'] if tasks else ''}


def _maps(db, service, blocked, only=None):
    tasks = service.APPLE_ITEMS == 'todos'
    rows = {}
    if _exists(db, 'peer_source_mirrors'):
        for key, data in db.execute('SELECT key,document FROM peer_source_mirrors' +
                (' WHERE key=?' if only else ''), (only,) if only else ()):
            rows[key] = json.loads(data)
    if only and only.startswith('source:') and ':' in only[7:]:
        return rows
    # An apply checks only its own object inside the authoritative write transaction.
    identity = only.partition(':')[2] if only else None
    args = (identity,) if only else ()
    aliases = {}
    if _exists(db, 'peer_category_names'):
        aliases = {i: (display, wire) for i, display, wire in db.execute('SELECT * FROM peer_category_names')}
    categories = {r['id']: dict(r) for r in db.execute(f'SELECT * FROM {service.APPLE_CATEGORIES}')}
    if not only or only.startswith('category:'):
        for i, cat in categories.items():
            if i in blocked['category'] or (only and identity != i):
                continue
            data = {key: cat[key] for key in CATEGORY}
            if i in aliases and aliases[i][0] == data['name']:
                data['name'] = aliases[i][1]
            rows['category:' + i] = data
    if not only or only.startswith('links:'):
        if tasks:
            for i, ref in db.execute('SELECT task_id,prerequisite_id FROM todo_dependencies' +
                    (' WHERE task_id=?' if only else '') + ' ORDER BY prerequisite_id', args):
                if i not in blocked['item'] and i not in blocked['links']:
                    rows.setdefault('links:' + i, {'prerequisites': []})['prerequisites'].append(ref)
    if only and not only.startswith(('item:', 'source:')):
        return rows
    fields = (TASK if tasks else EVENT) + COMMON
    rel = {}
    subrecords = ([('completions', 'todo_completions', 'todo_id', 'occurrence_on,completed_at'),
                   ('checks', 'todo_checklist_completions', 'todo_id', 'occurrence_on,item_id')] if tasks else
                  [('exclusions', 'calendar_occurrence_exclusions', 'series_id', 'occurrence_on')])
    for key, table, fk, columns in subrecords:
        rel[key] = defaultdict(list)
        for r in db.execute(f'SELECT {fk},{columns} FROM {table}' + (f' WHERE {fk}=?' if only else '')
                            + f' ORDER BY {fk},{columns}', args):
            rel[key][r[0]].append(list(r[1:]) if tasks else r[1])
    for row in db.execute(f"""SELECT i.*,p.archived FROM {service.APPLE_ITEMS} i
            LEFT JOIN peer_meta.projection p ON i.id=p.id AND p.kind=?""" + (' WHERE i.id=?' if only else ''),
            ('task' if tasks else 'event', *args)):
        i = row['id']
        if i in blocked['item']:
            rows['source:' + quote(i, safe='')] = _source(row, categories[row['category_id']]['name'], tasks)
            continue
        data = {k: json.loads(row[k] or '[]') if k in ARRAYS else row[k] for k in fields}
        data.update(archived=bool(row['archived']), **_alarm_fields(json.loads(row['apple_data'] or '{}')))
        for key in rel:
            data[key] = rel[key][i]
        rows['item:' + i] = data
    return rows


def capture_setup(business, domain):
    from business.peer_organizer_outbox import setup
    setup(business, domain)


def capture_snapshot(business, domain, after):
    from business.peer_organizer_outbox import flush
    with _database(business, domain, write=True) as (service, db):
        flush(service, db)
        blocked = _restricted(service, db)
        from business.peer_sync import outbox_rows
        rows = outbox_rows(db, after)
        return _maps(db, service, blocked), _blocked_keys(blocked), rows


def clear_outbox(business, domain, through):
    with _service(business, domain)._connect() as db:
        db.execute('DELETE FROM peer_outbox WHERE seq<=?', (through,))


def archive(business, domain, identity, expected_revision, archived):
    with _database(business, domain, write=True) as (_, db):
        result = db.execute("UPDATE peer_meta.projection SET archived=?,revision=revision+1,updated_at=? WHERE id=? AND revision=?",
                            (int(archived), datetime.now(timezone.utc).isoformat(), identity, expected_revision))
        if not result.rowcount:
            raise ValueError('记录已变化，请刷新后重试。')
        if _exists(db, 'peer_dirty'):
            db.execute('INSERT OR IGNORE INTO peer_dirty VALUES (?)', ('item:' + identity,))


def snapshot(business, domain):
    with _database(business, domain) as (service, db):
        blocked = _restricted(service, db)
        return _maps(db, service, blocked), _blocked_keys(blocked)


def records(business, domain):
    return snapshot(business, domain)[0]


def mirrors(business, domain):
    with _service(business, domain)._connect() as db:
        if not _exists(db, 'peer_source_mirrors'):
            return []
        return [{'id': k, **json.loads(data)} for k, data in db.execute(
            'SELECT key,document FROM peer_source_mirrors ORDER BY key')]


def _upsert(db, table, identity, data):
    cols = tuple(data)
    names = ','.join(('id', *cols))
    changes = ','.join(f'{c}=excluded.{c}' for c in cols)
    db.execute(f"INSERT INTO {table}({names}) VALUES ({','.join('?' for _ in range(len(cols)+1))}) "
               f"ON CONFLICT(id) DO UPDATE SET {changes}", (identity, *data.values()))


def _category(service, db, identity, data):
    table = service.APPLE_CATEGORIES
    name = data['name']
    # Preserve both IDs when histories independently created equally named lists.
    if db.execute(f'SELECT 1 FROM {table} WHERE id<>? AND name=?', (identity, name)).fetchone():
        suffix = hashlib.sha256(identity.encode()).hexdigest()[:10]
        display = f'{name[:185]} · {suffix}'
        if db.execute(f'SELECT 1 FROM {table} WHERE id<>? AND name=?', (identity, display)).fetchone():
            from business.peer_sync import DependencyPending
            raise DependencyPending('两个清单的本机显示名重复，请更名后重试')
        db.execute('CREATE TABLE IF NOT EXISTS peer_category_names(id TEXT PRIMARY KEY,display TEXT,wire TEXT)')
        db.execute('INSERT OR REPLACE INTO peer_category_names VALUES (?,?,?)', (identity, display, name))
        name = display
    elif _exists(db, 'peer_category_names'):
        db.execute('DELETE FROM peer_category_names WHERE id=?', (identity,))
    _upsert(db, table, identity, {**data, 'name': name})
    if table == 'todo_categories':
        db.execute('UPDATE todos SET list_name=? WHERE category_id=?', (name, identity))


def _links(db, blocked, identity, refs):
    from business.peer_sync import DependencyPending
    db.execute('DELETE FROM todo_dependencies WHERE task_id=?', (identity,))
    if not refs:
        return
    def task(i):
        row = db.execute('SELECT repeat_frequency FROM todos WHERE id=?', (i,)).fetchone()
        if not row or i in blocked['item'] or row['repeat_frequency'] != 'none':
            raise DependencyPending('前置事务尚不可用')
    # Status may have subsequently been force-changed by its owner: copy facts, not add_dependency commands.
    task(identity)
    for ref in refs:
        task(ref)
        cycle = db.execute('''WITH RECURSIVE refs(id) AS (
            SELECT ? UNION SELECT d.prerequisite_id FROM todo_dependencies d JOIN refs ON d.task_id=refs.id
        ) SELECT 1 FROM refs WHERE id=?''', (ref, identity)).fetchone()
        if cycle:
            raise DependencyPending('并发更改会造成事务依赖环')
        db.execute('INSERT INTO todo_dependencies VALUES (?,?)', (identity, ref))


def _item(service, db, blocked, identity, data, previous):
    from business.peer_sync import DependencyPending
    tasks = service.APPLE_ITEMS == 'todos'
    category = db.execute(f'SELECT name FROM {service.APPLE_CATEGORIES} WHERE id=?', (data['category_id'],)).fetchone()
    if not category or data['category_id'] in blocked['category']:
        raise DependencyPending('所属清单尚不可用')
    fields = (TASK if tasks else EVENT) + COMMON
    payload = {k: json.dumps(data[k], ensure_ascii=False) if k in ARRAYS else data[k] for k in fields}
    if tasks:
        parent = data['parent_id']
        if parent and parent in blocked['item']:
            raise DependencyPending('父事务由外部来源管理')
        try:
            service._validate_parent(db, identity, parent, data['repeat_frequency'])
        except ValueError as exc:
            raise DependencyPending('父事务尚未同步或更改会形成循环') from exc
        if data['repeat_frequency'] != 'none' and db.execute('''SELECT 1 FROM todos WHERE parent_id=?
                UNION ALL SELECT 1 FROM todo_dependencies WHERE task_id=? OR prerequisite_id=?''',
                (identity, identity, identity)).fetchone():
            raise DependencyPending('重复事务不能保留子项或依赖')
        payload['list_name'] = category['name']
    kind = 'task' if tasks else 'event'
    owner = db.execute('SELECT kind FROM peer_meta.projection WHERE id=?', (identity,)).fetchone()
    if owner and owner[0] != kind:
        raise DependencyPending('对象标识与其他域的记录冲突')
    _upsert(db, service.APPLE_ITEMS, identity, payload)
    if previous is not None:
        db.execute(f'UPDATE {service.APPLE_ITEMS} SET user_modified=1 WHERE id=?', (identity,))
    alarms = [{**alarm, **({'offset': json.loads(alarm['offset'])} if 'offset' in alarm else {})}
              for alarm in data['alarms']]
    service._apple_fields(db, identity, {'alarms': alarms, 'floating': data['floating']})
    if tasks:
        if previous is None:
            db.execute('INSERT INTO peer_received_tasks VALUES (?)', (identity,))
        else:
            schedule = ('status', 'due_on', 'due_time', 'timezone', 'remind_at', 'repeat_frequency',
                        'repeat_days', 'repeat_until', 'repeat_interval')
            if any(previous[k] != data[k] for k in schedule):
                service._cancel_pending_reminders(db, identity)
            else:
                for day in dict(data['completions']).keys() - dict(previous['completions']).keys():
                    service._cancel_pending_reminders(db, identity, day)
            if db.execute('SELECT 1 FROM todo_scheduler_links WHERE todo_id=?', (identity,)).fetchone():
                if previous['remind_at'] != data['remind_at'] or previous['status'] != data['status']:
                    service._queue_scheduler_link(db, identity, data['remind_at'], data['status'])
        for key, table in [('completions', 'todo_completions'), ('checks', 'todo_checklist_completions')]:
            db.execute(f'DELETE FROM {table} WHERE todo_id=?', (identity,))
            db.executemany(f'INSERT INTO {table} VALUES (?,?,?)', [(identity, *r) for r in data[key]])
    else:
        db.execute('DELETE FROM calendar_occurrence_exclusions WHERE series_id=?', (identity,))
        db.executemany('INSERT INTO calendar_occurrence_exclusions VALUES (?,?)', [(identity, d) for d in data['exclusions']])
    db.execute('''INSERT INTO peer_meta.projection (id,kind,revision,archived,created_at,updated_at,fingerprint)
        VALUES (?,?,1,?,?,?,'') ON CONFLICT(id) DO UPDATE SET archived=excluded.archived''',
        (identity, 'task' if tasks else 'event', int(data['archived']), data['created_at'], data['updated_at']))


def apply(business, domain, key, value_or_None, *, expected=MISSING):
    from business.peer_sync import DependencyPending, LocalChanged
    data = value_or_None
    validate(domain, key, data)
    kind, identity = _key(domain, key)
    with _database(business, domain, write=True, replica=True) as (service, db):
        blocked = _restricted(service, db)
        if identity in blocked[kind] or (kind == 'links' and identity in blocked['item']):
            raise DependencyPending('此对象由外部来源管理')
        current = _maps(db, service, blocked, only=key).get(key)
        if current == data:
            return
        if expected is not MISSING and expected != current:
            raise LocalChanged('本机资料已改变，请重新同步')
        if kind == 'source':
            if not re.fullmatch(r'[a-f0-9]{64}:[^:]+', identity):
                raise ValueError('来源副本缺少所属设备')
            db.execute('CREATE TABLE IF NOT EXISTS peer_source_mirrors(key TEXT PRIMARY KEY, document TEXT NOT NULL)')
            if data is None:
                db.execute('DELETE FROM peer_source_mirrors WHERE key=?', (key,))
            else:
                db.execute('INSERT OR REPLACE INTO peer_source_mirrors VALUES (?,?)', (key, json.dumps(data, ensure_ascii=False)))
        elif kind == 'links':
            _links(db, blocked, identity, data['prerequisites'] if data else [])
        elif data is None:
            if kind == 'category':
                if db.execute(f'SELECT 1 FROM {service.APPLE_ITEMS} WHERE category_id=?', (identity,)).fetchone():
                    raise DependencyPending('清单仍有项目，已保留')
                db.execute(f'DELETE FROM {service.APPLE_CATEGORIES} WHERE id=?', (identity,))
                if _exists(db, 'peer_category_names'):
                    db.execute('DELETE FROM peer_category_names WHERE id=?', (identity,))
            else:
                if domain == 'tasks' and db.execute('''SELECT 1 FROM todos WHERE parent_id=?
                        UNION ALL SELECT 1 FROM todo_dependencies WHERE task_id=? OR prerequisite_id=?''',
                        (identity, identity, identity)).fetchone():
                    raise DependencyPending('事务仍有子项或关联依赖，已保留')
                row = db.execute(f'SELECT source_key FROM {service.APPLE_ITEMS} WHERE id=?', (identity,)).fetchone()
                if row and row['source_key']:
                    db.execute("INSERT OR REPLACE INTO source_tombstones VALUES (?,datetime('now'))", (row['source_key'],))
                if db.execute("SELECT 1 FROM channel_reminders WHERE item_id=? AND status IN ('sending','unknown')", (identity,)).fetchone():
                    raise DependencyPending('本机投递结果未知，暂保留记录')
                if domain == 'tasks':
                    if db.execute('''SELECT 1 FROM reminder_deliveries d JOIN reminder_occurrences o USING(occurrence_id)
                            WHERE o.todo_id=? AND d.status IN ('sending','unknown','leased')''', (identity,)).fetchone():
                        raise DependencyPending('事务提醒仍有未确认投递，暂保留记录')
                    service._queue_scheduler_link(db, identity, None, 'cancelled')
                db.execute(f'DELETE FROM {service.APPLE_ITEMS} WHERE id=?', (identity,))
                db.execute('DELETE FROM peer_meta.projection WHERE id=? AND kind=?',
                           (identity, 'task' if domain == 'tasks' else 'event'))
        elif kind == 'category':
            _category(service, db, identity, data)
        else:
            _item(service, db, blocked, identity, data, current)
