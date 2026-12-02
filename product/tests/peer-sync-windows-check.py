"""Cross-OS acceptance against two official Desktops (synthetic Profiles only).

On Windows, run 'windows --app EXE --package TGZ --handoff NEW_DIR' in the logged-in desktop
session. Copy NEW_DIR/ready.json privately to the Mac and forward its CDP port over SSH,
e.g. ssh -N -L 127.0.0.1:49101:127.0.0.1:WIN_PORT windowsPC. Run the 'mac' command with
--forward 49101. Only the test/control connection is forwarded: the replicas use the selected
LAN/private-network IPs and port. Closing the Windows fixture or writing NEW_DIR/stop ends it.
"""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import ipaddress
import json
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
import time

from playwright.sync_api import expect, sync_playwright

import official_desktop_check as native
from fresh_profile_fixture import fresh_test_home


DOMAINS = ['tasks', 'calendar', 'bills']


def sync_build(package):
    with tarfile.open(package) as archive:
        version = json.load(archive.extractfile('package/package.json'))['version']
        modules = ('business/peer_sync.py', 'business/peer_bills.py', 'business/peer_organizer.py',
                   'business/worker.py', 'lib/organizer.js', 'lib/client.js')
        hashes = {}
        for name in modules:
            with archive.extractfile('package/' + name) as source:
                hashes[name] = hashlib.sha256(source.read().replace(b'\r\n', b'\n')).hexdigest()
        return {'version': version, 'modules': hashes}


def control(page, op, **arguments):
    return native.rpc(page, 'alcorOrganizer/peerSync', {'request': {'op': op, **arguments}})


def business(page, domain, method, **arguments):
    return native.rpc(page, 'alcorOrganizer/business', {
        'request': {'domain': domain, 'method': method, 'arguments': arguments}})


def seed(page, tag):
    task = business(page, 'tasks', 'create_todo', payload={'title': tag + ' task'})
    event = business(page, 'calendar', 'create_event', title=tag + ' event', start_at='2026-12-03T10:00:00+08:00',
                     end_at='2026-12-03T10:30:00+08:00')
    bill = business(page, 'bills', 'create_ledger', name=tag + ' bill', amount_minor=1234,
                    currency='CNY', entry_type='expense', occurred_at='2026-12-03T10:00:00+08:00')
    return (tag, task['id'], event['id'], bill['id'])


def verify_records(page, source):
    tag, task, event, bill = source
    assert business(page, 'tasks', 'get_todo', todo_id=task)['title'] == tag + ' task'
    assert business(page, 'calendar', 'get_event', id=event)['title'] == tag + ' event'
    row = business(page, 'bills', 'get_ledger', id=bill)
    assert (row['name'], int(row['amount_minor']), row['currency']) == (tag + ' bill', 1234, 'CNY')


@contextmanager
def temporary_windows_profile():
    home = Path(tempfile.mkdtemp(prefix='alcor-peer-native-'))
    # The official desktop's generated session filenames can exceed MAX_PATH.
    absolute = str(home.resolve())
    if not absolute.startswith('\\\\?\\'):
        absolute = ('\\\\?\\UNC\\' + absolute[2:]) if absolute.startswith('\\\\') else ('\\\\?\\' + absolute)
    try:
        yield home
    finally:
        for attempt in range(20):
            try:
                shutil.rmtree(absolute)
                break
            except OSError:
                # Host children can finish writing the disposable session just after Electron exits.
                if attempt == 19:
                    raise
                time.sleep(.5)


def windows(args):
    if platform.system() != 'Windows':
        raise RuntimeError('The Windows fixture must run on Windows')
    from official_shared_windows import desktop, environment, profile_commands, verify
    app = args.app.resolve(strict=True)
    package = args.package.resolve(strict=True)
    releases = json.loads((native.ROOT / 'product/desktop-release.lock.json').read_text(encoding='utf-8'))['windows']
    verify(app, releases, *releases['compatibleReleases'])
    handoff = args.handoff.resolve()
    handoff.mkdir(parents=True, exist_ok=False)
    with temporary_windows_profile() as home:
        env = environment(home)
        profile = home / 'dsh/profiles/desktop'
        profile.mkdir(parents=True)
        (profile / 'package.json').write_text(json.dumps({'private': True, 'dsh': {'profile': {
            'bundles': ['@deepseek-ai/dsh-base','@deepseek-ai/dsh-web-app']}}}), encoding='utf-8')
        (profile / 'cordis.patch.yml').write_text('- id: ui-settings-models\n  config:\n    credentialOnboarding: false\n', encoding='utf-8')
        install, _ = profile_commands(app, home, env)
        install('add', package, '--ignore-scripts')
        with sync_playwright() as pw, desktop(pw, app, home, env, 'peer-windows') as page:
            initial = control(page, 'status')
            assert not initial['enabled'] and not initial['self'] and not initial['peers']
            port, ws_path = (home / 'electron/DevToolsActivePort').read_text().splitlines()[:2]
            assert 0 < int(port) < 65536 and ws_path.startswith('/devtools/browser/')
            ready = handoff / 'ready.json'
            temp = ready.with_suffix('.tmp')
            tab = page.context.new_cdp_session(page)
            try:
                target = tab.send('Target.getTargetInfo')['targetInfo']['targetId']
            finally:
                tab.detach()
            temp.write_text(json.dumps({'os': 'Windows', 'sha256': native.digest(package), 'build': sync_build(package), 'port': int(port),
                                        'wsPath': ws_path, 'target': target, 'addresses': initial['addresses']}), encoding='utf-8')
            temp.replace(ready)
            print('Isolated Windows desktop ready:', ready, flush=True)
            try:
                deadline = time.monotonic() + args.minutes * 60
                while not (handoff / 'stop').exists() and time.monotonic() < deadline:
                    page.wait_for_timeout(500)
            finally:
                ready.unlink(missing_ok=True)
                if control(page, 'status')['enabled']:
                    control(page, 'pause')


