"""Explicit administrator expunging of the live CRM, with reimport suppression.

Backups and external source files are outside this operation. Only opaque deleted
IDs and hashes of redacted strings are retained, never the deleted record bodies.
"""
import hashlib
import json
import re
from collections import Counter
from fastapi import HTTPException, Request
from . import db, importer

DROP = object()


def init(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS expunged_records (
          kind TEXT NOT NULL, id TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(kind,id));
        CREATE TABLE IF NOT EXISTS expunged_strings (
          digest TEXT PRIMARY KEY, replacement TEXT NOT NULL);
    ''')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def rules(c):
    ids={r['id'] for r in c.execute('SELECT id FROM expunged_records')}
    replacements={r['digest']:json.loads(r['replacement']) for r in c.execute('SELECT * FROM expunged_strings')}
    return ids,replacements


def expand_ranges(text):
    def expand(match):
        start,end=int(match[1]),int(match[2])
        if 0 <= end-start <= 1000:
            return '; '.join(f'OPP{i:03d}' for i in range(start,end+1))
        return match[0]
    return re.sub(r'\bOPP(\d+)\s*[-–]\s*(?:OPP)?(\d+)\b',expand,text)


def scrub(value, ids, replacements):
    if isinstance(value,dict):
        if any(value.get(k) in ids for k in ('id','record_id','target_id') if isinstance(value.get(k),str)):
            return DROP
        result={}
        for k,v in value.items():
            if k in ids:continue
            cleaned=scrub(v,ids,replacements)
            if cleaned is not DROP:result[k]=cleaned
        return result
    if isinstance(value,list):
        # A row of an imported worksheet dedicated only to removed opportunities.
        if value and all(not isinstance(v,(list,dict)) for v in value):
            refs=importer.links(expand_ranges(' '.join(map(str,value))))
            if refs and refs <= ids:return DROP
        result=[]
        for item in value:
            cleaned=scrub(item,ids,replacements)
            if cleaned is not DROP:result.append(cleaned)
        return result
    if isinstance(value,str):
        if digest(value) in replacements:return replacements[digest(value)]
        if value in ids:return DROP
        # Expand only a range containing a deleted ID; leave other source text intact.
        expanded=expand_ranges(value)
        if importer.links(expanded)&ids:value=expanded
        if not any(re.search(r'(?<![\w.-])'+re.escape(rid)+r'(?![\w.-])',value) for rid in ids):return value
        for rid in ids:
            value=re.sub(r'(?<![\w.-])'+re.escape(rid)+r'(?![\w.-])','',value)
        value=re.sub(r'(;\s*){2,}','; ',value)
        return value.strip(' ;')
    return value


def filter_import(c,payload):
    ids,replacements=rules(c)
    return scrub(payload,ids,replacements) if ids or replacements else payload


def plan(c,body):
    requested=body.get('opportunity_ids')
    if not isinstance(requested,list) or not requested or len(requested)>500 or any(not isinstance(x,str) for x in requested):
        raise HTTPException(422,'Provide 1 to 500 opportunity IDs.')
    requested=set(requested)
    records={(r['kind'],r['id']):dict(r) for r in c.execute('SELECT * FROM records')}
    if any(('opportunities',rid) not in records for rid in requested):
        raise HTTPException(404,'An opportunity no longer exists. Prepare a fresh preview.')
    merged={key:{**json.loads(row['source']),**json.loads(row['edits'])} for key,row in records.items()}
    for key,row in records.items():
        source,edits=json.loads(row['source']),json.loads(row['edits'])
        if 'refs' in edits:merged[key]['refs']=str(source.get('refs',''))+'; '+str(edits['refs'])
    deleted={('opportunities',rid) for rid in requested}
    for key,r in merged.items():
        links=importer.links(r.get('opportunities'))
        if key[0] in ('contacts','actions') and links and links <= requested:deleted.add(key)
    refs=lambda r:set(re.findall(r'[A-Za-z0-9_-]+',str(r.get('refs',''))))
    candidates=set().union(*(refs(merged[key]) for key in deleted))
    retained_refs=set().union(*(refs(r) for key,r in merged.items() if key not in deleted and key[0]!='sources'))
    deleted.update(('sources',sid) for sid in candidates-retained_refs if ('sources',sid) in records)
    old_ids,replacements=rules(c)
    ids=old_ids|{rid for _,rid in deleted}
    updates=body.get('source_updates',{})
    if not isinstance(updates,dict):raise HTTPException(422,'source_updates must map source IDs to reviewed fields.')
    for sid,fields in updates.items():
        if ('sources',sid) not in records or ('sources',sid) in deleted or not isinstance(fields,dict):
            raise HTTPException(422,'Choose an existing retained source to redact.')
        for field,replacement in fields.items():
            if field not in ('note','title','scope','who') or not isinstance(replacement,str):
                raise HTTPException(422,'Source redactions support text in note, title, scope and who.')
            for part in ('source','edits'):
                original=json.loads(records['sources',sid][part]).get(field)
                if isinstance(original,str) and original!=replacement:replacements[digest(original)]=replacement
    report_ids=body.get('report_ids',[])
    if not isinstance(report_ids,list) or any(not isinstance(x,str) for x in report_ids):raise HTTPException(422,'report_ids must be a list.')
    operations=[]
    def delete(table,key):operations.append(('delete',table,key,{}))
    def update(table,key,values):
        if values:operations.append(('update',table,key,values))
    for key,row in records.items():
        pk={'kind':key[0],'id':key[1]}
        if key in deleted:delete('records',pk);continue
        changes={}
        for col in ('source','edits'):
            original=json.loads(row[col]);cleaned=scrub(original,ids,replacements)
            if cleaned!=original:changes[col]=json.dumps(cleaned,ensure_ascii=False)
        if changes:changes['version']=row['version']+1
        update('records',pk,changes)
    for row in c.execute('SELECT * FROM ai_job_items'):
        key={'job_id':row['job_id'],'record_id':row['record_id']}
        if row['record_id'] in ids:
            if row['status']=='Running':raise HTTPException(409,'Cancel the active assessment before expunging its records.')
            delete('ai_job_items',key)
        else:
            changes={}
            for col in ('input','result'):
                value=json.loads(row[col]) if row[col] else None;clean=scrub(value,ids,replacements)
                if clean!=value:changes[col]=json.dumps(None if clean is DROP else clean)
            update('ai_job_items',key,changes)
    for row in c.execute('SELECT * FROM audit'):
        if row['record_id'] in ids:delete('audit',{'seq':row['seq']});continue
        changes={}
        for col in ('before_json','after_json'):
            value=json.loads(row[col]) if row[col] else None;clean=scrub(value,ids,replacements)
            if clean!=value:changes[col]=json.dumps(None if clean is DROP else clean,ensure_ascii=False)
        update('audit',{'seq':row['seq']},changes)
    for row in c.execute('SELECT * FROM imports'):
        value=json.loads(row['payload']);clean=scrub(value,ids,replacements)
        if clean!=value:
            summary=importer.summarize(c,clean);summary['expunged_content_removed']=True
            update('imports',{'id':row['id']},{'payload':json.dumps(clean,ensure_ascii=False),'summary':json.dumps(summary)})
    for row in c.execute('SELECT * FROM report_runs'):
        value=json.loads(row['payload'])
        if row['id'] in report_ids or scrub(value,ids,replacements)!=value:delete('report_runs',{'id':row['id']})
    for row in c.execute('SELECT * FROM report_profiles'):
        value=json.loads(row['definition'])
        if scrub(value,ids,replacements)!=value:delete('report_profiles',{'id':row['id']})
    # Evidence already attached to a removed pursuit is a separate, explicit scope.
    # Block rather than deleting a possibly shared original document implicitly.
    for row in c.execute('SELECT * FROM intake'):
        proposed=json.loads(row['proposed'] or '{}')
        if row['result_id'] in ids or proposed.get('target_id') in ids:
            raise HTTPException(409,'A linked evidence inbox item needs a separate retention decision before expunging this pursuit.')
    counts=Counter(f'{action}_{table}' for action,table,_,_ in operations)
    token=digest({'operations':operations,'deleted':sorted(deleted),'replacements':replacements,
                  'versions':{rid:records['opportunities',rid]['version'] for rid in requested}})
    return {'token':token,'counts':dict(counts),'deleted_records':[{'kind':k,'id':i} for k,i in sorted(deleted)],
            'backups_modified':False},operations,deleted,replacements


def register(app):
    @app.post('/api/maintenance/expunge/preview')
    async def preview(request:Request):
        body=await request.json()
        if not isinstance(body,dict):raise HTTPException(422,'Expected an object.')
        with db.connect() as c:
            c.execute('BEGIN')
            return plan(c,body)[0]

    @app.post('/api/maintenance/expunge')
    async def apply(request:Request):
        body=await request.json()
        if not isinstance(body,dict):raise HTTPException(422,'Expected an object.')
        with db.connect() as c:
            c.execute('PRAGMA secure_delete=ON');c.execute('BEGIN IMMEDIATE')
            result,operations,deleted,replacements=plan(c,body)
            if body.get('preview_token')!=result['token']:raise HTTPException(409,'The affected data changed. Prepare a fresh expunge preview.')
            for action,table,key,values in operations:
                where=' AND '.join(k+'=?' for k in key)
                if action=='delete':c.execute(f'DELETE FROM {table} WHERE {where}',tuple(key.values()))
                else:
                    if table=='records':values={**values,'updated_at':db.now()}
                    columns=','.join(k+'=?' for k in values)
                    c.execute(f'UPDATE {table} SET {columns} WHERE {where}',(*values.values(),*key.values()))
            for kind,rid in deleted:
                c.execute('DELETE FROM record_reviews WHERE kind=? AND record_id=?',(kind,rid))
                c.execute('INSERT OR IGNORE INTO expunged_records VALUES(?,?,?)',(kind,rid,db.now()))
            for key,value in replacements.items():
                c.execute('INSERT OR REPLACE INTO expunged_strings VALUES(?,?)',(key,json.dumps(value,ensure_ascii=False)))
            # Keep a count receipt, without deleted identities or content.
            db.audit(c,'maintenance','workspace','expunge live CRM records',None,{'counts':result['counts'],'backups_modified':False})
        return {**result,'applied':True}
