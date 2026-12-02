import test from 'node:test'
import { execFileSync } from 'node:child_process'
import { python } from './platform-python.mjs'

test('native bill replication retains exact minor units, plan dependencies, archive state and local reports', () => {
  execFileSync(python, ['-B', '-c', `
import sys, tempfile
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0, 'packages/dsh-alcor-secretary')
from business.worker import Business
from business.peer_bills import apply, records
from business.peer_sync import DependencyPending, LocalChanged

with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
    a, b = (Business(Path(root)/name) for name in ('a','b'))
    cleanup.callback(a.meta.close)
    cleanup.callback(b.meta.close)
    stamp = '2026-01-02T18:00:00+08:00'
    with a.bills.store.transaction() as db:
        db.execute("INSERT INTO financial_events VALUES ('rent','planned_payment',100,'JPY','rent','rent','',?,?,1)", (stamp,stamp))
        db.execute("INSERT INTO planned_payments VALUES ('rent',?,'completed','monthly',NULL,'[0,3]','[42]',?)", (stamp,stamp))
    a.bills.create_ledger(dict(id='entry',amount_minor=9007199254740993,currency='JPY',name='Rent paid',entry_type='expense',occurred_at=stamp,planned_payment_id='rent'))
    current = next(r for r in a.records() if r['id']=='entry')
    a.archive('entry', current['revision'], True)
    state = records(a,'bills')
    ledger, plan = state['ledger:entry'], state['plan:rent']
    assert ledger['amount_minor'] == '9007199254740993' and 'scheduler_task_ids' not in plan
    try: apply(b,'bills','ledger:entry',ledger); raise AssertionError()
    except DependencyPending: pass
    assert not records(b,'bills')
    apply(b,'bills','plan:rent',plan)
    apply(b,'bills','ledger:entry',ledger)
    assert state == records(b,'bills')
    assert next(r for r in b.records() if r['id']=='entry')['archived']
    assert b.bills.store.get_statement_by_period('yearly',2026,None,'JPY')['expense_minor'] == 9007199254740993
    with b.bills.store.transaction() as db:
        assert db.execute("SELECT scheduler_task_ids FROM planned_payments").fetchone()[0]=='[]'
    apply(b,'bills','ledger:entry',ledger)
    assert b.bills.get_ledger('entry')['revision']==1
    b.bills.update_ledger('entry',{'currency':'USD'})
    try: apply(b,'bills','ledger:entry',None,expected=ledger); raise AssertionError()
    except LocalChanged: pass
    try: apply(b,'bills','plan:rent',None); raise AssertionError()
    except DependencyPending: pass
    assert b.bills.get_ledger('entry')['currency']=='USD'
    apply(b,'bills','ledger:entry',None)
    apply(b,'bills','plan:rent',None)
    assert not records(b,'bills') and not b.bills.list_statements()
    for bad in [dict(ledger, amount_minor=1.01),dict(ledger, amount_minor='9223372036854775808'),dict(ledger, secret='reject')]:
        try: apply(b,'bills','ledger:entry',bad); raise AssertionError()
        except ValueError: pass
`])
})

