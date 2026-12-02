"""Verify co-installation of three Alcor archives and the upstream Codex subscription plugin."""
from package_names import PUBLIC_NAMES
import argparse
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from official_shared_windows import ROOT, desktop, environment, profile_commands, rpc, verify


def call(page, endpoint, **request):
    return rpc(page, endpoint, {'request': request})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('app', 'secretary', 'mail', 'elearning'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, default=ROOT / '.local/windows-four-plugin-integration')
    args = parser.parse_args()
    app = args.app.resolve(strict=True)
    releases = json.loads((ROOT / 'product/desktop-release.lock.json').read_text(encoding='utf-8'))['windows']
    verify(app, releases, *releases['compatibleReleases'])
    args.artifacts.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix='check-', dir=args.artifacts.resolve()))
    print('Synthetic Windows Profile:', home, flush=True)
    env = environment(home)
    profile = Path(env['DSH_HOME']) / 'profiles/desktop'
    profile.mkdir(parents=True)
    (profile / 'package.json').write_text(json.dumps({'private': True, 'dsh': {'profile': {
        'bundles': ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-web-app']}}}), encoding='utf-8')
    (profile / 'cordis.patch.yml').write_text(
        '- id: ui-settings-models\n  config:\n    credentialOnboarding: false\n', encoding='utf-8')
    plugin_cli, _ = profile_commands(app, home, env)
    names = ('secretary', 'mail', 'elearning')

    with sync_playwright() as pw:
        # A normal Desktop initializes its package-manager policy before a user can install plugins.
        with desktop(pw, app, home, env, 'empty-profile') as page:
            assert not any((row['name'].startswith('@alcor/') or row['name'] in PUBLIC_NAMES.values()) for row in rpc(page, 'pluginManager/listBundles'))
        for name in names:
            plugin_cli('add', getattr(args, name).resolve(strict=True), '--ignore-scripts')
        plugin_cli('add', 'dsh-codex-subscription@3.2.36', '--save-exact', '--ignore-scripts')
        with desktop(pw, app, home, env, 'four-plugins') as page:
            catalog = {row['name']: row for row in rpc(page, 'pluginManager/listBundles')}
            for name in names:
                plugin = catalog[PUBLIC_NAMES[name]]
                assert not plugin.get('error'), plugin
            plugin = catalog['dsh-codex-subscription']
            assert plugin['version'] == '3.2.36' and plugin['enabled'] and not plugin.get('error'), plugin
            entries = rpc(page, 'pluginInventory/list')['entries']
            assert any(row.get('moduleName') == 'dsh-codex-subscription' and row['fiberPhase'] == 'active'
                       for row in entries), 'Upstream Codex runtime did not activate'
            rail = page.get_by_role('navigation', name='Alcor 应用导航', exact=True)
            rail.get_by_role('button', name='事务', exact=True).click()
            expect(page.get_by_role('heading', name='事务', exact=True)).to_be_visible()
            assert isinstance(call(page, 'alcorOrganizer/business', domain='tasks', method='list_todos'), list)
            mail = call(page, 'alcorMail/state')
            assert mail['installed'] and not mail['configured']
            email = call(page, 'alcorMail/save', expectedRevision=mail['revision'], account={
                'host': 'imap.test.invalid', 'user': 'fixture@test.invalid', 'password': 'synthetic-mail-only',
                'port': 993, 'folder': 'INBOX', 'enabled': True})
            assert email['connected'], email
            school = call(page, 'alcorSchool/elearningAccount')
            assert school['installed'] and not school['configured']
            school = call(page, 'alcorSchool/saveElearningAccount', username='fixture', password='synthetic-school-only')
            assert school['connected'], school
            plugins = page.get_by_role('button', name='插件', exact=True)
            if not plugins.is_visible():
                page.get_by_role('button', name='打开侧边栏', exact=True).click()
            plugins.click()
            expect(page.get_by_role('heading', name='插件', exact=True)).to_be_visible()
            assert call(page, 'alcorMail/state')['connected']
            assert call(page, 'alcorSchool/elearningAccount')['connected']
        with desktop(pw, app, home, env, 'four-plugins-restart') as page:
            email = call(page, 'alcorMail/state')
            assert email['connected']
            assert call(page, 'alcorSchool/elearningAccount')['connected']
            call(page, 'alcorMail/removeAccount', expectedRevision=email['revision'], id=email['accounts'][0]['id'])
            call(page, 'alcorSchool/removeElearningAccount')
            assert not call(page, 'alcorMail/state')['configured']
            assert not call(page, 'alcorSchool/elearningAccount')['configured']
    print('PASS: four plugins on official Windows DSH, shared navigation, frozen MCP connections, '
          'upstream Codex bundle loading, and connector restart persistence.')


if __name__ == '__main__':
    main()
