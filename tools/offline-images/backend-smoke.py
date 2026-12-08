"""Offline image check only. No lifespan, database connection, migration or worker."""
import importlib.util
import io
import os
import shutil
from openpyxl import Workbook, load_workbook
from app.main import app

assert os.geteuid() == 10001, 'Backend must keep app UID 10001'
assert shutil.which('chromium') is None
assert shutil.which('chromium-browser') is None
assert importlib.util.find_spec('playwright') is None
paths = app.openapi()['paths']
assert '/api/reports/pdf' not in paths
for path in ('/api/health', '/api/sales', '/api/imports', '/api/reports/product-sales/export',
             '/api/reports/product-analytics/export', '/api/reports/category-analytics/export/xlsx'):
    assert path in paths, path
book = Workbook()
book.active.append(['Excel remains available', 123])
output = io.BytesIO()
book.save(output)
output.seek(0)
assert load_workbook(output).active['B1'].value == 123
print('Offline backend smoke: UID10001, API/Excel present, PDF/Chromium/Playwright absent')
