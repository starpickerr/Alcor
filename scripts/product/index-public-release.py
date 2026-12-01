"""Add a verified GitHub Release asset to the read-only public DSH registry."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import tarfile
from urllib.parse import quote


PUBLIC_PACKAGES = {
    '@alcor/secretary': ('Alcor', 'secretary-v'),
    '@alcor/apple-sync': ('dsh-apple-sync', 'v'),
    '@alcor/chatgpt': ('dsh-chatgpt', 'plugin-v'),
    '@alcor/mail': ('dsh-email', 'plugin-v'),
    '@alcor/elearning': ('dsh-fudan-elearning', 'plugin-v'),
}
METADATA = (
    'name', 'version', 'description', 'license', 'repository', 'engines', 'os', 'cpu',
    'dependencies', 'optionalDependencies', 'peerDependencies', 'peerDependenciesMeta',
    'bin', 'dsh', 'deprecated',
)


def version_key(version):
    if not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', version):
        raise ValueError(f'Expected a numeric release version, got {version}')
    return tuple(map(int, version.split('.')))


def index_release(output, archive, release):
    with tarfile.open(archive) as package:
        manifest = json.load(package.extractfile('package/package.json'))
    name, version = manifest['name'], manifest['version']
    if name not in PUBLIC_PACKAGES or manifest.get('private') or not manifest.get('dsh', {}).get('bundle'):
        raise ValueError(f'{name} is not an allowed public DSH bundle')
    version_key(version)
    repo, prefix = PUBLIC_PACKAGES[name]
    tag = prefix + version
    if release['tag_name'] != tag or release['draft'] or not release['published_at']:
        raise ValueError(f'Expected a published release for {name}@{version}')
    asset, = (item for item in release['assets'] if item['name'] == archive.name)
    url = f'https://github.com/starpickerr/{repo}/releases/download/{tag}/{quote(archive.name)}'
    if asset['browser_download_url'] != url or asset['size'] != archive.stat().st_size:
        raise ValueError(f'Wrong release asset for {archive.name}')
    with archive.open('rb') as stream:
        sha256 = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        integrity = base64.b64encode(hashlib.file_digest(stream, 'sha512').digest()).decode()
        stream.seek(0)
        sha1 = hashlib.file_digest(stream, 'sha1').hexdigest()
    if asset.get('digest') != f'sha256:{sha256}':
        raise ValueError(f'Release asset SHA-256 does not match {archive.name}')
    record = {key: manifest[key] for key in METADATA if key in manifest}
    record['dist'] = {'tarball': url, 'integrity': f'sha512-{integrity}', 'shasum': sha1}

    path = output / name
    index = json.loads(path.read_text()) if path.exists() else {'name': name, 'versions': {}, 'time': {}}
    published = index['versions'].get(version)
    if published is not None and published != record:
        raise ValueError(f'Do not replace previously indexed bytes for {name}@{version}')
    index['versions'][version] = record
    index['time'][version] = release['published_at']
    index['dist-tags'] = {'latest': max(index['versions'], key=version_key)}
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix('.json.tmp')
    pending.write_text(json.dumps(index, ensure_ascii=False, indent=2) + '\n')
    pending.replace(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='Root of the platform-specific npm index')
    parser.add_argument('archive', type=Path, help='The exact GitHub Release asset')
    parser.add_argument('release', type=Path, help='Public GitHub Release API response in JSON')
    args = parser.parse_args()
    index_release(args.output, args.archive, json.loads(args.release.read_text()))
