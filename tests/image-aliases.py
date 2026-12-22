import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MOCK = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import sys

root = Path(os.environ['ALIAS_FIXTURE'])
tool = Path(sys.argv[0]).name
args = sys.argv[1:]
if tool == 'sleep':
    with (root / 'sleeps').open('a') as output:
        output.write('sleep\n')
    raise SystemExit(0)
if tool == 'oras':
    assert args[0] == 'tag' and args[2] == 'latest'
    sys.stdin.read()
    (root / 'tagged').touch()
    with (root / 'tags').open('a') as output:
        output.write('tag\n')
    raise SystemExit(0)
assert tool == 'curl'
url = args[-1]
if url.endswith('/token'):
    print('{"token":"fixture"}')
    raise SystemExit(0)
status = 200
if '/blobs/' in url:
    name = 'config'
elif url.endswith('/27.3.1'):
    name = 'accepted'
else:
    assert url.endswith('/latest')
    mode = os.environ['ALIAS_MODE']
    name = 'accepted' if mode == 'unchanged' else 'old'
    if mode == 'missing':
        status, name = 404, 'missing'
    if (root / 'tagged').exists():
        counter = root / 'post-reads'
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        if mode == 'conflict':
            name = 'conflict'
        elif mode != 'persistent' and count > 2:
            status, name = 200, 'accepted'
Path(args[args.index('--output') + 1]).write_bytes((root / (name + '.json')).read_bytes())
if '--write-out' in args:
    print(status, end='')
elif '--fail' in args and status != 200:
    raise SystemExit(22)
'''


class AliasPublication(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='image-aliases-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        publications = Path.home() / '.local/share/macos-image/publications'
        publications.mkdir(parents=True, exist_ok=True)
        publication = tempfile.TemporaryDirectory(prefix='test-alias-', dir=publications)
        self.addCleanup(publication.cleanup)
        self.publication = Path(publication.name)
        for name in ('ci', 'bin', 'config/miso/test'):
            (self.root / name).mkdir(parents=True)
        for name in ('publish-image-aliases.sh', 'image-alias-order.jq'):
            shutil.copy2(ROOT / 'ci' / name, self.root / 'ci' / name)
        for name in ('curl', 'oras', 'sleep'):
            path = self.root / 'bin' / name
            path.write_text(MOCK)
            path.chmod(0o700)
        config = {'config': {'Labels': {'dev.macos-image.version': '27.3',
                                      'dev.macos-image.prerelease': 'false'}}}
        config_digest = self.write('config.json', config)
        digests = {}
        for name in ('accepted', 'old', 'conflict'):
            digests[name] = self.write(name + '.json', {
                'schemaVersion': 2, 'config': {'digest': config_digest},
                'annotations': {'version': name}, 'layers': []})
        self.write('missing.json', {'errors': [{'code': 'MANIFEST_UNKNOWN'}]})
        target = {'version': '27.3.1', 'build': '26C91'}
        self.write('config/miso/test/profile.json', {
            'target': target, 'repository': 'ghcr.io/minimillionaire/test'})
        receipt = {'status': 'published', 'anonymousManifestVerified': True,
                   'anonymousConfigVerified': True, 'tag': '27.3.1',
                   'reference': 'ghcr.io/minimillionaire/test-base@' + digests['accepted'],
                   'acceptance': {'profile': 'test', 'target': target, 'customTag': '27.3.1',
                                  'reviewAccepted': True, 'prerelease': False, 'variant': 'base',
                                  'runtime': {'exitCode': 0, 'vmStopped': True, 'sourceUnchanged': True}}}
        (self.publication / 'publication.json').write_text(json.dumps(receipt))

    def write(self, name, value):
        data = json.dumps(value, sort_keys=True).encode()
        (self.root / name).write_bytes(data)
        return 'sha256:' + hashlib.sha256(data).hexdigest()

    def run_alias(self, mode):
        environment = dict(os.environ, ALIAS_FIXTURE=str(self.root), ALIAS_MODE=mode,
                           PATH=str(self.root / 'bin') + ':' + os.environ['PATH'],
                           LOCAL_PUBLICATION=self.publication.name, IMAGE_PROFILE='test',
                           MISO_REGISTRY_USERNAME='fixture', MISO_REGISTRY_PASSWORD='fixture')
        return subprocess.run(['/bin/bash', str(self.root / 'ci/publish-image-aliases.sh')],
                              env=environment, capture_output=True, text=True, timeout=30)

    def count(self, name):
        path = self.root / name
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_stale_previous_digest_becomes_visible(self):
        result = self.run_alias('stale')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.count('tags'), 1)
        self.assertEqual(self.count('sleeps'), 2)
        self.assertTrue((self.publication / 'aliases.json').exists())

    def test_new_alias_becomes_visible(self):
        result = self.run_alias('missing')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.count('tags'), 1)
        self.assertEqual(self.count('sleeps'), 2)

    def test_persistent_old_digest_fails_without_receipt(self):
        result = self.run_alias('persistent')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / 'post-reads').read_text(), '7')
        self.assertEqual(self.count('tags'), 1)
        self.assertFalse((self.publication / 'aliases.json').exists())

    def test_conflicting_digest_fails_immediately(self):
        result = self.run_alias('conflict')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.count('sleeps'), 0)
        self.assertFalse((self.publication / 'aliases.json').exists())

    def test_current_alias_is_not_retagged(self):
        result = self.run_alias('unchanged')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.count('tags'), 0)
        self.assertEqual(self.count('sleeps'), 0)


if __name__ == '__main__':
    unittest.main()
