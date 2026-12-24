"""Runs inside the Job pod. /snapshot is the clone (read-only), /live the real volume.
argv: inspect|copy RUN_ID path..."""
import json, os, shutil, sqlite3, stat, sys, tempfile, xml.etree.ElementTree as ET
SNAP, LIVE, LIMIT = '/snapshot', '/live', 2 << 30
committing = False
SIDE = ('-wal', '-shm', '-journal')

def fail(msg):
    print('ERROR', msg)
    if not committing: print('NOTHING CHANGED')
    sys.exit(1)

def regular(root, rel):
    """Path under root, refusing '..' and any symlink on the way. None if missing."""
    parts = rel.split('/')
    if any(p in ('', '.', '..') for p in parts): fail(f'bad path {rel!r}')
    cur = root
    for i, p in enumerate(parts):
        cur = os.path.join(cur, p)
        try: m = os.lstat(cur).st_mode
        except FileNotFoundError: return None
        if not (stat.S_ISREG(m) if i == len(parts) - 1 else stat.S_ISDIR(m)):
            fail(f'{rel!r} is not a plain file in plain directories')
    return cur

def is_sqlite(p):
    with open(p, 'rb') as f: return f.read(16) == b'SQLite format 3\0'

def check(p):
    size = os.path.getsize(p)
    with open(p, 'rb') as f: head = f.read(4096)
    if size and not head.strip(b'\0'): return 'BAD: starts with zeros'
    try:
        if is_sqlite(p):
            if size > LIMIT: return 'not checked: too large'
            with tempfile.TemporaryDirectory() as t:
                for s in ('',) + SIDE:
                    if os.path.exists(p + s): shutil.copyfile(p + s, f'{t}/db{s}')
                r = sqlite3.connect(f'{t}/db').execute('pragma quick_check').fetchone()[0]
            return 'ok: sqlite' if r == 'ok' else 'BAD: sqlite damaged'
        if p.endswith(('.xml', '.config')): ET.parse(p); return 'ok: xml'
        if p.endswith('.json'):
            with open(p, 'rb') as f: json.load(f)
            return 'ok: json'
    except Exception as e: return f'BAD: {type(e).__name__}'      # never the content
    return 'BAD: empty' if size == 0 else 'no parser'

def main():
    global committing
    mode, run, paths = sys.argv[1], sys.argv[2], sys.argv[3:]
    if mode == 'inspect' and not paths:
        for n in sorted(os.listdir(SNAP))[:200]:
            s = os.lstat(f'{SNAP}/{n}'); print(json.dumps([n, 'dir' if stat.S_ISDIR(s.st_mode) else s.st_size, int(s.st_mtime), f'{s.st_uid}:{s.st_gid}', oct(stat.S_IMODE(s.st_mode))]))
    if mode == 'inspect' and not paths: print('LISTED ONLY: no file content was checked'); return
    todo = []
    for rel in paths:
        if rel.endswith(SIDE): fail(f'{rel!r} belongs to a database, name the database file itself')
        src = regular(SNAP, rel) or fail(f'{rel!r} is not in the snapshot')
        res = check(src); print(json.dumps([rel, os.path.getsize(src), res]))
        if res.startswith('BAD'): fail(f'{rel!r} is damaged in this snapshot too')
        todo.append((rel, src))
        if is_sqlite(src): todo += [(rel + s, regular(SNAP, rel + s)) for s in SIDE]
    if mode == 'inspect': return
    staged = []
    try:                                                  # stage everything before touching a live file
        for rel, src in dict(todo).items():
            dst, parent = f'{LIVE}/{rel}', os.path.dirname(rel)
            regular(LIVE, rel)
            if not os.path.isdir(f'{LIVE}/{parent}'): fail(f'directory of {rel!r} is missing, use rollback')
            tmp = None
            if src:
                tmp = f'{dst}.restore-{run}'; staged.append((tmp, dst)); st = os.lstat(src)
                shutil.copyfile(src, tmp); os.chown(tmp, st.st_uid, st.st_gid); shutil.copystat(src, tmp)
                with open(tmp, 'rb') as f: os.fsync(f.fileno())
            else: staged.append((None, dst))
    except BaseException:
        for tmp, _ in staged:
            if tmp and os.path.exists(tmp): os.unlink(tmp)
        print('NOTHING CHANGED'); raise
    committing = True; print('WRITING', flush=True)
    for tmp, dst in sorted(staged, key=lambda x: x[0] is not None):   # remove stale -wal/-shm first
        if tmp: os.replace(tmp, dst)
        elif os.path.lexists(dst): os.unlink(dst)
    os.sync(); print('COPIED')
main()
