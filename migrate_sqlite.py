import sqlite3, sys, shutil
from pathlib import Path
from app import db, UPLOAD, init_erp
if len(sys.argv)!=3: raise SystemExit('Usage: python migrate_sqlite.py /path/repair_shop.db /path/uploads')
src=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True); src.row_factory=sqlite3.Row
uploads=Path(sys.argv[2]); assert uploads.is_dir()
init_erp(); c=db()
try:
    for t in ('jobs','photos','products','sales'):
        if c.execute('SELECT COUNT(*) n FROM '+t).fetchone()['n']: raise RuntimeError('Target must be empty: '+t)
    for t in ('settings','staff','jobs','photos'):
        if t in ('settings','staff'): c.execute('DELETE FROM '+t)
        rows=src.execute('SELECT * FROM '+t).fetchall()
        for r in rows:
            keys=list(r.keys()); c.execute('INSERT INTO '+t+' ('+','.join('`'+k+'`' for k in keys)+') VALUES ('+','.join('?' for k in keys)+')',tuple(r))
        print(t,len(rows))
    for f in uploads.iterdir():
        if f.is_file(): shutil.copy2(f,UPLOAD/f.name)
    c.commit()
except: c.rollback(); raise
finally: c.close(); src.close()
print('Migration complete. Change the old admin password before public access.')
