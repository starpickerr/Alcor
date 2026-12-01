"""Update release archives through the official Desktop's native Versions card."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import tarfile
from threading import Thread
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

from fresh_profile_fixture import fresh_test_home, initialize_fresh
import official_desktop_check as desktop


def archive(path):
    with tarfile.open(path) as package:
        manifest = json.load(package.extractfile('package/package.json'))
    assert manifest.get('dsh', {}).get('bundle'), f'{path.name} must be a DSH bundle'
    with path.open('rb') as stream:
        integrity = base64.b64encode(hashlib.file_digest(stream, 'sha512').digest()).decode()
    return manifest, {'integrity': 'sha512-' + integrity}


@contextmanager
def registry(pairs):
    packages, files, dependencies = {}, {}, set()
    for older, newer in pairs:
        previous = None
        for index, path in enumerate((older, newer)):
            manifest, dist = archive(path)
            name, version = manifest['name'], manifest['version']
            if previous is None:
                assert name not in packages, f'Duplicate package: {name}'
                previous = name
            else:
                assert name == previous, 'Each pair must name the same package'
            versions = packages.setdefault(name, {})
            assert version not in versions, f'Duplicate version: {name}@{version}'
            route = f'/tarballs/{len(files)}.tgz'
            files[route] = path
            versions[version] = (manifest, dist, route, f'2025-01-0{index + 1}T00:00:00.000Z')
            dependencies.update(manifest.get('dependencies', {}))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            route = unquote(urlsplit(self.path).path)
            name = route.removeprefix('/')
            if name in packages:
                versions = packages[name]
                document = {
                    'name': name,
                    'dist-tags': {'latest': next(reversed(versions))},
                    'versions': {
                        version: {**manifest, 'dist': {**dist, 'tarball': base + tarball}}
                        for version, (manifest, dist, tarball, _) in versions.items()
                    },
                    'time': {version: release for version, (_, _, _, release) in versions.items()},
                }
                payload = json.dumps(document).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif route in files:
                path = files[route]
                self.send_response(200)
                self.send_header('Content-Type', 'application/octet-stream')
                self.send_header('Content-Length', str(path.stat().st_size))
                self.end_headers()
                with path.open('rb') as stream:
                    shutil.copyfileobj(stream, self.wfile)
            elif name in dependencies:
                self.send_response(307)
                self.send_header('Location', 'https://registry.npmjs.org' + urlsplit(self.path).path)
                self.end_headers()
            else:
                self.send_error(404)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        base = f'http://127.0.0.1:{server.server_port}'
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield base, {name: tuple(versions) for name, versions in packages.items()}
        finally:
            server.shutdown()
            worker.join()


def native_update(page, name, version):
    page.get_by_role('button', name=re.compile(r'^(Plugins|插件)$')).click()
    card = page.locator(f'[data-plugin-package="{name}"]')
    card.get_by_role('button').first.click()
    panel = page.locator('[data-plugin-versions]')
    version_label = re.escape(version)
    summary = panel.get_by_role('button', name=re.compile(f'(可更新到 {version_label}|Update to {version_label} available)'))
    expect(summary).to_be_visible(timeout=30_000)
    summary.click()
    panel.locator(f'[data-plugin-version="{version}"]').get_by_role('button').click()
    dialog = page.get_by_role('dialog')
    dialog.get_by_role('button', name=re.compile(r'^(更新|Update)$')).click()
    outcome = dialog.locator('[data-plugin-update="done"]')
    expect(outcome).to_be_visible(timeout=120_000)
    expect(outcome.get_by_role('status')).to_have_text(re.compile(
        f'((已更新到|已安装) {version_label}|Updated to {version_label}|Installed {version_label})',
    ))


def installed(profile, name):
    manifest = profile / 'node_modules' / name / 'package.json'
    return json.loads(manifest.read_text())['version']


def task_rows(page, method, **arguments):
    return desktop.rpc(page, 'alcorOrganizer/business', {'request': {
        'domain': 'tasks', 'method': method, 'arguments': arguments,
    }})


def check_upgrade(pairs):
    desktop.verify_release()
    desktop.ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with registry(pairs) as (url, versions), fresh_test_home('alcor-registry-upgrade-') as temporary, sync_playwright() as playwright:
        home = Path(temporary)
        profile = home / 'dsh/profiles/desktop'
        profile.mkdir(parents=True)
        initialize_fresh(temporary, home / 'dsh', profile)
        desktop.environment(home)
        (home / 'home/.npmrc').write_text(f'registry={url}/\n')
        with desktop.desktop(playwright, home, 'registry-baseline') as (_, errors):
            assert not errors, errors
        desktop.native_cli(home, 'registry-install', 'add', '--save-exact', '--ignore-scripts',
                           *(f'{name}@{older}' for name, (older, _) in versions.items()))
        manifest_path = profile / 'package.json'
        initial = json.loads(manifest_path.read_text())
        assert all(initial['dependencies'][name] == older for name, (older, _) in versions.items())
        task = None
        for name, (older, newer) in versions.items():
            assert installed(profile, name) == older
            phase = name.rsplit('/', 1)[-1]
            with desktop.desktop(playwright, home, f'registry-update-{phase}') as (page, errors):
                if name == '@alcor/secretary':
                    task = task_rows(page, 'create_todo', payload={'title': 'Synthetic registry upgrade retention'})
                native_update(page, name, newer)
                assert not errors, errors
            assert installed(profile, name) == newer
            final = json.loads(manifest_path.read_text())
            assert final['dependencies'][name] == newer, 'Package no longer uses its registry version'
            before_bundles = initial['dsh']['profile']['bundles']
            after_bundles = final['dsh']['profile']['bundles']
            # DSH re-enables the updated package at the end of the list.
            assert after_bundles.count(name) == 1
            assert [item for item in after_bundles if item != name] == [item for item in before_bundles if item != name]
            initial = final
            print(f'PASS: {name} {older} → {newer} via the native Versions card', flush=True)
        with desktop.desktop(playwright, home, 'registry-upgraded-restart') as (page, errors):
            bundles = desktop.rpc(page, 'pluginManager/listBundles')
            for name, (_, newer) in versions.items():
                assert any(bundle.get('name') == name and bundle.get('version') == newer
                           and bundle.get('enabled') and not bundle.get('error') for bundle in bundles), name
            if task is not None:
                assert any(row['id'] == task['id'] for row in task_rows(page, 'list_todos'))
            assert not errors, errors
    print('PASS: updated bundles still enabled after restart; synthetic task retained if tested')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pair', nargs=2, type=Path, action='append', required=True, metavar=('OLD', 'NEW'))
    check_upgrade(parser.parse_args().pair)
