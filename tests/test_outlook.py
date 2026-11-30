import asyncio
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock,patch

from fastapi.testclient import TestClient
from app import db,outlook
from app.main import app
from host.host_outlook import date_bounds,in_dates

MAIL={'id':'abc123','account_id':'account1','folder_id':'inbox1','message_id':'<stable@test>',
      'confirmed':True,'received':'2026-11-30T12:00:00Z','subject':'Example mission proposal','body_kind':'inline'}
FOLDERS={'accounts':[{'id':'account1','address':'test@example.test'}],
         'folders':[{'id':'inbox1','account_id':'account1','role':'inbox'},{'id':'sent1','account_id':'account1','role':'sent'}],
         'coverage':{'partial':True}}

class OutlookTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.previous_dir=db.DATA_DIR;db.DATA_DIR=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'CRM_AUTH_TOKEN':'test-key','CRM_DISABLE_JOB_WORKER':'1','CRM_OUTLOOK_URL':'http://reader.test','OPENAI_BASE_URL':''});self.env.start()
        self.ctx=TestClient(app);self.client=self.ctx.__enter__();self.client.headers.update({'Authorization':'Bearer test-key','X-CRM-Request':'1'})
        with db.connect() as c:
            db.insert(c,'opportunities',{'id':'OPP001','initiative':'Example mission','stage':'Discovery'})
            config=outlook.settings();config.update(initialized=True,folders=['inbox1']);outlook.put_state(c,'settings',config)
    def tearDown(self):
        self.ctx.__exit__(None,None,None);self.env.stop();db.DATA_DIR=self.previous_dir;self.tmp.cleanup()
    def scan(self):
        with patch('app.outlook.host',new=AsyncMock(return_value={'messages':[MAIL], 'coverage':[{'partial':True}]})):
            asyncio.run(outlook.scan(outlook.settings()))
    def item(self):
        with db.connect() as c:return c.execute('SELECT * FROM outlook_messages').fetchone()
    def test_default_automatic_low_and_atomic_preferences(self):
        s=self.client.get('/api/outlook/status').json()['settings']
        self.assertEqual(s['mode'],'Automatic');self.assertEqual(s['resource_profile'],'Low');self.assertFalse(s['pause_on_battery'])
        self.assertEqual(self.client.patch('/api/outlook/settings',json={'revision':s['revision'],'mode':'Manual'}).status_code,200)
        self.assertEqual(self.client.patch('/api/outlook/settings',json={'revision':s['revision'],'mode':'Paused'}).status_code,409)
        self.assertEqual(self.client.post('/api/outlook/run').status_code,200)
    def test_date_boundaries_inclusive_local_timezone(self):
        lo,hi=date_bounds('2026-11-30','2026-11-30','America/Denver')
        self.assertFalse(in_dates({'received':'2026-11-30T06:59:59Z'},lo,hi))
        self.assertTrue(in_dates({'received':'2026-11-30T07:00:00Z'},lo,hi))
        self.assertTrue(in_dates({'received':'2026-12-01T06:59:59Z'},lo,hi))
        self.assertFalse(in_dates({'received':'2026-12-01T07:00:00Z'},lo,hi))
        self.assertFalse(in_dates({'received':'garbage'},lo,hi))
    def test_bad_settings_rejected(self):
        for body in [{'cpu_threshold':100},{'date_from':'2026-12-01','date_to':'2026-11-30'},{'mode':'always apply'}, {'pause_on_battery':'yes'}]:
            r=self.client.patch('/api/outlook/settings',json={'revision':1,**body});self.assertEqual(r.status_code,422,r.text)
    def test_stable_message_identity_dedup_and_queue_persistence(self):
        self.scan();self.scan()
        moved={**MAIL,'id':'moved123','folder_id':'sent1'}
        with patch('app.outlook.host',new=AsyncMock(return_value={'messages':[moved], 'coverage':[]})):
            asyncio.run(outlook.scan(outlook.settings()))
        self.assertEqual(self.client.get('/api/outlook/messages').json()['total'],1)
        self.assertEqual(json.loads(self.item()['metadata'])['id'],'moved123')
        with db.connect() as c:c.execute("UPDATE outlook_messages SET status='Processing'")
        outlook.initialize();self.assertEqual(self.item()['status'],'Queued')
        raw=self.client.get('/api/backup').content
        with sqlite3.connect(':memory:') as c:
            c.deserialize(raw);self.assertEqual(c.execute('SELECT count(*) FROM outlook_messages').fetchone()[0],1)
            self.assertEqual(json.loads(c.execute("SELECT value FROM outlook_state WHERE key='settings'").fetchone()[0])['folders'],['inbox1'])
    def test_unconfirmed_excluded(self):
        with patch('app.outlook.host',new=AsyncMock(return_value={'messages':[{**MAIL,'confirmed':False},{**MAIL,'ambiguous':True}],'coverage':[]})):
            asyncio.run(outlook.scan(outlook.settings()))
        self.assertEqual(self.client.get('/api/outlook/messages').json()['total'],0)
    def test_selection_change_inflight_discards_scan(self):
        old=outlook.settings()
        self.client.patch('/api/outlook/settings',json={'revision':old['revision'],'date_to':'2026-11-29'})
        with patch('app.outlook.host',new=AsyncMock(return_value={'messages':[MAIL],'coverage':[]})):
            self.assertFalse(asyncio.run(outlook.scan(old)))
        self.assertIsNone(self.item())
    def test_missing_body_never_uses_preview_for_inference(self):
        self.scan()
        for body in [{'kind':'none','text':'','error':'not cached'},{'kind':'inline','text':'partial','truncated':True}]:
            with patch('app.outlook.host',new=AsyncMock(return_value={'result':[{**MAIL,'preview':'Quote $1000000','body':body}]})),patch('app.outlook.propose',new=AsyncMock()) as model:
                self.assertEqual(asyncio.run(outlook.process_message(self.item())),'Needs full message');model.assert_not_awaited()
        self.assertEqual(self.client.get('/api/intake').json(),[])
    def test_read_propose_preserves_original_and_requires_acceptance(self):
        self.scan();proposal={'mode':'field_update','kind':'opportunities','target_id':'OPP001','version':1,'fields':{'stage':'Proposal'},'before':{'stage':'Discovery'},'note':'Quoted','issues':[]}
        detail={**MAIL,'read':False,'body':{'kind':'inline','text':'We sent a pricing proposal for Example mission.','truncated':False}}
        with patch('app.outlook.host',new=AsyncMock(return_value={'result':[detail],'partial':True})),patch('app.outlook.propose',new=AsyncMock(return_value=proposal)):
            self.assertEqual(asyncio.run(outlook.process_message(self.item())),'Ready')
            self.assertEqual(asyncio.run(outlook.process_message(self.item())),'Ready')
        with db.connect() as c:
            self.assertEqual(db.record(c,'opportunities','OPP001')['stage'],'Discovery')
            self.assertEqual(c.execute('SELECT count(*) FROM documents').fetchone()[0],1)
            self.assertFalse(json.loads(c.execute('SELECT content FROM documents').fetchone()[0])['message']['read'])
        rid=self.item()['intake_id']
        self.assertEqual(self.client.post('/api/intake/'+rid+'/apply-update',json={'fields':{'stage':'Proposal'}}).status_code,200)
        self.assertEqual(self.client.post('/api/intake/'+rid+'/apply-update',json={'fields':{'stage':'Proposal'}}).status_code,409)
    def test_citations_and_target_validation_money_deferred(self):
        text='Example mission requested a pricing proposal for $1000000.'
        with db.connect() as c:target=db.record(c,'opportunities','OPP001')
        raw={'relevant':True,'target_id':'OPP001','match_quote':'Example mission requested','fields':{'stage':'Proposal','gacv':1000000,'owner':'Invented'},'citations':{'stage':'requested a pricing proposal','gacv':'for $1000000.','owner':'no actual quote'}}
        p=outlook.validated_proposal(raw,text,[target]);self.assertEqual(p['fields'],{'stage':'Proposal'})
        raw['target_id']='OPP999';self.assertEqual(outlook.validated_proposal(raw,text,[target])['mode'],'needs_match')
    def test_pause_battery_cpu_and_manual_idle_do_no_work(self):
        for mode,resource,reason in [('Paused',{},'Paused'),('Manual',{},'Manual'),('Automatic',{'on_battery':True,'cpu_percent':0},'Waiting for external power'),('Automatic',{'on_battery':False,'cpu_percent':90},'Waiting for CPU availability')]:
            with db.connect() as c:
                cfg=outlook.settings();cfg['mode']=mode;cfg['pause_on_battery']=True;outlook.put_state(c,'settings',cfg)
            with patch('app.outlook.host',new=AsyncMock(return_value=resource)),patch('app.outlook.process_message',new=AsyncMock()) as process:
                asyncio.run(outlook.tick());process.assert_not_awaited()
            self.assertEqual(self.client.get('/api/outlook/status').json()['state']['activity'],reason)
    def test_api_auth_and_read_scope_cannot_start_collection(self):
        token=self.client.post('/api/integrations',json={'name':'Read client','scope':'read','expires_days':1}).json()['token']
        self.client.headers['Authorization']='Bearer '+token
        self.assertEqual(self.client.get('/api/outlook/status').status_code,200)
        self.assertEqual(self.client.post('/api/outlook/run').status_code,403)

    def test_priority_manual_one_message_and_pause(self):
        self.scan();key=self.item()['key'];cfg=outlook.settings()
        self.client.patch('/api/outlook/settings',json={'revision':cfg['revision'],'mode':'Manual'})
        r=self.client.post('/api/outlook/run',json={'message_key':key});self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['batch'],1)
        with patch('app.outlook.host',new=AsyncMock(return_value={'on_battery':False,'cpu_percent':0})),patch('app.outlook.scan',new=AsyncMock(return_value=True)),patch('app.outlook.process_message',new=AsyncMock(return_value='Ready')) as process:
            asyncio.run(outlook.tick());process.assert_awaited_once()
        self.assertEqual(self.item()['status'],'Ready')
        state=self.client.get('/api/outlook/status').json()['state'];self.assertEqual(state['manual_remaining'],0)
        self.assertEqual(self.client.post('/api/outlook/run',json={'message_key':key}).status_code,409)
        cfg=outlook.settings();self.client.patch('/api/outlook/settings',json={'revision':cfg['revision'],'mode':'Paused'})
        self.assertEqual(self.client.post('/api/outlook/run').status_code,409)

    def test_interrupted_priority_resumes_same_message(self):
        self.scan();key=self.item()['key']
        self.client.post('/api/outlook/run',json={'message_key':key})
        with patch('app.outlook.host',new=AsyncMock(return_value={'on_battery':False,'cpu_percent':0})),patch('app.outlook.scan',new=AsyncMock(return_value=True)),patch('app.outlook.process_message',new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):asyncio.run(outlook.tick())
        self.assertEqual(self.item()['status'],'Processing')
        outlook.initialize()
        with db.connect() as c:
            self.assertEqual(outlook.get_state(c,'priority_message'),key)
            self.assertEqual(outlook.get_state(c,'manual_remaining'),1)
        self.assertEqual(self.item()['status'],'Queued')

if __name__=='__main__':unittest.main()
