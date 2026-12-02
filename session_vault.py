"""Local session streams. DPAPI binds every encrypted chunk to the Windows user."""
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import win32crypt

class Vault:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / 'sessions.sqlite3'
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY, session TEXT NOT NULL, stream TEXT NOT NULL, payload BLOB NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS stream_order ON chunks(session,stream,id)')

    def put(self, session, stream, data, replace=False):
        blob = win32crypt.CryptProtectData(data, None, None, None, None, 1)
        with closing(sqlite3.connect(self.db)) as db, db:
            if replace:
                db.execute('DELETE FROM chunks WHERE session=? AND stream=?',(session,stream))
            db.execute('INSERT INTO chunks(session,stream,payload) VALUES (?,?,?)',(session,stream,blob))

    def query(self, sql, values):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql,values).fetchall()

    def sessions(self):
        return [x[0] for x in self.query("SELECT DISTINCT session FROM chunks WHERE stream='metadata.json' ORDER BY session DESC LIMIT 100",())]

class ChunkWriter(io.StringIO):
    def __init__(self,node):
        super().__init__()
        self.node=node
        self.first=True
    def write(self,s):
        n=super().write(s)
        if self.tell()>=65536:
            self.flush()
        return n
    def flush(self):
        if self.tell() or self.first:
            self.node.store.put(self.node.session,self.node.key,self.getvalue().encode())
            self.seek(0)
            self.truncate()
            self.first=False
    def close(self):
        if not self.closed:
            self.flush()
        super().close()

class SessionStream:
    def __init__(self,store,session,key=''):
        self.store,self.session,self.key=store,session,key
    def __truediv__(self, part):
        return SessionStream(self.store,self.session,'/'.join(filter(None,[self.key,str(part)])))
    @property
    def name(self):
        return self.key.split('/')[-1] if self.key else self.session
    def __str__(self):
        return str(self.store.root/self.session/self.key)
    def mkdir(self,**kwargs):
        pass  # Directories are implicit in stream names.
    def exists(self):
        return bool(self.store.query('SELECT 1 FROM chunks WHERE session=? AND stream=? LIMIT 1',(self.session,self.key)))
    is_file=exists
    def read_bytes(self):
        rows=self.store.query('SELECT payload FROM chunks WHERE session=? AND stream=? ORDER BY id',(self.session,self.key))
        if not rows: raise FileNotFoundError(self.key)
        return b''.join(win32crypt.CryptUnprotectData(row[0],None,None,None,1)[1] for row in rows)
    def read_text(self,encoding='utf-8'):
        return self.read_bytes().decode(encoding)
    def write_text(self,text,encoding='utf-8'):
        self.store.put(self.session,self.key,text.encode(encoding),replace=True)
    def open(self,mode='r',encoding='utf-8',newline=None):
        if mode=='x':
            if self.exists():raise FileExistsError(self.key)
            return ChunkWriter(self)
        if mode!='r':raise ValueError(mode)
        return io.StringIO(self.read_text(encoding),newline=newline)
    def replace(self,target):
        with closing(sqlite3.connect(self.store.db)) as db, db:
            db.execute('DELETE FROM chunks WHERE session=? AND stream=?',(self.session,target.key))
            db.execute('UPDATE chunks SET stream=? WHERE session=? AND stream=?',(target.key,self.session,self.key))
    def export(self,archive):
        for key, in self.store.query('SELECT DISTINCT stream FROM chunks WHERE session=?',(self.session,)):
            archive.writestr(self.session+'/'+key,(self/key).read_bytes())
