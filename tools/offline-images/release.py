#!/usr/bin/env python3
"""Prepare immutable, credential-free contexts and describe offline image archives."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

PDF_REMOVAL_SHA = '7ebd3438f3c8c9e1fcc0e819b4d33430e0fdfb32'


def git(source, *args):
    return subprocess.check_output(['git', '-C', str(source), *args], text=True).strip()


def verify_sha(sha):
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Expected a full lowercase commit SHA')


def prepare(source, tooling, component, sha, context):
    verify_sha(sha)
    if component not in {'backend', 'frontend'}:
        raise ValueError('Unknown component')
    if git(source, 'rev-parse', 'HEAD') != sha:
        raise ValueError('Source checkout differs from requested SHA')
    for first, last in ((PDF_REMOVAL_SHA, sha), (sha, 'refs/remotes/origin/main')):
        subprocess.run(['git', '-C', str(source), 'merge-base', '--is-ancestor', first, last], check=True)
    if context.exists():
        raise ValueError('Use a new empty context path')
    context.mkdir(parents=True)
    # Only committed content: no working-copy .env, credentials or .git directory.
    raw = subprocess.check_output(['git', '-C', str(source), 'archive', sha, component])
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.parts[0] != component or '..' in path.parts or path.is_absolute():
                raise ValueError('Unsafe archive path')
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError('Symlinks and special files are not allowed in release contexts')
            target = context.joinpath(*path.parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.extractfile(member).read())
            target.chmod(0o755 if member.mode & 0o111 else 0o644)
    if (context / 'Dockerfile.dockerignore').exists():
        raise ValueError('Dockerfile-specific ignore would override the release allowlist')
    # PR201 predates these allowlists. Always apply the reviewed workflow revision.
    (context / '.dockerignore').write_bytes((tooling / component / '.dockerignore').read_bytes())
    if component == 'backend':
        requirements = (context / 'requirements.txt').read_text().lower()
        dockerfile = (context / 'Dockerfile').read_text().lower()
        if 'playwright' in requirements or 'chromium' in dockerfile:
            raise ValueError('Runtime browser dependency remains')
        if (context / 'app/routers/report_pdf.py').exists() or (context / 'app/services/report_pdf.py').exists():
            raise ValueError('PDF renderer remains')
    else:
        if not (context / 'package-lock.json').is_file():
            raise ValueError('Frontend lockfile is required')
        for path in (context / 'src').rglob('*'):
            if path.is_file() and path.suffix in {'.ts', '.tsx'} and '/reports/pdf' in path.read_text():
                raise ValueError('Frontend PDF request remains')
    print(f'Prepared {component} at {sha}; context={context}')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def receipt(component, sha, tooling_sha, image, package):
    verify_sha(sha)
    verify_sha(tooling_sha)
    inspected = json.loads(subprocess.check_output(['docker', 'image', 'inspect', image], text=True))[0]
    if (inspected['Os'], inspected['Architecture']) != ('linux', 'amd64'):
        raise ValueError('Expected linux/amd64 image')
    if inspected['Config']['Labels']['org.opencontainers.image.revision'] != sha:
        raise ValueError('Image source label differs')
    archive = package / f'sales-{component}-{sha}-linux-amd64.tar.gz'
    with gzip.open(archive, 'rb') as stream:
        tar_bytes = 0
        while chunk := stream.read(1024 * 1024):
            tar_bytes += len(chunk)
    data = {
        'source_sha': sha, 'build_tooling_sha': tooling_sha,
        'component': component, 'platform': 'linux/amd64', 'image_tag': image,
        'image_id': inspected['Id'], 'image_size_bytes': inspected['Size'],
        'archive': archive.name, 'archive_sha256': digest(archive),
        'archive_bytes': archive.stat().st_size, 'uncompressed_docker_save_bytes': tar_bytes,
        'vite_base_path': '/vr/sales/' if component == 'frontend' else None,
        'size_note': 'Virtual image size is not a guaranteed docker load peak; allow temporary layers and keep old images.',
    }
    metadata = package / 'receipt.json'
    metadata.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    (package / 'SHA256SUMS').write_text(''.join(f'{digest(path)}  {path.name}\n' for path in (archive, metadata)))
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='operation', required=True)
    prep = subs.add_parser('prepare')
    for name in ('source', 'tooling', 'context'):
        prep.add_argument('--' + name, type=Path, required=True)
    prep.add_argument('--component', choices=('backend', 'frontend'), required=True)
    prep.add_argument('--sha', required=True)
    output = subs.add_parser('receipt')
    output.add_argument('--component', choices=('backend', 'frontend'), required=True)
    output.add_argument('--sha', required=True)
    output.add_argument('--tooling-sha', required=True)
    output.add_argument('--image', required=True)
    output.add_argument('--package', type=Path, required=True)
    args = vars(parser.parse_args())
    operation = args.pop('operation')
    globals()[operation](**args)


if __name__ == '__main__':
    main()
