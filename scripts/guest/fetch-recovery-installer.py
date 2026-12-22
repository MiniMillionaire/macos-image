#!/usr/bin/env python3
import base64
import datetime
import gzip
import hashlib
import io
import json
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def apple_url(value):
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme == 'http':
        value = 'https:' + value[5:]
        parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme != 'https' or parsed.hostname not in
            {'swscan.apple.com', 'swdist.apple.com', 'swcdn.apple.com'}
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError('Recovery inputs must use Apple software-update servers over HTTPS')
    return value


class AppleRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        if urllib.parse.urlsplit(url).scheme != 'https':
            raise ValueError('Apple installer redirects must preserve HTTPS')
        apple_url(url)
        return super().redirect_request(request, response, code, message, headers, url)


def open_url(url, offset=0):
    headers = {'Range': 'bytes=' + str(offset) + '-'} if offset else {}
    opener = urllib.request.build_opener(AppleRedirectHandler())
    response = opener.open(urllib.request.Request(apple_url(url), headers=headers), timeout=60)
    apple_url(response.geturl())
    return response


def metadata(url, limit):
    with open_url(url) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Apple installer metadata exceeds its size limit')
    return data


def package_digest(value):
    if isinstance(value, bytes):
        value = value.hex()
    if not re.fullmatch(r'[0-9a-fA-F]{40}', value):
        value = base64.b64decode(value, validate=True).hex()
    if not re.fullmatch(r'[0-9a-fA-F]{40}', value):
        raise ValueError('Invalid Apple package digest')
    return value.lower()


def find_installer(catalog, version, build):
    products = sorted(catalog['Products'].items(),
                      key=lambda item: item[1].get('PostDate', datetime.datetime.min), reverse=True)
    for identifier, product in products:
        packages = [p for p in product.get('Packages', [])
                    if urllib.parse.urlsplit(p.get('URL', '')).path.endswith('/InstallAssistant.pkg')]
        distributions = product.get('Distributions', {})
        distribution = distributions.get('English') or distributions.get('en')
        if len(packages) != 1 or not distribution:
            continue
        document = ET.fromstring(metadata(distribution, 4 * 1024**2))
        auxiliary = document.find('auxinfo/dict')
        if auxiliary is None:
            continue
        identity = plistlib.loads(b'<plist version="1.0">' + ET.tostring(auxiliary) + b'</plist>')
        if (identity.get('VERSION'), identity.get('BUILD')) != (version, build):
            continue
        package = packages[0]
        if not isinstance(package['Size'], int) or not 0 < package['Size'] <= 64 * 1024**3:
            raise ValueError('Invalid Apple installer size')
        return {'target': {'version': version, 'build': build}, 'productID': identifier,
                'url': apple_url(package['URL']), 'bytes': package['Size'],
                'tocSHA1': package_digest(package['Digest']), 'distributionURL': apple_url(distribution),
                'integrityURL': apple_url(package['IntegrityDataURL']),
                'integrityBytes': package['IntegrityDataSize']}
    raise ValueError('Apple has no full installer matching ' + version + ' (' + build + ')')


def integrity_chunks(package):
    if not isinstance(package['integrityBytes'], int) or not 68 < package['integrityBytes'] <= 1024**2:
        raise ValueError('Invalid Apple integrity metadata size')
    data = metadata(package['integrityURL'], 1024**2)
    if len(data) != package['integrityBytes']:
        raise ValueError('Apple integrity metadata size differs from the catalog')
    magic, size, version, method, signature, count, offset, end = struct.unpack('<4sIBBBxQQQ', data[:36])
    if ((magic, size, version, method, signature, offset) != (b'CNKL', 36, 1, 1, 2, 36)
            or not 0 < count <= 32768 or end != 36 + count * 36 or len(data) != end + 32
            or hashlib.sha256(data[:end]).digest() != data[end:]):
        raise ValueError('Invalid Apple package integrity metadata')
    chunks = [struct.unpack_from('<I32s', data, 36 + index * 36) for index in range(count)]
    if any(not 0 < size <= 64 * 1024**2 for size, _ in chunks) or sum(size for size, _ in chunks) != package['bytes']:
        raise ValueError('Apple integrity chunks differ from the package size')
    return chunks, hashlib.sha256(data).hexdigest()


class PackageVerifier:
    def __init__(self, chunks):
        self.chunks = chunks
        self.index = 0
        self.remaining = chunks[0][0]
        self.chunk_digest = hashlib.sha256()
        self.digest = hashlib.sha256()

    def update(self, data):
        self.digest.update(data)
        while data:
            if self.index == len(self.chunks):
                raise ValueError('Installer exceeds its integrity chunk list')
            size = min(len(data), self.remaining)
            self.chunk_digest.update(data[:size])
            data = data[size:]
            self.remaining -= size
            if self.remaining == 0:
                if self.chunk_digest.digest() != self.chunks[self.index][1]:
                    raise ValueError('Installer integrity chunk failed: ' + str(self.index))
                self.index += 1
                if self.index < len(self.chunks):
                    self.remaining = self.chunks[self.index][0]
                    self.chunk_digest = hashlib.sha256()


