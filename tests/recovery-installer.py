import base64
import hashlib
import importlib.util
import io
from pathlib import Path
import plistlib
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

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
    def content(self):
        xml = b'<xar><toc><file>Apple installer fixture</file></toc></xar>'
        toc = zlib.compress(xml)
        return struct.pack('>4sHHQQI', b'xar!', 28, 1, len(toc), len(xml), 1) + toc + b'Apple payload fixture'

    def integrity(self, content):
        chunks = [content[offset:offset + 11] for offset in range(0, len(content), 11)]
        data = struct.pack('<4sIBBBxQQQ', b'CNKL', 36, 1, 1, 2, len(chunks), 36, 36 + len(chunks) * 36)
        data += b''.join(struct.pack('<I32s', len(chunk), hashlib.sha256(chunk).digest()) for chunk in chunks)
        return data + hashlib.sha256(data).digest()

    def package(self, content=None):
        content = content or self.content()
        toc_size = struct.unpack('>Q', content[8:16])[0]
        return {'url': 'https://swcdn.apple.com/InstallAssistant.pkg',
                'bytes': len(content), 'tocSHA1': hashlib.sha1(content[28:28 + toc_size]).hexdigest(),
                'integrityURL': 'https://swcdn.apple.com/InstallAssistant.pkg.integrityDataV1',
                'integrityBytes': len(self.integrity(content))}

    def distribution(self, version, build):
        data = plistlib.dumps({'VERSION': version, 'BUILD': build}).decode()
        dictionary = data[data.index('<dict>'):data.index('</dict>') + 7]
        return ('<installer-gui-script><auxinfo>' + dictionary + '</auxinfo></installer-gui-script>').encode()

    def test_exact_build_selection(self):
        catalog = {'Products': {name: {'Packages': [dict(self.package(), URL=self.package()['url'], Size=23,
                                                       Digest=bytes.fromhex(self.package()['tocSHA1']),
                                                       IntegrityDataURL=self.package()['integrityURL'],
                                                       IntegrityDataSize=self.package()['integrityBytes'])],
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
        content = self.content()
        offsets = []

        def response(url, offset):
            offsets.append(offset)
            return Response(content[:5] if offset == 0 else content[offset:], offset)

        with tempfile.TemporaryDirectory() as folder, patch.object(module, 'open_url', side_effect=response), \
                patch.object(module, 'metadata', return_value=self.integrity(content)), \
                patch.object(module.time, 'sleep'):
            path, digest, integrity = module.download(self.package(content), Path(folder))
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(digest, hashlib.sha256(content).hexdigest())
            self.assertEqual(offsets, [0, 5])
            self.assertEqual(integrity['sha256'], hashlib.sha256(self.integrity(content)).hexdigest())

    def test_existing_partial_is_resumed(self):
        content = self.content()
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'InstallAssistant.pkg.part').write_bytes(content[:7])
            with patch.object(module, 'metadata', return_value=self.integrity(content)), \
                    patch.object(module, 'open_url', return_value=Response(content[7:], 7)) as opened:
                path, _, _ = module.download(self.package(content), Path(folder))
            self.assertEqual(path.read_bytes(), content)
            opened.assert_called_once_with(self.package()['url'], 7)

    def test_corrupt_package_is_not_promoted(self):
        content = self.content()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(module, 'metadata', return_value=self.integrity(content)), \
                patch.object(module, 'open_url', return_value=Response(b'X' * len(content))):
            with self.assertRaises(ValueError):
                module.download(self.package(content), Path(folder))
            self.assertFalse((Path(folder) / 'InstallAssistant.pkg').exists())

    def test_completed_cache_is_verified_without_network_transfer(self):
        content = self.content()
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'InstallAssistant.pkg.part').write_bytes(content)
            with patch.object(module, 'metadata', return_value=self.integrity(content)), \
                    patch.object(module, 'open_url') as opened:
                path, digest, _ = module.download(self.package(content), Path(folder))
            opened.assert_not_called()
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(digest, hashlib.sha256(content).hexdigest())

    def test_catalog_digest_is_the_compressed_toc_digest(self):
        content = self.content()
        self.assertNotEqual(self.package()['tocSHA1'], hashlib.sha1(content).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture.pkg'
            path.write_bytes(content)
            module.verify_toc(path, self.package()['tocSHA1'])
            with self.assertRaises(ValueError):
                module.verify_toc(path, hashlib.sha1(content).hexdigest())
            path.write_bytes(content[:30])
            with self.assertRaises(ValueError):
                module.verify_toc(path, self.package()['tocSHA1'])

    def test_integrity_metadata_corruption_and_size_mismatch(self):
        content = self.content()
        original = self.integrity(content)
        changed = bytearray(original)
        changed[40] ^= 1
        for data in (original[:-1], bytes(changed)):
            with patch.object(module, 'metadata', return_value=data), self.assertRaises(ValueError):
                module.integrity_chunks(self.package(content))
        package = dict(self.package(content), bytes=len(content) + 1)
        with patch.object(module, 'metadata', return_value=original), self.assertRaises(ValueError):
            module.integrity_chunks(package)

    def test_matching_chunks_do_not_override_wrong_catalog_toc(self):
        content = self.content()
        package = dict(self.package(content), tocSHA1='0' * 40)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(module, 'metadata', return_value=self.integrity(content)), \
                patch.object(module, 'open_url', return_value=Response(content)):
            with self.assertRaises(ValueError):
                module.download(package, Path(folder))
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

    def test_native_apple_software_signature_status(self):
        signature = ('Package "InstallAssistant.pkg":\n   Status: signed Apple Software\n'
                     '   Certificate Chain:\n    1. Software Update\n'
                     '    2. Apple Software Update Certification Authority\n    3. Apple Root CA\n')
        with patch.object(module.subprocess, 'check_output', return_value=signature):
            self.assertEqual(module.verify_signature(Path('InstallAssistant.pkg')), signature)
        for changed in (signature.replace('signed Apple Software', 'signed Apple Software (untrusted)'),
                        signature.replace('Software Update\n', 'Developer ID Installer\n')):
            with patch.object(module.subprocess, 'check_output', return_value=changed), self.assertRaises(ValueError):
                module.verify_signature(Path('InstallAssistant.pkg'))


if __name__ == '__main__':
    unittest.main()
