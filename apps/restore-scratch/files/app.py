"""Writes a counter to config.xml and SQLite every 10 seconds, so a restore is visible in the log."""
import os, sqlite3, sys, time, xml.etree.ElementTree as ET
D, CONF, BREAK, FILL = '/data', '/data/config.xml', int(os.environ['BREAK_AT']), int(os.environ['FILL_AT'])
try: gen = int(ET.parse(CONF).findtext('gen'))
except FileNotFoundError: gen = 0
except ET.ParseError as e: sys.exit(f'CORRUPT config.xml: {e}')
db = sqlite3.connect(f'{D}/app.db', isolation_level=None)
db.execute('pragma journal_mode=wal')
db.execute('create table if not exists t (gen int, at text)')
print('START gen', gen, 'db', db.execute('select count(*), max(gen), max(at) from t').fetchone(),
      db.execute('pragma quick_check').fetchone()[0], 'files', sorted(os.listdir(D)), flush=True)
while True:
    gen += 1
    try:
        with open(CONF + '.new', 'w') as f: f.write(f'<c><gen>{gen}</gen></c>')
        os.replace(CONF + '.new', CONF)
        db.execute('insert into t values (?, ?)', (gen, time.strftime('%FT%TZ', time.gmtime())))
    except (OSError, sqlite3.OperationalError) as e: print('WRITE FAILED', gen, e, flush=True)
    open('/tmp/ready', 'w').close()
    if gen % 6 == 0: print('gen', gen, flush=True)
    if gen == FILL:
        try:
            with open(f'{D}/filler', 'wb', buffering=0) as f:
                while True: f.write(os.urandom(1 << 20))
        except OSError as e: print('FULL', e, flush=True)
    if gen >= BREAK and not os.path.exists(f'{D}/broken-once'):
        open(f'{D}/broken-once', 'w').close()
        with open(CONF, 'wb') as f: f.write(bytes(4096))
        db.close(); os.sync(); sys.exit('config.xml is broken now')
    time.sleep(10)
