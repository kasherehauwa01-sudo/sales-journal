import gzip
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release', ROOT / 'tools/offline-images/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def test_reject_mutable_or_short_refs(self):
        for value in ('main', '7ebd343', 'A' * 40, 'a' * 40 + '\n'):
            with self.assertRaises(ValueError):
                release.verify_sha(value)

    def test_export_only_commit_and_apply_tooling_ignore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.mkdir()
            def git(*args):
                return subprocess.check_output(['git', '-C', str(source), *args], text=True).strip()
            git('init', '-q')
            git('config', 'user.email', 'test@example.invalid')
            git('config', 'user.name', 'Test')
            backend = source / 'backend'
            backend.mkdir()
            (backend / 'Dockerfile').write_text('FROM python:3.12-slim\n')
            (backend / 'requirements.txt').write_text('openpyxl\n')
            (backend / '.dockerignore').write_text('# unsafe old ignore\n')
            git('add', '.')
            git('commit', '-qm', 'fixture')
            sha = git('rev-parse', 'HEAD')
            git('update-ref', 'refs/remotes/origin/main', sha)
            (backend / '.env').write_text('UNTRACKED_SECRET=not-real\n')
            (backend / 'requirements.txt').write_text('playwright\n')
            with patch.object(release, 'PDF_REMOVAL_SHA', sha):
                release.prepare(source, ROOT, 'backend', sha, root / 'context')
            self.assertFalse((root / 'context/.env').exists())
            self.assertEqual((root / 'context/requirements.txt').read_text(), 'openpyxl\n')
            self.assertEqual((root / 'context/.dockerignore').read_bytes(), (ROOT / 'backend/.dockerignore').read_bytes())
            with self.assertRaises(ValueError):
                release.prepare(source, ROOT, 'backend', 'b' * 40, root / 'wrong')

    def test_receipt_checksums_and_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            sha = 'a' * 40
            archive = package / f'sales-backend-{sha}-linux-amd64.tar.gz'
            content = b'synthetic docker save stream' * 100
            with gzip.open(archive, 'wb') as stream:
                stream.write(content)
            inspected = [{'Os': 'linux', 'Architecture': 'amd64', 'Id': 'sha256:test', 'Size': 1234,
                          'Config': {'Labels': {'org.opencontainers.image.revision': sha}}}]
            with patch.object(release.subprocess, 'check_output', return_value=json.dumps(inspected)):
                release.receipt('backend', sha, 'b' * 40, 'sales-backend:test', package)
            metadata = json.loads((package / 'receipt.json').read_text())
            self.assertEqual(metadata['uncompressed_docker_save_bytes'], len(content))
            self.assertEqual(metadata['archive_bytes'], archive.stat().st_size)
            subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=package, check=True, capture_output=True)
            archive.write_bytes(b'corrupted')
            self.assertNotEqual(subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=package, capture_output=True).returncode, 0)


if __name__ == '__main__':
    unittest.main()
