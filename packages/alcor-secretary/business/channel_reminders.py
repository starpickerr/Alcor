"""One-shot deliveries attached to an Apple-synced item, not Apple alarm data."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4


def setup(db, items):
    db.execute(f"""CREATE TABLE IF NOT EXISTS channel_reminders (
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES {items}(id) ON DELETE CASCADE,
        channel TEXT NOT NULL CHECK(channel IN ('wechat','qq')),
        due_at TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        started_at TEXT, UNIQUE(item_id,channel))""")
    db.execute("CREATE INDEX IF NOT EXISTS channel_reminders_due ON channel_reminders(status,due_at)")


def settings(db, item_id):
    return [dict(row) for row in db.execute(
        "SELECT channel,due_at,status FROM channel_reminders WHERE item_id=? ORDER BY channel", (item_id,))]


def save(db, service, item_id, changes):
    if not changes:
        return
    item = db.execute(f"SELECT * FROM {service.APPLE_ITEMS} WHERE id=?", (item_id,)).fetchone()
    for channel, reminder in changes.items():
        if reminder is None:
            db.execute("DELETE FROM channel_reminders WHERE item_id=? AND channel=?", (item_id, channel))
            continue
        category = service._apple_binding(db, 'category', item['category_id'])
        if not category or not category.get('apple_id') or not category.get('can_modify') or category.get('planned'):
            raise ValueError('请先选择已关联 Apple 且可写入的清单或日历，再设置消息提醒。')
        if service.APPLE_ITEMS == 'todos' and item['status'] in ('completed', 'cancelled'):
            raise ValueError('已完成或取消的事务不能设置消息提醒。')
        due_at = datetime.fromisoformat(reminder['at'].replace('Z', '+00:00')).astimezone(timezone.utc)
        if due_at <= datetime.now(timezone.utc):
            raise ValueError('消息提醒时间必须在将来。')
        target = json.dumps(reminder['target'], sort_keys=True, ensure_ascii=False)
        db.execute("""INSERT INTO channel_reminders(id,item_id,channel,due_at,target) VALUES (?,?,?,?,?)
            ON CONFLICT(item_id,channel) DO UPDATE SET id=excluded.id,due_at=excluded.due_at,
                target=excluded.target,status='pending',started_at=NULL
            WHERE channel_reminders.due_at!=excluded.due_at OR channel_reminders.target!=excluded.target
               OR channel_reminders.status IN ('failed','expired','cancelled')""",
                   (str(uuid4()), item_id, channel, due_at.isoformat(), target))


def due(service, now):
    with service._connect() as db:
        db.execute("UPDATE channel_reminders SET status='unknown' WHERE status='sending' AND started_at<=?",
                   ((now - timedelta(minutes=2)).isoformat(),))
        db.execute("UPDATE channel_reminders SET status='expired' WHERE status='pending' AND due_at<=?",
                   ((now - timedelta(hours=1)).isoformat(),))
        return [row[0] for row in db.execute(
            "SELECT id FROM channel_reminders WHERE status='pending' AND due_at<=? ORDER BY due_at LIMIT 20",
            (now.isoformat(),))]


def candidate(service, delivery_id, now, *, verified=None, completed=False):
    with service._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT * FROM channel_reminders WHERE id=? AND status='pending'
            AND due_at<=? AND due_at>?""",
                         (delivery_id, now.isoformat(), (now - timedelta(hours=1)).isoformat())).fetchone()
        if row is None:
            return None
        item = db.execute(f"SELECT * FROM {service.APPLE_ITEMS} WHERE id=?", (row['item_id'],)).fetchone()
        if service.APPLE_ITEMS == 'todos' and item['status'] in ('completed', 'cancelled'):
            db.execute("UPDATE channel_reminders SET status='cancelled' WHERE id=?", (delivery_id,))
            return None
        binding = service._apple_binding(db, 'item', item['id'])
        category = service._apple_binding(db, 'category', item['category_id'])
        if (not binding or not category or not binding.get('apple_id') or not category.get('apple_id')
                or binding.get('planned') or binding.get('awaiting_permissions')
                or binding.get('group_id') != category['apple_id']):
            return None
        if db.execute("""SELECT 1 FROM apple_operations WHERE state IN ('pending','sending','uncertain')
                AND ((entity='item' AND local_id=?) OR (entity='category' AND local_id=?))""",
                      (item['id'], item['category_id'])).fetchone():
            return None
        native = {'item': binding['apple_id'], 'group': category['apple_id']}
        if verified is not None:
            if verified != native:
                return None
            if completed:
                db.execute("UPDATE channel_reminders SET status='cancelled' WHERE id=?", (delivery_id,))
                return None
            db.execute("UPDATE channel_reminders SET status='sending',started_at=? WHERE id=?",
                       (now.isoformat(), delivery_id))
        return {'id': row['id'], 'channel': row['channel'], 'target': json.loads(row['target']),
                'title': item['title'], 'native': native}


def finish(service, delivery_id, outcome):
    status = {'sent': 'sent', 'rejected': 'failed', 'unknown': 'unknown', 'offline': 'pending'}[outcome]
    with service._connect() as db:
        db.execute("UPDATE channel_reminders SET status=?,started_at=NULL WHERE id=? AND status='sending'",
                   (status, delivery_id))
