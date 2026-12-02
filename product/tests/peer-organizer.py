"""Isolated real domain stores: verify replication without invoking local delivery or Apple writes."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'packages/dsh-alcor-secretary'))
from business import peer_organizer as adapter
from business.peer_sync import DependencyPending, LocalChanged
from business.worker import Business


class OrganizerSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.left = Business(Path(temp.name) / 'left')
        self.right = Business(Path(temp.name) / 'right')
        self.addCleanup(self.left.meta.close)
        self.addCleanup(self.right.meta.close)

    def copy(self, domain):
        data = adapter.records(self.left, domain)
        waiting = list(data)
        while waiting:
            before = len(waiting)
            for key in waiting.copy():
                try:
                    adapter.apply(self.right, domain, key, data[key])
                except DependencyPending:
                    continue
                waiting.remove(key)
            self.assertLess(len(waiting), before)
        return data

    def test_hierarchy_dependencies_archive_and_guard(self):
        parent = self.left.tasks.create_todo({'title': 'Parent'})
        cat = parent['category_id']
        foreign = self.right.tasks.create_todo({'title': 'Independent same-name list'})
        child = self.left.tasks.add_subtask(parent['id'], {'title': 'Child', 'tags': ['term']})
        before = self.left.tasks.create_todo({'title': 'First'})
        self.left.tasks.add_dependency(child['id'], before['id'])
        self.left.tasks.change_todo_status(child['id'], 'completed', force=True)
        record = next(r for r in self.left.records() if r['id'] == child['id'])
        self.left.archive(child['id'], record['revision'], True)

        data = adapter.records(self.left, 'tasks')
        key = 'item:' + child['id']
        with self.assertRaises(DependencyPending):
            adapter.apply(self.right, 'tasks', key, data[key], expected=None)
        self.copy('tasks')
        self.assertEqual(self.right.tasks.get_todo(child['id'])['parent_id'], parent['id'])
        self.assertEqual(self.right.tasks.get_todo(child['id'])['category_id'], cat)
        self.assertNotEqual(foreign['category_id'], cat)
        self.assertNotEqual(self.right.tasks.get_category(cat)['name'],
                            self.right.tasks.get_category(foreign['category_id'])['name'])
        self.assertTrue(next(r for r in self.right.records() if r['id'] == child['id'])['archived'])
        self.assertEqual({k: adapter.records(self.right, 'tasks')[k] for k in data}, data)
        with self.assertRaises(DependencyPending):
            adapter.apply(self.right, 'tasks', 'item:' + parent['id'], None)
        self.right.tasks.update_todo(child['id'], {'title': 'Local edit'})
        with self.assertRaises(LocalChanged):
            adapter.apply(self.right, 'tasks', key, None, expected=data[key])
        self.assertEqual(self.right.tasks.get_todo(child['id'])['title'], 'Local edit')

    def test_occurrence_checked_and_no_delivery(self):
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        at = (now - timedelta(minutes=1)).strftime('%H:%M')
        task = self.left.tasks.create_todo({'title': 'Daily', 'due_on': day,
            'due_time': at, 'repeat_frequency': 'daily', 'checklist': [{'id': 'step', 'title': 'Read'}]})
        ident = task['id']
        self.left.tasks.complete_checklist_item(ident + '@' + day, 'step', True)
        self.left.tasks.complete_todo(ident + '@' + day, True)
        single = self.left.tasks.create_todo({'title': 'Alarm', 'due_on': day, 'due_time': at,
                                              'remind_at': (now - timedelta(minutes=1)).isoformat()})
        self.copy('tasks')
        self.assertEqual(adapter.records(self.left, 'tasks'), adapter.records(self.right, 'tasks'))
        self.right.tasks = type(self.right.tasks)(self.right.tasks.db_path)
        self.assertEqual(self.right.tasks.claim_desktop_reminders(now=now), [])
        self.assertEqual(self.right.tasks.claim_due_todo_notifications(now=now), [])
        self.assertFalse(self.right.tasks.queue_scheduled_reminder(single['id'], single['remind_at'], now=now))
        with self.right.tasks._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM todo_scheduler_links').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM apple_operations').fetchone()[0], 0)
        self.left.tasks.complete_todo(ident + '@' + day, False)
        self.left.tasks.complete_checklist_item(ident + '@' + day, 'step', False)
        self.copy('tasks')
        self.assertEqual(adapter.records(self.right, 'tasks')['item:'+ident]['completions'], [])
        self.assertEqual(adapter.records(self.right, 'tasks')['item:'+ident]['checks'], [])
        self.left.tasks.change_todo_status(ident, 'cancelled')
        self.copy('tasks')
        self.assertEqual(self.right.tasks.get_todo(ident)['status'], 'cancelled')

    def test_commit_log_records_intermediate_changes_rollback_archive_and_receive(self):
        domain = 'tasks'
        adapter.capture_setup(self.left, domain)
        task = self.left.tasks.create_todo({'title': 'one'})
        ident = task['id']
        self.left.tasks.update_todo(ident, {'title': 'two'})
        try:
            with self.left.tasks._connect() as db:
                db.execute("UPDATE todos SET title='rolled back' WHERE id=?", (ident,))
                raise RuntimeError('abort')
        except RuntimeError:
            pass
        self.left.tasks = type(self.left.tasks)(self.left.tasks.db_path)
        self.left.tasks.update_todo(ident, {'title': 'three'})
        rec = next(r for r in self.left.records() if r['id'] == ident)
        self.left.archive(ident, rec['revision'], True)
        live, blocked, rows = adapter.capture_snapshot(self.left, domain, 0)
        key = 'item:' + ident
        values = [json.loads(v) for _, k, v in rows if k == key]
        self.assertEqual([(v['title'], v['archived']) for v in values],
                         [('one', False), ('two', False), ('three', False), ('three', True)])
        self.assertEqual(live[key], values[-1])
        self.assertNotIn(key, blocked)
        adapter.capture_setup(self.right, domain)
        self.copy(domain)
        self.assertEqual(adapter.capture_snapshot(self.right, domain, 0)[2], [])
        cat = task['category_id']
        with self.left.tasks._connect() as db:
            db.execute('INSERT INTO apple_bindings VALUES (?,?,?)', ('category',cat,'{"planned":true}'))
        _, blocked, after = adapter.capture_snapshot(self.left, domain, rows[-1][0])
        self.assertIn(key, blocked)
        self.assertTrue(any(k == 'source:'+ident for _, k, _ in after))
        self.assertFalse(any(k == key for _, k, _ in after))
        adapter.clear_outbox(self.left, domain, after[-1][0])
        self.assertEqual(adapter.capture_snapshot(self.left, domain, 0)[2], [])

    def test_calendar_series_and_apple_mirror(self):
        event = self.left.calendar.create_event({'title':'DST', 'start_at':'2026-10-25T08:00:00-04:00',
            'end_at':'2026-10-25T09:00:00-04:00', 'repeat_timezone':'America/New_York',
            'repeat_frequency':'daily', 'alarms':[{'offset':-600}], 'floating': True})
        key = 'item:'+event['id']
        op = 'a'*64
        preview = self.left.calendar.prepare_local_occurrence_delete(event['id'], '2026-10-31', 'this', operation_id=op)
        self.left.calendar.commit_local_occurrence_delete(event['id'], '2026-10-31', 'this',
                                                          snapshot=preview['snapshot'], operation_id=op)
        self.copy('calendar')
        self.assertEqual(adapter.records(self.left,'calendar'), adapter.records(self.right,'calendar'))
        self.assertEqual(adapter.records(self.right,'calendar')[key]['exclusions'], ['2026-10-31'])
        self.assertEqual([e['start_at'] for e in self.right.calendar.list_events('2026-10-29T00:00:00Z','2026-11-04T00:00:00Z')],
                         [e['start_at'] for e in self.left.calendar.list_events('2026-10-29T00:00:00Z','2026-11-04T00:00:00Z')])
        old = adapter.records(self.left,'calendar')[key]
        with self.left.calendar._connect() as db:
            db.execute('INSERT INTO apple_bindings VALUES (?,?,?)', ('category', event['category_id'], '{"apple_id":"private"}'))
        self.assertIn(key, adapter.blocked_keys(self.left, 'calendar'))
        self.assertNotIn(key, adapter.records(self.left, 'calendar'))
        with self.assertRaises(DependencyPending):
            adapter.apply(self.left, 'calendar', key, {**old, 'title': 'wrong'}, expected=old)
        mirror = adapter.records(self.left, 'calendar')['source:'+event['id']]
        self.assertNotIn('private', str(mirror))
        mirror_key = 'source:'+('a'*64)+':'+event['id']
        adapter.apply(self.right,'calendar',mirror_key,mirror)
        self.assertEqual(adapter.mirrors(self.right,'calendar')[0]['title'], 'DST')
        self.assertEqual(len(self.right.calendar.list_events()), 1)
        self.assertEqual(adapter.records(self.right,'calendar')[mirror_key], mirror)
        adapter.apply(self.right,'calendar',mirror_key,None)
        self.assertEqual(adapter.mirrors(self.right,'calendar'), [])

if __name__ == '__main__':
    unittest.main()
