"""User initiated durable local model assessment runs. Applying proposals is a separate operation."""
import asyncio
import json
import os
import secrets
import re
from contextlib import suppress
from fastapi import Request, HTTPException
from . import db, pipeline, taxonomy

async def worker():
    while True:
        with db.connect() as c:
            job=c.execute("SELECT * FROM ai_jobs WHERE status IN ('Queued','Running') ORDER BY created_at LIMIT 1").fetchone()
            if job:
                c.execute("UPDATE ai_jobs SET status='Running',updated_at=? WHERE id=?",(db.now(),job['id']))
                items=c.execute("SELECT * FROM ai_job_items WHERE job_id=? AND status='Queued' ORDER BY record_id LIMIT 10",(job['id'],)).fetchall()
                if items:
                    c.executemany("UPDATE ai_job_items SET status='Running' WHERE job_id=? AND record_id=?",[(job['id'],r['record_id']) for r in items])
                else:c.execute("UPDATE ai_jobs SET status='Awaiting review',updated_at=? WHERE id=?",(db.now(),job['id']))
        if not job or not items:
            await asyncio.sleep(1);continue
        try:
            results=await pipeline.assess_batch([json.loads(r['input']) for r in items])
        except asyncio.CancelledError:raise
        except Exception as e:
            message='Local model request failed. Retry this run.'
            if isinstance(e,(ValueError,KeyError,TypeError)):message='The model response was invalid. Retry this run.'
            results=[{'id':r['record_id'],'error':message} for r in items]
        with db.connect() as c:
            current=c.execute('SELECT status FROM ai_jobs WHERE id=?',(job['id'],)).fetchone()
            if current['status']=='Cancelled':
                c.execute("UPDATE ai_job_items SET status='Queued' WHERE job_id=? AND status='Running'",(job['id'],));continue
            for result in results:
                c.execute('UPDATE ai_job_items SET status=?,result=?,error=? WHERE job_id=? AND record_id=?',
                    ('Error' if result.get('error') else 'Ready',json.dumps(result),result.get('error'),job['id'],result['id']))
            c.execute('UPDATE ai_jobs SET updated_at=? WHERE id=?',(db.now(),job['id']))

def start():
    if os.getenv('CRM_DISABLE_JOB_WORKER')=='1':return None
    with db.connect() as c:
        c.execute("UPDATE ai_job_items SET status='Queued' WHERE status='Running'")
        c.execute("UPDATE ai_jobs SET status='Queued' WHERE status='Running'")
    return asyncio.create_task(worker())

async def stop(task):
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):await task

def summary(c,row):
    counts={r['status']:r['n'] for r in c.execute('SELECT status,count(*) AS n FROM ai_job_items WHERE job_id=? GROUP BY status',(row['id'],))}
    return {**dict(row),'counts':counts,'total':sum(counts.values()),'processed':sum(n for s,n in counts.items() if s not in ('Queued','Running'))}

