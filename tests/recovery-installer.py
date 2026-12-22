import base64
import hashlib
import importlib.util
import io
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch

source = Path(__file__).resolve().parents[1] / 'scripts/guest/fetch-recovery-installer.py'
spec = importlib.util.spec_from_file_location('recovery_installer', source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Response(io.BytesIO):
    def __init__(self, content, offset=0):
        super().__init__(content)
        self.status = 206 if offset else 200
        self.headers = {'Content-Range': 'bytes ' + str(offset) + '-99/100'}


class RecoveryInstallerTests(unittest.TestCase):
    def package(self, content=b'Apple installer fixture'):
        return {'url': 'https://swcdn.apple.com/InstallAssistant.pkg',
                'bytes': len(content), 'sha1': hashlib.sha1(content).hexdigest()}

    def distribution(self, version, build):
        data = plistlib.dumps({'VERSION': version, 'BUILD': build}).decode()
        dictionary = data[data.index('<dict>'):data.index('</dict>') + 7]
        return ('<installer-gui-script><auxinfo>' + dictionary + '</auxinfo></installer-gui-script>').encode()

    def test_exact_build_selection(self):
        catalog = {'Products': {name: {'Packages': [dict(self.package(), URL=self.package()['url'], Size=23,
                                                       Digest=bytes.fromhex(self.package()['sha1']))],
                                      'Distributions': {'English': 'https://swdist.apple.com/' + name}}
                                for name in ('wrong-build', 'matching-build')}}
        documents = {url: self.distribution('27.4', build) for url, build in (
            ('https://swdist.apple.com/wrong-build', '26D5035g'),
            ('https://swdist.apple.com/matching-build', '26D5036g'))}
        with patch.object(module, 'metadata', side_effect=lambda url, limit: documents[url]):
            result = module.find_installer(catalog, '27.4', '26D5036g')
            self.assertEqual(result['productID'], 'matching-build')
            with self.assertRaises(ValueError):
                module.find_installer(catalog, '27.4', '26D5037g')

    def test_apple_hosts_and_https_redirects(self):
        self.assertEqual(module.apple_url('http://swcdn.apple.com/file'), 'https://swcdn.apple.com/file')
        for url in ('https://example.com/file', 'https://swcdn.apple.com@example.com/file',
                    'https://swcdn.apple.com:80/file'):
            with self.assertRaises(ValueError):
                module.apple_url(url)
        with self.assertRaises(ValueError):
            module.AppleRedirectHandler().redirect_request(None, None, 302, '', {}, 'http://swcdn.apple.com/file')

    def test_catalog_digest_encodings(self):
        digest = hashlib.sha1(b'fixture').digest()
        for value in (digest, digest.hex(), base64.b64encode(digest).decode()):
            self.assertEqual(module.package_digest(value), digest.hex())

    def test_download_and_resume_without_redownloading_prefix(self):
        content = b'Apple installer fixture'
        offsets = []

        def response(url, offset):
            offsets.append(offset)
            return Response(content[:5] if offset == 0 else content[offset:], offset)

        with tempfile.TemporaryDirectory() as folder, patch.object(module, 'open_url', side_effect=response), \
                patch.object(module.time, 'sleep'):
            path, digest = module.download(self.package(content), Path(folder))
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(digest, hashlib.sha256(content).hexdigest())
            self.assertEqual(offsets, [0, 5])

    def test_existing_partial_is_resumed(self):
        content = b'Apple installer fixture'
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'InstallAssistant.pkg.part').write_bytes(content[:7])
            with patch.object(module, 'open_url', return_value=Response(content[7:], 7)) as opened:
                path, _ = module.download(self.package(content), Path(folder))
            self.assertEqual(path.read_bytes(), content)
            opened.assert_called_once_with(self.package()['url'], 7)

    def test_corrupt_package_is_not_promoted(self):
        content = b'Apple installer fixture'
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(module, 'open_url', return_value=Response(b'X' * len(content))):
            with self.assertRaises(ValueError):
                module.download(self.package(content), Path(folder))
            self.assertFalse((Path(folder) / 'InstallAssistant.pkg').exists())

    def test_signature_requires_trusted_apple_update_chain(self):
        signature = ('Status: signed by a certificate trusted by macOS\n'
                     '  1. Software Update\n  2. Apple Software Update Certification Authority\n  3. Apple Root CA\n')
        for output, accepted in ((signature, True), (signature.replace('Software Update\n', 'Developer ID Installer\n'), False),
                                 (signature.replace('trusted by macOS', 'not trusted by macOS'), False)):
            with patch.object(module.subprocess, 'check_output', return_value=output):
                if accepted:
                    self.assertEqual(module.verify_signature(Path('fixture.pkg')), output)
                else:
                    with self.assertRaises(ValueError):
                        module.verify_signature(Path('fixture.pkg'))


if __name__ == '__main__':
    unittest.main()
