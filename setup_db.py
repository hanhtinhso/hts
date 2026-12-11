import os
from app import init_erp

pw = os.environ.get('HTS_ADMIN_PASSWORD', '')
if pw and len(pw) < 12:
    raise SystemExit('HTS_ADMIN_PASSWORD must be at least 12 characters if set.')

init_erp()
print('Database initialized.')