def register(app):
    @app.get('/api/pipeline/rubric')
    def rubric():
        return {'stages':pipeline.STAGES,'milestones':pipeline.MILESTONES,'default':'Needs assessment',
                'precedence':['Explicit owner stage','Reviewed evidence assessment','Explicit source rejection','Needs assessment'],
                'guidance':'Meetings, demos, pricing and proposals are real progress. Historical/current confidence is separate from progress. A proposal or reported award does not establish contract value, funded revenue or executed award.'}

    @app.post('/api/ai/jobs')
    async def create(request:Request):
        body=await request.json()
        if body.get('kind','pipeline')!='pipeline':raise HTTPException(422,'Choose pipeline assessment.')
        if not os.getenv('OPENAI_BASE_URL') or not os.getenv('CRM_MODEL'):raise HTTPException(409,'Connect a local model first.')
        selected=body.get('ids',[])
        if not isinstance(selected,list) or len(selected)>1000 or any(not isinstance(i,str) for i in selected):raise HTTPException(422,'Provide up to 1,000 opportunity IDs.')
        with db.connect() as c:
            rows=db.records(c,'opportunities')
            sources={s['id']:s for s in db.records(c,'sources') if s.get('kind') in ('Reviewed intake','Reviewed notebook','Reviewed evidence')}
            if selected:
                ids=set(selected)
                if ids-{r['id'] for r in rows}:raise HTTPException(422,'An opportunity ID was not found.')
                rows=[r for r in rows if r['id'] in ids]
            if body.get('q'):rows=[r for r in rows if str(body['q']).casefold() in json.dumps(r,ensure_ascii=False).casefold()]
            if body.get('service'):rows=[r for r in rows if taxonomy.service_name(r.get('service'))==taxonomy.service_name(body['service'])]
            if not body.get('include_owner_stages',False):rows=[r for r in rows if r.get('stage') not in pipeline.STAGES]
            if not rows:raise HTTPException(422,'No opportunities match, or they already have an explicit owner stage.')
            if len(rows)>1000:raise HTTPException(422,'Narrow this run to at most 1,000 opportunities.')
            for r in rows:
                refs=set(re.findall(r'[A-Za-z0-9_-]+',str(r.get('refs',''))))
                linked=[s for sid,s in sources.items() if sid in refs]
                r['_linked_evidence']='\n\n'.join(s['id']+' '+s.get('title','')+'\n'+s.get('note','') for s in linked[-5:])
                r['_linked_versions']={s['id']:s['_version'] for s in linked}
            rid='AI-'+secrets.token_hex(8);ts=db.now();title=str(body.get('title') or 'Pipeline evidence assessment')[:160]
            c.execute('INSERT INTO ai_jobs VALUES(?,?,?,?,?,?,?)',(rid,'pipeline',title,'Queued',db.ACTOR.get(),ts,ts))
            c.executemany('INSERT INTO ai_job_items VALUES(?,?,?,?,?,?,?)',[(rid,r['id'],json.dumps(r,ensure_ascii=False),'Queued',None,None,None) for r in rows])
            db.audit(c,'ai_jobs',rid,'start local model assessment',None,{'title':title,'records':len(rows)})
        return {'id':rid,'total':len(rows),'status':'Queued'}

    @app.get('/api/ai/jobs')
    def list_jobs():
        with db.connect() as c:return [summary(c,r) for r in c.execute('SELECT * FROM ai_jobs ORDER BY created_at DESC LIMIT 100')]

    @app.get('/api/ai/jobs/{rid}')
    def get_job(rid:str):
        with db.connect() as c:
            row=c.execute('SELECT * FROM ai_jobs WHERE id=?',(rid,)).fetchone()
            if not row:raise HTTPException(404,'Assessment run not found.')
            job_summary=summary(c,row);items=[]
            for r in c.execute('SELECT * FROM ai_job_items WHERE job_id=? ORDER BY record_id',(rid,)):
                source=json.loads(r['input']);current=db.record(c,'opportunities',r['record_id'])
                result=json.loads(r['result']) if r['result'] else None
                if result and not result.get('error') and r['status']!='Applied':result=pipeline.validate_result(source,result)
                items.append({'id':r['record_id'],'initiative':source.get('initiative'),'version':source['_version'],'previous_stage':pipeline.stage(source),
                    'status':r['status'],'error':r['error'],'result':result,
                    'source_refs':source.get('refs',''),'source_date':source.get('date',''),
                    'stale':bool(current and current['_version']!=source['_version'] and r['status']=='Ready'),'owner_stage':source.get('stage','')})
            return {**job_summary,'items':items}

    @app.post('/api/ai/jobs/{rid}/cancel')
    def cancel(rid:str):
        with db.connect() as c:
            if not c.execute('SELECT 1 FROM ai_jobs WHERE id=?',(rid,)).fetchone():raise HTTPException(404,'Assessment run not found.')
            c.execute("UPDATE ai_jobs SET status='Cancelled',updated_at=? WHERE id=?",(db.now(),rid))
            db.audit(c,'ai_jobs',rid,'cancel assessment',None,None)
        return {'ok':True}

    @app.post('/api/ai/jobs/{rid}/resume')
    def resume(rid:str):
        with db.connect() as c:
            row=c.execute('SELECT status FROM ai_jobs WHERE id=?',(rid,)).fetchone()
            if not row:raise HTTPException(404,'Assessment run not found.')
            if row['status']=='Running':raise HTTPException(409,'This run is already processing.')
            c.execute("UPDATE ai_job_items SET status='Queued',error=NULL WHERE job_id=? AND status='Error'",(rid,))
            c.execute("UPDATE ai_jobs SET status='Queued',updated_at=? WHERE id=?",(db.now(),rid))
        return {'ok':True}

    @app.post('/api/ai/jobs/{rid}/apply')
    async def apply(rid:str,request:Request):
        body=await request.json();ids=body.get('ids');overrides=body.get('stages',{});notes=body.get('notes',{});milestones=body.get('milestones',{});citations=body.get('citations',{})
        if not isinstance(ids,list) or not ids or len(ids)>1000 or any(not isinstance(i,str) for i in ids) or any(not isinstance(v,dict) for v in (overrides,notes,milestones,citations)):raise HTTPException(422,'Select the reviewed proposals to apply.')
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE');applied=[]
            for record_id in dict.fromkeys(ids):
                item=c.execute('SELECT * FROM ai_job_items WHERE job_id=? AND record_id=?',(rid,record_id)).fetchone()
                if not item:raise HTTPException(404,'Assessment item not found.')
                if item['status']=='Applied':continue
                if item['status']!='Ready':raise HTTPException(409,record_id+' is not ready for review.')
                original=json.loads(item['input']);before=db.record(c,'opportunities',record_id)
                if not before or before['_version']!=original['_version']:raise HTTPException(409,record_id+' changed. Run a fresh assessment before applying.')
                for sid,version in original.get('_linked_versions',{}).items():
                    source=db.record(c,'sources',sid)
                    if not source or source['_version']!=version:raise HTTPException(409,'Linked evidence changed. Run a fresh assessment.')
                if before.get('stage') in pipeline.STAGES:raise HTTPException(409,record_id+' has an owner stage. Edit that stage explicitly on the record.')
                reviewed=json.loads(item['result'])
                if record_id in milestones:
                    if not isinstance(milestones[record_id],list) or any(v not in pipeline.MILESTONES for v in milestones[record_id]):raise HTTPException(422,'Select valid milestones.')
                    reviewed['milestones']=milestones[record_id]
                if record_id in citations:reviewed['citations']=citations[record_id]
                try:proposal=pipeline.validate_result(original,reviewed)
                except (ValueError,TypeError):raise HTTPException(422,'Reviewed citations must match the source text.')
                stage=overrides.get(record_id,proposal['stage'])
                if stage not in pipeline.STAGES:raise HTTPException(422,'Unknown stage.')
                if stage=='Won' and proposal['stage']!='Won':raise HTTPException(422,'Set Won explicitly on the record after confirming the award.')
                edits=json.loads(c.execute("SELECT edits FROM records WHERE kind='opportunities' AND id=?",(record_id,)).fetchone()[0])
                values={'progress_stage':stage,'progress_reason':proposal['reason'],'progress_evidence':proposal['citations'],
                        'progress_milestones':proposal['milestones'],'progress_historical':proposal['historical'],
                        'progress_source_hash':pipeline.digest(before),'progress_assessed_at':db.now(),
                        'progress_source_date':proposal['source_date'],'progress_source_refs':proposal['source_refs'],
                        'progress_linked_versions':original.get('_linked_versions',{}),
                        'progress_model':os.getenv('CRM_MODEL',''),'progress_reviewed_by':db.ACTOR.get(),'progress_job':rid}
                if stage!=proposal['stage']:values['progress_reason']='Reviewer adjusted stage. '+values['progress_reason']
                if notes.get(record_id):
                    values['progress_model_reason']=proposal['reason']
                    values['progress_reason']=str(notes[record_id])[:3000]
                edits.update(values)
                c.execute("UPDATE records SET edits=?,version=version+1,updated_at=? WHERE kind='opportunities' AND id=?",(json.dumps(edits,ensure_ascii=False),db.now(),record_id))
                db.audit(c,'opportunities',record_id,'apply reviewed pipeline assessment',before,db.record(c,'opportunities',record_id))
                reviewed_result={**proposal,'stage':stage,'reason':values['progress_reason']}
                c.execute("UPDATE ai_job_items SET status='Applied',result=?,reviewed_at=? WHERE job_id=? AND record_id=?",(json.dumps(reviewed_result),db.now(),rid,record_id));applied.append(record_id)
            if not c.execute("SELECT 1 FROM ai_job_items WHERE job_id=? AND status NOT IN ('Applied','Dismissed')",(rid,)).fetchone():
                c.execute("UPDATE ai_jobs SET status='Reviewed',updated_at=? WHERE id=?",(db.now(),rid))
        return {'applied':applied}

    @app.post('/api/ai/jobs/{rid}/dismiss')
    async def dismiss(rid:str,request:Request):
        body=await request.json();ids=body.get('ids',[])
        if not isinstance(ids,list) or not ids:raise HTTPException(422,'Select proposals to dismiss.')
        with db.connect() as c:
            for record_id in ids:
                c.execute("UPDATE ai_job_items SET status='Dismissed',reviewed_at=? WHERE job_id=? AND record_id=? AND status IN ('Ready','Error')",(db.now(),rid,record_id))
            db.audit(c,'ai_jobs',rid,'dismiss assessment proposals',None,{'ids':ids})
            if not c.execute("SELECT 1 FROM ai_job_items WHERE job_id=? AND status NOT IN ('Applied','Dismissed')",(rid,)).fetchone():
                c.execute("UPDATE ai_jobs SET status='Reviewed',updated_at=? WHERE id=?",(db.now(),rid))
        return {'ok':True}