def exercise(mac, win, mac_host, win_host, port, relay=None, *, win_port=None, observe=None):
    mac_initial, win_initial = (control(page, 'status') for page in (mac, win))
    assert all(not s['enabled'] and not s['self'] and not s['peers'] for s in (mac_initial, win_initial))
    assert mac_host in mac_initial['addresses'] and win_host in win_initial['addresses']
    both = [(mac, mac_host, port), (win, win_host, win_port or port)]
    for page, host, listen_port in both:
        control(page, 'start', mode='network', host=host, port=listen_port)
    owner = control(mac, 'status')['self']
    member = control(win, 'status')['self']
    assert owner != member
    before = (seed(mac, 'Mac-LAN'), seed(win, 'Windows-LAN'))
    permissions = {'domains': DOMAINS, 'write':True}
    invite = control(mac, 'invite', **permissions)['invite']
    assert control(win, 'preview', invite=invite)['owner'] == owner
    plan = control(win, 'compare', invite=invite, **permissions)
    assert all(plan['counts'][domain]['localOnly'] >= 1 and plan['counts'][domain]['remoteOnly'] >= 1
               for domain in DOMAINS), 'Both local datasets must appear in the merge preview'
    control(win, 'join', invite=invite, plan=plan['plan'], name='Windows acceptance', **permissions)
    assert control(mac, 'status')['requests'][0]['id'] == member
    control(mac, 'approve', id=member, **permissions)
    end = time.monotonic() + 65
    while control(win, 'status')['owner'] != owner and time.monotonic() < end:
        win.wait_for_timeout(500)
    assert control(win, 'status')['owner'] == owner
    for phase in ('network','iroh'):
        if phase == 'iroh':
            for page, _, _ in both:
                control(page, 'pause')
            for page, host, listen_port in both:
                # Unavailable private relay avoids any public dependency in the LAN QUIC check.
                control(page, 'start', mode='iroh', host=host, port=listen_port, relay=relay or 'https://127.0.0.1:1/')
            assert control(mac, 'status')['self'] == owner and control(win, 'status')['self'] == member
            control(win, 'address', id=owner, address=control(mac, 'status')['address'])
            control(mac, 'address', id=member, address=control(win, 'status')['address'])
            before = (seed(mac, 'Mac-QUIC'), seed(win, 'Windows-QUIC'))
        control(win, 'sync', id=owner)
        control(mac, 'sync', id=member)
        verify_records(win, before[0])
        verify_records(mac, before[1])
        routes = [control(p, 'status')['peers'][0].get('route') for p, _, _ in both]
        permitted = {'network'} if phase == 'network' else ({'direct', 'relay'} if relay else {'direct'})
        assert all(route in permitted for route in routes), routes
        print('PASS', phase, 'tasks, calendar, bills in both directions; observed paths:', routes, flush=True)
        if observe:
            observe(phase)


