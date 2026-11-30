import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from openpyxl import Workbook
from fastapi.testclient import TestClient
from app import db, importer
from app.main import app

FIXTURE={
 'opportunities':[{'id':'OPP049','initiative':'Example mission analysis','group':'Example agency','service':'Example service','gov':'Not found','owner':'Unassigned','status':'Not selected','date':'November 2026; day unknown','refs':'FR-TEST1','note':'A proposal is not an award.'}],
 'contacts':[{'name':'Example Person','email':'person@example.test','organization':'Example support firm','role':'Support contractor','opportunities':'OPP049','refs':'FR-TEST1'}],
 'sources':[{'id':'FR-TEST1','title':'Example note','kind':'Meeting note','note':'Illustrative test evidence only'}],
 'actions':[['ACT001','OPP049','Verify sponsor','Owner needed','After holidays; no date','Open; completion not verified','Review recommendation','FR-TEST1']],
 'coverage':[['Missing file','Not reviewed']]
}
class CRMTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();db.DATA_DIR=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'CRM_AUTH_TOKEN':'test-access-token','OPENAI_BASE_URL':'','CRM_MODEL':''});self.env.start()
        self.ctx=TestClient(app);self.client=self.ctx.__enter__()
        self.client.headers['X-CRM-Request']='1'
        self.assertEqual(self.client.post('/api/login',json={'token':'test-access-token'}).status_code,200)
    def tearDown(self):
        self.ctx.__exit__(None,None,None);self.env.stop();self.tmp.cleanup()
    def preview(self,data=FIXTURE):
        r=self.client.post('/api/imports/preview',files={'file':('opportunity_data.json',json.dumps(data),'application/json')})
        self.assertEqual(r.status_code,200,r.text);return r.json()
    def load(self):
        p=self.preview();r=self.client.post('/api/imports/'+p['id']+'/apply');self.assertEqual(r.status_code,200);return p
    def test_auth_and_cross_origin(self):
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/api/records/opportunities').status_code,401)
        self.assertEqual(self.client.post('/api/login',json={'token':'wrong'}).status_code,401)
        self.assertEqual(self.client.post('/api/login',headers={'Origin':'https://evil.example'},json={'token':'test-access-token'}).status_code,403)
        self.client.headers.pop('X-CRM-Request')
        self.assertEqual(self.client.post('/api/login',json={'token':'test-access-token'}).status_code,403)
    def test_import_preview_does_not_write_and_apply_idempotent(self):
        p=self.preview();self.assertEqual(self.client.get('/api/dashboard').json()['counts']['opportunities'],0)
        self.assertEqual(p['warnings'],[])
        self.client.post('/api/imports/'+p['id']+'/apply');self.client.post('/api/imports/'+p['id']+'/apply')
        for kind in db.KINDS:self.assertEqual(self.client.get('/api/records/'+kind).json()['total'],1)
        detail=self.client.get('/api/records/opportunities/OPP049').json()
        self.assertEqual(len(detail['related']['sources']),1);self.assertEqual(len(detail['related']['contacts']),1)
        self.assertEqual(len(detail['related']['actions']),1)
        self.assertEqual(detail['record']['date'],'November 2026; day unknown')
        self.assertEqual(self.client.get('/api/records/opportunities').json()['records'][0]['_stage'],'Not selected')
    def test_owner_edits_survive_source_update_and_stale_edit_rejected(self):
        self.load();r=self.client.get('/api/records/opportunities/OPP049').json()['record']
        response=self.client.patch('/api/records/opportunities/OPP049',json={'_version':r['_version'],'owner':'Local owner','stage':'On hold'})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049',json={'_version':r['_version'],'owner':'Stale owner'}).status_code,409)
        updated=json.loads(json.dumps(FIXTURE));updated['opportunities'][0]['owner']='Source owner';updated['opportunities'][0]['note']='New evidence'
        p=self.preview(updated);self.client.post('/api/imports/'+p['id']+'/apply')
        r=self.client.get('/api/records/opportunities/OPP049').json()['record']
        self.assertEqual(r['owner'],'Local owner');self.assertEqual(r['_source']['owner'],'Source owner');self.assertEqual(r['note'],'New evidence');self.assertEqual(r['stage'],'On hold')
    def test_contact_role_update_retains_identity(self):
        self.load();before=self.client.get('/api/records/contacts').json()['records'][0]
        updated=json.loads(json.dumps(FIXTURE));updated['contacts'][0]['role']='Updated role'
        p=self.preview(updated);self.client.post('/api/imports/'+p['id']+'/apply')
        result=self.client.get('/api/records/contacts').json()
        self.assertEqual(result['total'],1);self.assertEqual(result['records'][0]['id'],before['id'])
        self.assertEqual(result['records'][0]['role'],'Updated role')
    def test_native_contact_affiliation_preserved_and_identity_scoped(self):
        first=importer.canonical({'name':'Same name','group':'Agency A','kind':'Government'},'contacts')
        second=importer.canonical({'name':'Same name','group':'Partner B','kind':'Support contractor'},'contacts')
        self.assertEqual(first['organization'],'Agency A')
        self.assertEqual(first['group'],'Agency A')
        self.assertEqual(second['kind'],'Support contractor')
        self.assertNotEqual(first['id'],second['id'])
    def test_new_source_refs_survive_local_evidence_links(self):
        self.load();i=self.client.post('/api/intake',json={'title':'Local evidence','body':'Follow-up'}).json()['id']
        self.client.post('/api/intake/'+i+'/review',json={'decision':'accept','opportunity_id':'OPP049'})
        updated=json.loads(json.dumps(FIXTURE));updated['opportunities'][0]['refs']='FR-TEST1; FR-TEST2'
        updated['sources'].append({'id':'FR-TEST2','title':'New import evidence'})
        p=self.preview(updated);self.client.post('/api/imports/'+p['id']+'/apply')
        detail=self.client.get('/api/records/opportunities/OPP049').json()
        self.assertEqual({r['id'] for r in detail['related']['sources']},{'FR-TEST1','FR-TEST2','SRC001'})
    def test_duplicate_ids_rejected_atomically(self):
        bad=json.loads(json.dumps(FIXTURE));bad['opportunities']*=2
        r=self.client.post('/api/imports/preview',files={'file':('bad.json',json.dumps(bad))})
        self.assertEqual(r.status_code,422);self.assertEqual(self.client.get('/api/dashboard').json()['counts']['opportunities'],0)
    def test_numeric_action_link_and_unresolved_reference(self):
        bad=json.loads(json.dumps(FIXTURE));bad['actions'][0][1]=49
        p=self.preview(bad);self.assertEqual(p['warnings'],[])
        bad['actions'][0][1]='OPP999';p=self.preview(bad);self.assertIn('OPP999',p['warnings'][0])
    def test_source_annotation_is_not_an_unresolved_id(self):
        data=json.loads(json.dumps(FIXTURE))
        data['opportunities'][0]['refs']='FR-TEST1 (CW3 Call identity and affiliation); FR-MISSING'
        p=self.preview(data)
        self.assertEqual(p['warnings'],['OPP049: unresolved source FR-MISSING'])
    def test_xlsx_title_rows_and_extra_tabs_preserved(self):
        book=Workbook();ws=book.active;ws.title='Opportunities';ws.append(['Federal opportunity register']);ws.append([])
        ws.append(['Opportunity ID','Initiative / Program','Government group','Notes / caveats']);ws.append(['OPP001','Example project','Example agency','No funding established'])
        extra=book.create_sheet('Coverage');extra.append(['File missing','Not reviewed']);stream=io.BytesIO();book.save(stream)
        parsed=importer.parse(stream.getvalue(),'test.xlsx')
        self.assertEqual(parsed['records']['opportunities'][0]['initiative'],'Example project')
        self.assertEqual(parsed['supplementary']['Coverage'][0],['File missing','Not reviewed'])
    def test_intake_link_accept_once_and_preserve_evidence(self):
        self.load();r=self.client.post('/api/intake',json={'title':'New note','body':'New evidence only.','origin':'Local meeting'}).json()
        self.assertEqual(self.client.get('/api/dashboard').json()['counts']['sources'],1)
        accepted=self.client.post('/api/intake/'+r['id']+'/review',json={'decision':'accept','opportunity_id':'OPP049','fields':{'initiative':'Must not overwrite'}})
        self.assertEqual(accepted.status_code,200,accepted.text)
        detail=self.client.get('/api/records/opportunities/OPP049').json();self.assertEqual(detail['record']['initiative'],'Example mission analysis');self.assertEqual(len(detail['related']['sources']),2)
        self.assertEqual(self.client.post('/api/intake/'+r['id']+'/review',json={'decision':'accept','opportunity_id':'OPP049'}).status_code,409)
    def test_invalid_intake_link_rolls_back_and_model_disabled(self):
        i=self.client.post('/api/intake',json={'title':'Test','body':'Test evidence'}).json()['id']
        self.assertEqual(self.client.post('/api/intake/'+i+'/analyze').status_code,409)
        self.assertEqual(self.client.post('/api/intake/'+i+'/review',json={'decision':'accept','opportunity_id':'OPP999'}).status_code,422)
        self.assertEqual(self.client.get('/api/dashboard').json()['counts']['sources'],0)
    def test_accepted_new_opportunity_keeps_unknown_stage(self):
        i=self.client.post('/api/intake',json={'title':'Test','body':'Meeting idea'}).json()['id']
        r=self.client.post('/api/intake/'+i+'/review',json={'decision':'accept','fields':{'initiative':'Test concept','stage':'Won'}})
        self.assertEqual(r.status_code,200,r.text)
        row=self.client.get('/api/records/opportunities').json()['records'][0];self.assertEqual(row['stage'],'');self.assertEqual(row['_stage'],'Needs assessment');self.assertEqual(row['refs'],'SRC001')
    def test_backup_and_export_are_complete(self):
        self.load();export=self.client.get('/api/export').json();self.assertEqual(export['coverage'] if 'coverage' in export else export['_crm']['supplementary_imports'][0]['data']['coverage'],FIXTURE['coverage'])
        backup=self.client.get('/api/backup');c=sqlite3.connect(':memory:');c.deserialize(backup.content)
        self.assertEqual(c.execute('SELECT count(*) FROM records').fetchone()[0],4);self.assertEqual(c.execute('SELECT count(*) FROM audit').fetchone()[0],4);c.close()
    def test_dates_are_not_inferred_from_narrative_timing(self):
        self.load();r=self.client.get('/api/records/actions').json()['records'][0]
        self.assertNotIn('due_date',r);self.assertEqual(self.client.get('/api/dashboard').json()['counts']['never_verified'],1)
        r=self.client.post('/api/records/actions',json={'text':'Test action','due_date':'next Tuesday'})
        self.assertEqual(r.status_code,422)
    def test_model_draft_is_not_accepted_automatically(self):
        i=self.client.post('/api/intake',json={'title':'Test','body':'Quoted evidence'}).json()['id']
        class FakeResponse:
            def raise_for_status(self): pass
            def json(self): return {'choices':[{'message':{'content':json.dumps({'initiative':'Draft only','group':'Example','unexpected':'ignored'})}}]}
        class FakeClient:
            def __init__(self,**kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def post(self,*args,**kwargs): return FakeResponse()
        with patch.dict(os.environ,{'OPENAI_BASE_URL':'http://local-model.test/v1','CRM_MODEL':'example'}),patch('app.main.httpx.AsyncClient',FakeClient):
            r=self.client.post('/api/intake/'+i+'/analyze');self.assertEqual(r.status_code,200,r.text);self.assertNotIn('unexpected',r.json())
        self.assertEqual(self.client.get('/api/dashboard').json()['counts']['opportunities'],0)
        self.assertEqual(self.client.get('/api/intake').json()[0]['status'],'Pending')

if __name__=='__main__': unittest.main()
