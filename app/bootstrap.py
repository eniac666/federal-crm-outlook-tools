"""First-start local import, fed through stdin so no host directories are mounted."""
import hashlib
import json
import secrets
import sys
from . import db, importer, retention
from .main import apply_import

def main():
    db.init()
    with db.connect() as c:
        if c.execute('SELECT count(*) FROM records').fetchone()[0]:
            print('Existing CRM preserved. Use Import & reconcile for future register updates.')
            return
    raw=sys.stdin.buffer.read(25*1024*1024+1)
    payload=importer.parse(raw,'opportunity_data.json')
    iid=secrets.token_hex(12)
    with db.connect() as c:
        payload=retention.filter_import(c,payload)
        summary=importer.summarize(c,payload)
        c.execute('INSERT INTO imports(id,filename,digest,payload,summary,status,created_at) VALUES(?,?,?,?,?,?,?)',
            (iid,'opportunity_data.json',hashlib.sha256(raw).hexdigest(),json.dumps(payload),json.dumps(summary),'preview',db.now()))
    result=apply_import(iid)
    print('Imported extraction register:',json.dumps(result['summary']['counts']))
    if summary['warnings']: print('Reference warnings:',len(summary['warnings']),'- review the Import history and source records.')

if __name__=='__main__': main()
