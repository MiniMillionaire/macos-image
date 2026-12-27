import json
import os
from pathlib import Path
import plistlib
import subprocess
import xml.etree.ElementTree as ET

work = Path('/private/tmp/macos-image-components')
out = work / 'cloud'
out.mkdir()
configuration = json.loads((work / 'xcode.json').read_text())
tools = json.loads((work / 'tools.json').read_text()) if (work / 'tools.json').exists() else None
version = configuration['version']
build = configuration['build']
application = Path('/Applications') / ('Xcode_' + version + '.app')

def command(*args):
    return subprocess.check_output(args, text=True).strip()

def write(name, value):
    (out / name).write_text(json.dumps(value, indent=2) + '\n')

assert command('xcodebuild', '-version') == 'Xcode ' + version + '\nBuild version ' + build
sdks = []
platforms = {'macosx': None, 'iphoneos': 'iOS', 'iphonesimulator': 'iOS',
             'watchos': 'watchOS', 'watchsimulator': 'watchOS', 'appletvos': 'tvOS',
             'appletvsimulator': 'tvOS', 'xros': 'visionOS', 'xrsimulator': 'visionOS'}
prefs_result = subprocess.run(['defaults', 'export', 'com.apple.dt.Xcode', '-'], capture_output=True)
prefs = plistlib.loads(prefs_result.stdout) if prefs_result.returncode == 0 else {}
for sdk, platform in platforms.items():
    selected = platform is None or platform in configuration['platforms']
    if sdk in ('iphoneos', 'watchos', 'appletvos', 'xros'):
        prefs['IDEPlatformsFirstLaunchSelected-' + sdk] = selected
    path = Path(command('xcrun', '--sdk', sdk, '--show-sdk-path'))
    relative = path.relative_to(application)
    version = command('xcrun', '--sdk', sdk, '--show-sdk-version')
    sdks.append(dict(name=sdk, path=str(relative), version=version))
    if sdk == 'macosx' or sdk in ('iphoneos', 'watchos', 'appletvos', 'xros'):
        with (path / 'System/Library/CoreServices/SystemVersion.plist').open('rb') as stream:
            build = plistlib.load(stream)['ProductBuildVersion']
        key = 'IDEPlatformsFirstLaunchPresentedSDKVersions-' + sdk
        prefs[key] = sorted(set(prefs.get(key, []) + [build]))
prefs_file = work / 'xcode-preferences.plist'
prefs_file.write_bytes(plistlib.dumps(prefs))
subprocess.run(['defaults', 'import', 'com.apple.dt.Xcode', str(prefs_file)], check=True)
write('archive.json', dict(configuration=configuration, application=dict(sdks=sdks), preservesXcodeBundle=True,
                          method='native-installed-application'))
write('runtime-requirements.json', json.loads((work / 'requirements.json').read_text()))
cask_names = ['codex', 'kiro-cli', 'claude-code']
if tools:
    cask_names = ['macos-image/tools/' + name for name in cask_names]
casks = json.loads(command('env', '-u', 'HOMEBREW_NO_INSTALL_FROM_API', 'brew', 'info', '--json=v2', '--cask', *cask_names))['casks']
items = []
for cask in casks:
    installed = cask['installed']
    if isinstance(installed, list):
        assert len(installed) == 1
        installed = installed[0]
    assert isinstance(installed, str) and installed
    items.append(dict(cask=dict(token=cask['token'], version=installed)))
write('prepare-casks.json', dict(items=items, method='native-installed-receipts'))
gems = json.loads(command('ruby', '-rjson', '-e',
    'puts %w[bundler cocoapods fastlane xcpretty].map { |n| s=Gem::Specification.find_by_name(n); {name:s.name,version:s.version.to_s} }.to_json'))
write('gems.json', dict(packages=gems, method='native-installed-receipts'))
write('prepare-tuist.json', dict(formula=dict(version=command('tuist', 'version'))))
sim = json.loads(command('brew', 'info', '--json=v2', 'wix/brew/applesimutils'))['formulae'][0]['installed']
assert len(sim) == 1
write('prepare-simulator-tools.json', dict(formula=dict(version=sim[0]['version'])))
flutter = json.loads(command('flutter', '--version', '--machine'))
write('prepare-flutter.json', dict(version={k: flutter[k] for k in
    ('channel', 'dartSdkVersion', 'engineRevision', 'frameworkRevision', 'frameworkVersion')}))
android = Path(os.environ['ANDROID_HOME'])
packages = []
for package in android.rglob('package.xml'):
    document = ET.parse(package).getroot()
    local = next(element for element in document.iter() if element.tag.split('}')[-1] == 'localPackage')
    revision = local.find('revision')
    fields = [revision.findtext(part) for part in ('major', 'minor', 'micro')]
    value = '.'.join(field for field in fields if field is not None)
    packages.append(dict(identifier=local.attrib['path'], revision=value))
assert any(p['identifier'] == 'platform-tools' for p in packages)
assert any(p['identifier'].startswith('ndk;') for p in packages)
write('prepare-android.json', dict(selection=dict(packages=packages),
                                   method='pinned-archives' if tools else 'native-sdkmanager'))
if tools:
    assert {item['cask']['token']: item['cask']['version'] for item in items} == {
        item['token']: item['version'] for item in tools['casks']}
    for item in tools['gems']:
        assert command('ruby', '-rrubygems', '-e',
                       'print Gem::Specification.find_by_name(ARGV[0], ARGV[1]).version',
                       item['name'], item['version']) == item['version']
    assert command('tuist', 'version') == tools['tuistVersion']
    assert all(flutter[key] == value for key, value in tools['flutter'].items())
    actual = {item['identifier']: item['revision'] for item in packages}
    expected = {item['identifier']: item['revision'] for item in tools['android']}
    normalize = lambda value: tuple(int(part) for part in (value.split('.') + ['0', '0'])[:3])
    assert set(actual) == set(expected)
    assert all(normalize(actual[key]) == normalize(value) for key, value in expected.items())
    write('native-tool-pins.json', dict(verified=True, configuration=tools))
write('native-provenance.json', dict(method='native-package-managers',
    xcode=command('xcodebuild', '-version'), homebrew=command('brew', '--version'),
    formulae=json.loads(command('brew', 'info', '--json=v2', '--installed'))))