def verify_toc(path, expected):
    with path.open('rb') as stream:
        header = stream.read(28)
        if len(header) != 28:
            raise ValueError('Truncated Apple installer header')
        magic, size, version, compressed, expanded, algorithm = struct.unpack('>4sHHQQI', header)
        if ((magic, size, version, algorithm) != (b'xar!', 28, 1, 1)
                or not 0 < compressed <= 16 * 1024**2 or not 0 < expanded <= 64 * 1024**2):
            raise ValueError('Invalid Apple installer archive header')
        toc = stream.read(compressed)
    if len(toc) != compressed or hashlib.sha1(toc).hexdigest() != expected:
        raise ValueError('Installer table of contents does not match the Apple catalog')


def download(package, directory):
    chunks, integrity_digest = integrity_chunks(package)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('Installer cache must not be a symbolic link')
    destination = directory / 'InstallAssistant.pkg'
    partial = directory / 'InstallAssistant.pkg.part'
    current = destination if destination.exists() else partial
    verifier = PackageVerifier(chunks)
    offset = 0
    if current.exists():
        if current.is_symlink() or not current.is_file():
            raise ValueError('Invalid cached installer')
        if current.stat().st_size > package['bytes']:
            raise ValueError('Cached installer exceeds the Apple catalog size')
        with current.open('rb') as stream:
            while chunk := stream.read(4 * 1024**2):
                offset += len(chunk)
                verifier.update(chunk)
    if offset > package['bytes'] or destination.exists() and offset != package['bytes']:
        raise ValueError('Cached installer size differs from the Apple catalog')
    if shutil.disk_usage(directory).free < package['bytes'] - offset + 1024**3:
        raise ValueError('Insufficient space for the recovery installer')
    reported = offset // 1024**3
    for attempt in range(3):
        if offset == package['bytes']:
            break
        try:
            with open_url(package['url'], offset) as response, partial.open('ab') as output:
                if offset and (response.status != 206 or
                               not response.headers.get('Content-Range', '').startswith('bytes ' + str(offset) + '-')):
                    raise ValueError('Apple did not honor the installer resume offset')
                while chunk := response.read(4 * 1024**2):
                    if offset + len(chunk) > package['bytes']:
                        raise ValueError('Installer exceeds the Apple catalog size')
                    output.write(chunk)
                    verifier.update(chunk)
                    offset += len(chunk)
                    if offset // 1024**3 > reported:
                        reported = offset // 1024**3
                        print('Verified download: ' + str(offset) + ' / ' + str(package['bytes']) + ' bytes', flush=True)
        except (OSError, urllib.error.URLError):
            if attempt == 2:
                raise
        if offset != package['bytes']:
            time.sleep(1)
    if (offset != package['bytes'] or current.stat().st_size != package['bytes']
            or verifier.index != len(chunks)):
        raise ValueError('Installer does not match the Apple catalog size and integrity chunks')
    verify_toc(current, package['tocSHA1'])
    if current != destination:
        partial.replace(destination)
    return destination, verifier.digest.hexdigest(), {'chunks': len(chunks), 'sha256': integrity_digest}


def verify_signature(package):
    signature = subprocess.check_output(['/usr/sbin/pkgutil', '--check-signature', str(package)], text=True)
    if not re.search(r'^\s*Status: (?:signed Apple Software|signed by a certificate trusted by (?:macOS|Mac OS X))\s*$', signature, re.M):
        raise ValueError('Apple installer package signature is not trusted')
    for index, name in enumerate(('Software Update', 'Apple Software Update Certification Authority', 'Apple Root CA'), 1):
        if not re.search(r'^\s*' + str(index) + r'\. ' + re.escape(name) + r'\s*$', signature, re.M):
            raise ValueError('Installer is not signed by the Apple software-update certificate chain')
    return signature


def main():
    version, build, output = sys.argv[1:]
    if not re.fullmatch(r'\d+\.\d+(?:\.\d+)?', version) or not re.fullmatch(r'\d+[A-Z]\d+[a-z]?', build):
        raise ValueError('Invalid recovery installer target')
    seeds = plistlib.loads(Path('/System/Library/PrivateFrameworks/Seeding.framework/Versions/A/Resources/SeedCatalogs.plist').read_bytes())
    catalog_url = apple_url(seeds['DeveloperSeed'])
    compressed = metadata(catalog_url, 64 * 1024**2)
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as archive:
        expanded = archive.read(256 * 1024**2 + 1)
    if len(expanded) > 256 * 1024**2:
        raise ValueError('Expanded Apple catalog exceeds its size limit')
    catalog = plistlib.loads(expanded)
    package = find_installer(catalog, version, build)
    print('Selected Apple installer ' + package['productID'] + ': ' + version + ' (' + build + ')', flush=True)
    directory = Path(output)
    path, digest, integrity = download(package, directory)
    signature = verify_signature(path)
    receipt = dict(package, sha256=digest, catalogURL=catalog_url, integrity=integrity,
                   applePackageSignatureVerified=True)
    (directory / 'signature.log').write_text(signature)
    (directory / 'receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