test('independent imports coalesce despite random local IDs, including delete before first sync', () => {
  execFileSync(python, ['-B', '-c', `
import sys, runpy, tempfile
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0, 'packages/dsh-alcor-secretary')
from business.worker import Business
from business.peer_bills import apply, records

with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
    a,b,c = (Business(Path(root)/name) for name in ('a','b','c'))
    cleanup.callback(a.meta.close)
    cleanup.callback(b.meta.close)
    cleanup.callback(c.meta.close)
    files = runpy.run_path('product/tests/bill-import-fixtures.py')['files']()[1:]
    for peer in (a,b):
        assert peer.bills.import_files(files)['imported']==1
    left,right = (peer.bills.store.list_ledgers()[0] for peer in (a,b))
    assert left['id']!=right['id'] and records(a,'bills')==records(b,'bills')
    key, = records(a,'bills')
    a.bills.update_ledger(left['id'],{'name':'custom name'})
    apply(b,'bills',key,records(a,'bills')[key])
    assert b.bills.get_ledger(right['id'])['name']=='custom name'
    assert b.bills.import_files(files)['duplicates']==1
    live=a.bills.get_ledger(left['id'])
    a.bills.commit_approved_ledger_delete(left['id'],'local-user-delete',live['revision'],live)
    deletion=records(a,'bills')[key]
    assert deletion['entry'] is None
    for peer in (b,c):
        apply(peer,'bills',key,deletion)
        apply(peer,'bills',key,deletion)
        assert not peer.bills.store.list_ledgers()
        assert not peer.bills.list_statements()
        assert peer.bills.import_files(files)['duplicates']==1
        assert records(peer,'bills')==records(a,'bills')
`])
})

test('pre-commit bill outbox preserves transient edits, projection archive, protected import receipts and period notes', () => {
  execFileSync(python, ['-B', '-c', `
import json, sys, tempfile, runpy
from contextlib import ExitStack
from pathlib import Path
sys.path.insert(0, 'packages/dsh-alcor-secretary')
from business.worker import Business
from business.peer_bills import apply, records, capture_setup, capture_snapshot
from business.peer_sync import DependencyPending

with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
    a,b = (Business(Path(root)/d) for d in ('a','b'))
    cleanup.callback(a.meta.close)
    cleanup.callback(b.meta.close)
    capture_setup(a,'bills')
    # New owner instance after restart, before the sync worker starts scanning.
    a = Business(a.root)
    cleanup.callback(a.meta.close)
    row = a.bills.create_ledger(dict(id='short-lived', currency='USD', amount_minor=12, name='original',entry_type='income',occurred_at='2026-12-01T12:00:00Z'))
    a.bills.update_ledger(row['id'], {'name':'edited'})
    original = next(r for r in a.records() if r['id']==row['id'])
    a.archive(row['id'], original['revision'], True)
    with a.bills.store.transaction() as db:
        db.execute("UPDATE period_statements SET note='Retained note' WHERE period_type='monthly'")
    all_records = records(a,'bills')
    period = 'period:2026-12:USD'
    try: apply(b,'bills',period,all_records[period]); raise AssertionError()
    except DependencyPending: pass
    apply(b,'bills','ledger:short-lived', all_records['ledger:short-lived'])
    apply(b,'bills',period,all_records[period])
    assert records(b,'bills') == all_records
    a.bills.update_ledger(row['id'],{'amount_minor':13})
    assert records(a,'bills')[period] == {'note':'Retained note'}
    live=a.bills.get_ledger(row['id'])
    a.bills.commit_approved_ledger_delete(row['id'],'delete',live['revision'],live)
    _,_,rows=capture_snapshot(a,'bills',0)
    events=[json.loads(r['value']) for r in rows if r['key']=='ledger:short-lived']
    assert [r and (r['name'],r['archived'],r['amount_minor']) for r in events] == [
      ('original',False,'12'),('edited',False,'12'),('edited',True,'12'),('edited',True,'13'),None]
    assert [json.loads(r['value']) for r in rows if r['key']==period] == [{'note':'Retained note'},None]
    files=runpy.run_path('product/tests/bill-import-fixtures.py')['files']()[1:]
    try:
        with a.bills.store.transaction():
            a.bills.import_files(files)
            raise ValueError('abort')
    except ValueError: pass
    _,_,delta = capture_snapshot(a,'bills',rows[-1]['seq'])
    assert not delta
    a.bills.import_files(files)
    _,_,delta = capture_snapshot(a,'bills',rows[-1]['seq'])
    assert len(delta)==1 and delta[0]['key'].startswith('import:') and json.loads(delta[0]['value'])['entry']['amount_minor']=='880'
`])
})