def mac(args):
    if platform.system() != 'Darwin':
        raise RuntimeError('The Mac controller must run on macOS')
    ready = json.loads(args.ready.read_text(encoding='utf-8-sig'))
    package = args.package.resolve(strict=True)
    assert ready['os'] == 'Windows' and ready['sha256'] == (args.windows_sha256 or native.digest(package))
    assert ready['build'] == sync_build(package), 'The native packages must contain the same sync implementation and version'
    assert ready['wsPath'].startswith('/devtools/browser/') and ready['wsPath'].count('/') == 3
    native.APP = args.app.resolve(strict=True)
    native.ARTIFACTS = args.artifacts.resolve()
    native.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    native.verify_release()
    with sync_playwright() as pw, ExitStack() as stack:
        ws = pw.chromium.connect_over_cdp(f"ws://127.0.0.1:{args.forward}{ready['wsPath']}")
        candidates = []
        for ctx in ws.contexts:
            for page in ctx.pages:
                tab = ctx.new_cdp_session(page)
                try:
                    if tab.send('Target.getTargetInfo')['targetInfo']['targetId'] == ready['target']:
                        candidates.append(page)
                finally:
                    tab.detach()
        assert len(candidates) == 1, 'Expected exactly one isolated Windows workspace page'
        win = candidates[0]
        ua = win.evaluate('navigator.userAgent')
        assert 'Windows' in ua, 'The second renderer must actually run on Windows'
        home = Path(stack.enter_context(fresh_test_home('alcor-peer-mac-windows-')))
        with native.desktop(pw, home, 'peer-cross-baseline'):
            pass
        native.native_cli(home, 'peer-cross-install', 'add', str(package), '--ignore-scripts')
        local, errors = stack.enter_context(native.desktop(pw, home, 'peer-cross-mac'))
        def screenshot(phase):
            for page, name in ((win, 'windows'), (local, 'mac')):
                dialog = native.settings(page)
                dialog.get_by_role('button', name='设备同步', exact=True).click()
                expect(dialog.locator('[data-peer-sync]')).to_be_visible()
                dialog.screenshot(path=str(native.ARTIFACTS / f'peer-cross-{phase}-{name}.png'))
                page.keyboard.press('Escape')
                expect(dialog).to_be_hidden()

        try:
            screenshot('initial')
            exercise(local, win, args.mac_host, args.windows_host, args.port, args.relay, observe=screenshot)
            if args.private_network:
                print('Primary connection tested. Waiting for an optional secondary network.', flush=True)
                deadline = time.monotonic() + 6 * 60
                while not args.private_network.exists() and time.monotonic() < deadline:
                    local.wait_for_timeout(500)
                if args.private_network.exists():
                    addresses = json.loads(args.private_network.read_text())
                    if addresses is not None:
                        secondary_network(local, win, addresses, args.port)
                        screenshot('secondary')
                else:
                    print('Private-network addresses not provided; private path not tested.', flush=True)
            assert not errors
        finally:
            for page in (local, win):
                if control(page, 'status')['enabled']:
                    control(page, 'pause')


def secondary_network(mac, win, addresses, port):
    peers = [(mac, addresses['mac']), (win, addresses['windows'])]
    identities = [control(page, 'status')['self'] for page, _ in peers]
    for page, host in peers:
        address = ipaddress.ip_address(host)
        tail = '100.64.0.0/10' if address.version == 4 else 'fd7a:115c:a1e0::/48'
        assert (address.is_private or address in ipaddress.ip_network(tail)) and host in control(page, 'status')['addresses']
        control(page, 'pause')
    for page, host in peers:
        control(page, 'start', mode='network', host=host, port=port)
    for i, (page, _) in enumerate(peers):
        other = peers[1 - i][0]
        assert identities[i] == control(page, 'status')['self']
        control(page, 'address', id=identities[1 - i], address=control(other, 'status')['address'])
    records = [seed(page, 'Private-' + name) for (page, _), name in zip(peers, ('Mac', 'Windows'))]
    for i, (page, host) in enumerate(peers):
        control(page, 'sync', id=identities[1 - i])
        verify_records(page, records[1 - i])
        status = control(page, 'status')
        assert status['host'] == host and status['peers'][0]['route'] == 'network'
    print('PASS secondary network: paired identities unchanged; tasks, calendar and bills read back in both directions.', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='role', required=True)
    for role in ('windows','mac'):
        command = sub.add_parser(role)
        command.add_argument('--app', type=Path, required=True)
        command.add_argument('--package', type=Path, required=True)
        if role == 'windows':
            command.add_argument('--handoff', type=Path, required=True)
            command.add_argument('--minutes', type=int, default=30)
        else:
            command.add_argument('--ready', type=Path, required=True)
            command.add_argument('--forward', type=int, required=True)
            command.add_argument('--mac-host', required=True)
            command.add_argument('--windows-host', required=True)
            command.add_argument('--windows-sha256', help='pinned Windows native archive digest if packaged separately')
            command.add_argument('--port', type=int, default=47637)
            command.add_argument('--relay', help='optional HTTPS address of an authorized private relay')
            command.add_argument('--private-network', type=Path,
                                 help='optional local handoff: write JSON {"mac":"100.…","windows":"100.…"} or null to finish')
            command.add_argument('--artifacts', type=Path, default=native.ROOT / '.local/peer-cross-check')
    args = parser.parse_args()
    (windows if args.role == 'windows' else mac)(args)
