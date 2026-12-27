import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from xml.dom import minidom


def prepare_android(configuration, config, output):
    data = configuration.with_name('android-packages.xml').read_bytes()
    assert hashlib.sha256(data).hexdigest() == config['androidMetadataSHA256']
    document = minidom.parseString(data)
    root = document.documentElement
    generated = []
    for item in config['android']:
        packages = [p for p in root.getElementsByTagName('localPackage')
                    if p.getAttribute('path') == item['identifier']]
        assert len(packages) == 1
        package = packages[0]
        revision = package.getElementsByTagName('revision')[0]
        fields = [revision.getElementsByTagName(part) for part in ('major', 'minor', 'micro')]
        actual = tuple(int(field[0].firstChild.nodeValue) if field else 0 for field in fields)
        assert actual == tuple(int(part) for part in (item['revision'].split('.') + ['0', '0'])[:3])
        installed = document.cloneNode(deep=True)
        for other in list(installed.documentElement.getElementsByTagName('localPackage')):
            if other.getAttribute('path') != item['identifier']:
                installed.documentElement.removeChild(other)
        path = item['archive'] + '.package.xml'
        (output / path).write_bytes(installed.toxml(encoding='UTF-8'))
        generated.append(path)
    return generated


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def fingerprint(path):
    assert path.is_file() and not path.is_symlink()
    value = path.stat()
    return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('configuration', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--artifact')
    parser.add_argument('--reuse', type=Path)
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    config = json.loads(args.configuration.read_text())
    assert config['schemaVersion'] == 1
    configuration_sha = hashlib.sha256(args.configuration.read_bytes()).hexdigest()
    if args.verify:
        receipt = json.loads((args.output / 'prepared.json').read_text())
        assert receipt['configurationSHA256'] == configuration_sha and receipt['archivesVerified']
        assert (args.output / 'tools.json').read_bytes() == args.configuration.read_bytes()
        for item in config['files']:
            assert fingerprint(args.output / item['path']) == receipt['files'][item['path']]
        for name, expected in receipt['generated'].items():
            assert fingerprint(args.output / name) == expected
        assert subprocess.check_output(['git', '-C', str(args.output / 'flutter'), 'rev-parse', 'HEAD'],
                                       text=True).strip() == config['flutter']['frameworkRevision']
        assert not subprocess.check_output(['git', '-C', str(args.output / 'flutter'), 'status', '--porcelain'])
        print(json.dumps(dict(configurationSHA256=configuration_sha, archivesVerified=True)))
        return
    assert args.artifact
    reuse = json.loads(args.reuse.read_text()) if args.reuse else {}
    args.output.mkdir(parents=True)
    shutil.copyfile(args.configuration, args.output / 'tools.json')
    for item in config['files']:
        relative = Path(item['path'])
        assert not relative.is_absolute() and '..' not in relative.parts
        assert re.fullmatch('[0-9a-f]{64}', item['sha256'])
        destination = args.output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        original = reuse.get('files', {}).get(item['sha256'])
        if original:
            original = Path(original)
            assert original.is_file() and not original.is_symlink()
            assert original.stat().st_size == item['bytes']
            run('/bin/cp', '-c', str(original), str(destination))
            digest = hashlib.sha256()
            with destination.open('rb') as stream:
                for chunk in iter(lambda: stream.read(4 << 20), b''):
                    digest.update(chunk)
            assert digest.hexdigest() == item['sha256'], relative
        else:
            environment = dict(os.environ, NATIVE_TOOL_URL=item['url'])
            run(args.artifact, 'fetch', '--url-env', 'NATIVE_TOOL_URL', '--output', str(destination),
                '--sha256', item['sha256'], '--size', str(item['bytes']), '--timeout', '3600',
                env=environment)
    flutter = args.output / 'flutter'
    revision = config['flutter']['frameworkRevision']
    assert re.fullmatch('[0-9a-f]{40}', revision)
    if reuse.get('flutter'):
        run('git', 'clone', '--no-hardlinks', '--no-checkout', reuse['flutter'], str(flutter))
    else:
        run('git', 'init', str(flutter))
        run('git', '-C', str(flutter), 'remote', 'add', 'origin', 'https://github.com/flutter/flutter.git')
        run('git', '-C', str(flutter), 'fetch', '--depth=1', 'origin', revision)
        run('git', '-C', str(flutter), 'fetch', '--depth=1', 'origin',
            'refs/tags/' + config['flutter']['frameworkVersion'] + ':refs/tags/' + config['flutter']['frameworkVersion'])
    assert subprocess.check_output(['git', '-C', str(flutter), 'rev-parse',
        config['flutter']['frameworkVersion'] + '^{commit}'], text=True).strip() == revision
    run('git', '-C', str(flutter), 'checkout', '--detach', revision)
    run('git', '-C', str(flutter), 'remote', 'set-url', 'origin', 'https://github.com/flutter/flutter.git')
    run('git', '-C', str(flutter), 'branch', '-f', 'stable', revision)
    run('git', '-C', str(flutter), 'checkout', 'stable')
    generated = prepare_android(args.configuration, config, args.output)
    run('/usr/bin/tar', '-cf', str(args.output / 'flutter.tar'), '-C', str(args.output), 'flutter')
    generated.append('flutter.tar')
    receipt = dict(configurationSHA256=configuration_sha,
                   files={item['path']: fingerprint(args.output / item['path']) for item in config['files']},
                   generated={name: fingerprint(args.output / name) for name in generated},
                   archivesVerified=True, flutterRevision=revision)
    (args.output / 'prepared.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(dict(configurationSHA256=configuration_sha, files=len(config['files']), archivesVerified=True)))


if __name__ == '__main__':
    main()
