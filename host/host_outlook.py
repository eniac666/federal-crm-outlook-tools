"""Authenticated loopback bridge to a read only Outlook cache reader.

Uses a pinned outlookcache process over stdio. No AppleScript writes, mailbox
network credentials, message read state changes, or arbitrary command API.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import secrets
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
import psutil
import uvicorn


class Reader:
    def __init__(self, binary):
        self.binary=binary;self.process=None;self.lock=asyncio.Lock();self.sequence=0

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:await asyncio.wait_for(self.process.wait(),5)
            except asyncio.TimeoutError:self.process.kill();await self.process.wait()
        self.process=None

    async def rpc(self, method, params, notification=False):
        self.sequence+=1;rid=self.sequence
        value={'jsonrpc':'2.0','method':method,'params':params}
        if not notification:value['id']=rid
        self.process.stdin.write((json.dumps(value)+'\n').encode());await self.process.stdin.drain()
        if notification:return
        while True:
            raw=await asyncio.wait_for(self.process.stdout.readline(),90)
            if not raw:raise RuntimeError('Local Outlook reader stopped. Retry connection.')
            result=json.loads(raw)
            if result.get('id')!=rid:continue
            if result.get('error'):raise RuntimeError('Local Outlook reader could not complete this request.')
            return result.get('result',{})

    async def call(self, name, args=None):
        if name not in ('list_accounts','list_folders','list_messages','read_message'):
            raise ValueError('Unsupported reader operation')
        async with self.lock:
            try:
                if self.process is None or self.process.returncode is not None:
                    self.process=await asyncio.create_subprocess_exec(self.binary,'--max-content','0','mcp','--cache-ttl','3m',
                        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL,
                        limit=32*1024*1024,env={**os.environ,'GOMAXPROCS':'2'})
                    await self.rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'federal-crm-local-reader','version':'1.5.0'}})
                    await self.rpc('notifications/initialized',{},True)
                r=await self.rpc('tools/call',{'name':name,'arguments':args or {}})
                if r.get('isError'):raise RuntimeError('The message or folder is no longer available in the local cache.')
                value=r.get('structuredContent')
                if value is None:value=json.loads(next(x['text'] for x in r.get('content',[]) if x.get('type')=='text'))
                return value
            except Exception:
                await self.close();raise


def date_bounds(start,end,tz):
    zone=ZoneInfo(tz)
    lo=datetime.strptime(start,'%Y-%m-%d').replace(tzinfo=zone) if start else None
    hi=(datetime.strptime(end,'%Y-%m-%d')+timedelta(days=1)).replace(tzinfo=zone) if end else None
    if lo and hi and lo>=hi:raise ValueError('The end date must be on or after the start date.')
    return lo,hi


def in_dates(message,lo,hi):
    try:
        stamp=datetime.fromisoformat(message.get('received') or message.get('sent') or '')
        if stamp.tzinfo is None:return False
        return (not lo or stamp>=lo) and (not hi or stamp<hi)
    except (ValueError,TypeError):return False


reader=Reader(os.getenv('CRM_OUTLOOK_BINARY','outlookcache'))

@asynccontextmanager
async def lifespan(app):
    yield
    await reader.close()

app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)

@app.middleware('http')
async def auth(request:Request,call_next):
    from fastapi.responses import JSONResponse
    key=Path(os.environ['CRM_OUTLOOK_KEY_FILE']).read_text().strip()
    if not secrets.compare_digest(request.headers.get('authorization',''),'Bearer '+key):
        return JSONResponse({'detail':'Local reader credential required.'},status_code=401)
    if int(request.headers.get('content-length','0') or 0)>16384:
        return JSONResponse({'detail':'Request too large.'},status_code=413)
    try:return await call_next(request)
    except Exception:return JSONResponse({'detail':'Local Outlook cache unavailable. Check that Outlook has cached mail and the reader has file access.'},status_code=503)

@app.get('/health')
async def health():
    cpu=await asyncio.to_thread(psutil.cpu_percent,0.25)
    battery=psutil.sensors_battery()
    return {'ready':Path(reader.binary).is_file(),'cpu_percent':cpu,'on_battery':bool(battery and not battery.power_plugged),
            'engine':'outlookcache','read_only':True,'scope':'Local cached mail only','reader_version':'e113e83cfd7b9779581f53e642c996f10b6bb4a5'}

@app.get('/folders')
async def folders():
    accounts=await reader.call('list_accounts');result=await reader.call('list_folders')
    return {'accounts':accounts['result'],'folders':result.pop('result'),'coverage':result}

@app.post('/scan')
async def scan(request:Request):
    body=await request.json();selected=body.get('folders',[])
    if not isinstance(selected,list) or not selected or len(selected)>100 or not all(isinstance(x,str) for x in selected):
        raise HTTPException(422,'Select at least 1 local folder.')
    try:lo,hi=date_bounds(body.get('date_from',''),body.get('date_to',''),body.get('timezone','America/Denver'))
    except (ValueError,KeyError,TypeError):raise HTTPException(422,'Use valid dates and timezone.')
    known=await reader.call('list_folders');mapping={f['id']:f for f in known['result']}
    if set(selected)-mapping.keys():raise HTTPException(409,'A selected folder is unavailable. Refresh folder selection.')
    rows=[];coverage=[]
    for fid in dict.fromkeys(selected):
        value=await reader.call('list_messages',{'folder':fid,'account':mapping[fid]['account_id'],'days':0,'limit':0,'confirmed_only':True})
        rows.extend(m for m in value.pop('result') if m.get('confirmed') and not m.get('ambiguous') and in_dates(m,lo,hi))
        coverage.append({'folder_id':fid,**value})
    rows.sort(key=lambda m:(m.get('received') or m.get('sent') or '',m['id']),reverse=True)
    if len(rows)>20000:raise HTTPException(422,'More than 20,000 cached messages match. Choose a narrower date range.')
    return {'messages':rows,'coverage':coverage,'cached_only':True}

@app.get('/messages/{mid}')
async def message(mid:str,account:str):
    if not mid.isalnum() or not account.isalnum() or len(mid)>64 or len(account)>64:raise HTTPException(422,'Invalid local message identifier.')
    return await reader.call('read_message',{'id':mid,'account':account,'include_quoted':True})

if __name__=='__main__':uvicorn.run(app,host='127.0.0.1',port=8768,access_log=False)
