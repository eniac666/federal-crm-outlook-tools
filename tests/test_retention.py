import json
import unittest
from app import db, retention
from test_crm import CRMTest


class RetentionTests(unittest.TestCase):
    setUp=CRMTest.setUp
    tearDown=CRMTest.tearDown
    preview=CRMTest.preview

    def seed(self):
        self.data={
            'opportunities':[{'id':'OPP001','initiative':'Federal example','service':'Army','refs':'SHARED'},
                             {'id':'OPP002','initiative':'Municipal example','service':'State / Local','refs':'PRIVATE; SHARED'}],
            'contacts':[{'id':'CON001','name':'Shared person','opportunities':'OPP001; OPP002'},
                        {'id':'CON002','name':'Municipal person','opportunities':'OPP002'}],
            'actions':[{'id':'ACT001','text':'Federal follow up','opportunities':'OPP001'},
                       {'id':'ACT002','text':'Municipal follow up','opportunities':'OPP002'}],
            'sources':[{'id':'PRIVATE','title':'Municipal evidence'},
                       {'id':'SHARED','title':'Shared evidence','note':'Federal review. Municipal discussion.'}],
            'handoff':[['Local effort','OPP002','Municipal example'],['Shared pursuits','OPP001-OPP002','Keep federal route']],
            'keymap':{'federal':'OPP001','municipal':'OPP002'}}
        draft=self.preview(self.data)
        self.client.post('/api/imports/'+draft['id']+'/apply')
        with db.connect() as c:
            c.execute('INSERT INTO ai_jobs VALUES(?,?,?,?,?,?,?)',('job','pipeline','Review','Reviewed','local owner',db.now(),db.now()))
            c.execute('INSERT INTO ai_job_items VALUES(?,?,?,?,?,?,?)',('job','OPP002',json.dumps({'id':'OPP002','initiative':'Municipal example'}),'Applied','{}',None,db.now()))
        self.report=self.client.post('/api/reports/runs',json={'template':'pipeline'}).json()['id']
        self.body={'opportunity_ids':['OPP002'],'source_updates':{'SHARED':{'note':'Federal review.'}},'report_ids':[self.report]}

    def apply(self):
        p=self.client.post('/api/maintenance/expunge/preview',json=self.body)
        self.assertEqual(p.status_code,200,p.text)
        result=self.client.post('/api/maintenance/expunge',json={**self.body,'preview_token':p.json()['token']})
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def test_cascade_shared_preservation_history_and_reimport_suppression(self):
        self.seed()
        original=self.client.get('/api/records/opportunities/OPP001').json()['record']
        result=self.apply()
        self.assertEqual(result['counts']['delete_records'],4)
        self.assertFalse(result['backups_modified'])
        self.assertEqual(self.client.get('/api/records/opportunities/OPP002').status_code,404)
        self.assertEqual(self.client.get('/api/reports/runs/'+self.report).status_code,404)
        current=self.client.get('/api/records/opportunities/OPP001').json()['record']
        self.assertEqual(current['_source'],original['_source'])
        self.assertEqual(current['_version'],original['_version'])
        shared=self.client.get('/api/records/contacts/CON001').json()['record']
        self.assertEqual(shared['opportunities'],'OPP001')
        self.assertEqual(self.client.get('/api/records/sources/SHARED').json()['record']['note'],'Federal review.')
        with db.connect() as c:
            self.assertFalse(c.execute("SELECT 1 FROM audit WHERE record_id='OPP002'").fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM ai_job_items WHERE record_id='OPP002'").fetchone())
            serialized=' '.join(str(tuple(row)) for table in ('records','imports','audit','ai_job_items','report_runs') for row in c.execute('SELECT * FROM '+table))
            self.assertNotIn('Municipal',serialized)
        draft=self.preview(self.data)
        result=self.client.post('/api/imports/'+draft['id']+'/apply')
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.client.get('/api/records/opportunities').json()['total'],1)
        self.assertEqual(self.client.get('/api/records/contacts').json()['total'],1)
        self.assertEqual(self.client.get('/api/records/sources/SHARED').json()['record']['note'],'Federal review.')
        db.init()
        with db.connect() as c:self.assertEqual(db.next_id(c,'opportunities'),'OPP003')

    def test_stale_plan_or_missing_token_does_not_mutate(self):
        self.seed()
        p=self.client.post('/api/maintenance/expunge/preview',json=self.body).json()
        self.assertEqual(self.client.post('/api/maintenance/expunge',json=self.body).status_code,409)
        row=self.client.get('/api/records/opportunities/OPP002').json()['record']
        self.client.patch('/api/records/opportunities/OPP002',json={'_version':row['_version'],'owner':'Updated owner'})
        self.assertEqual(self.client.post('/api/maintenance/expunge',json={**self.body,'preview_token':p['token']}).status_code,409)
        self.assertEqual(self.client.get('/api/records/opportunities').json()['total'],2)

    def test_write_credentials_cannot_expunge(self):
        self.seed()
        token=self.client.post('/api/integrations',json={'name':'Write client','scope':'write','expires_days':1}).json()['token']
        self.client.cookies.clear();self.client.headers['X-CRM-API-Key']=token
        for path in ('/api/maintenance/expunge/preview','/api/maintenance/expunge'):
            self.assertEqual(self.client.post(path,json=self.body).status_code,403)

    def test_linked_original_document_requires_an_explicit_scope(self):
        self.seed()
        with db.connect() as c:
            c.execute('INSERT INTO intake VALUES(?,?,?,?,?,?,?,?)',('item','Mixed evidence','Preserve federal content','Manual',db.now(),'Accepted',None,'OPP002'))
        self.assertEqual(self.client.post('/api/maintenance/expunge/preview',json=self.body).status_code,409)
        self.assertEqual(self.client.get('/api/records/opportunities').json()['total'],2)

    def test_scrubbing_preserves_unrelated_whitespace_and_handles_ranges(self):
        self.assertEqual(retention.scrub('  Keep source text exactly  ',{'OPP002'},{}),'  Keep source text exactly  ')
        value={'keymap':{'local':'OPP002','federal':'OPP003'},'rows':[['local','OPP002'],['shared','OPP001-OPP003']]}
        clean=retention.scrub(value,{'OPP002'},{})
        self.assertEqual(clean['keymap'],{'federal':'OPP003'})
        self.assertEqual(clean['rows'],[['shared','OPP001; OPP003']])
