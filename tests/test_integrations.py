import json
import unittest
from test_crm import CRMTest
from app import db

class IntegrationTests(unittest.TestCase):
    setUp=CRMTest.setUp
    tearDown=CRMTest.tearDown
    preview=CRMTest.preview
    load=CRMTest.load
    def token(self,scope='read'):
        r=self.client.post('/api/integrations',json={'name':'Test client','scope':scope,'expires_days':1})
        self.assertEqual(r.status_code,200,r.text);return r.json()
    def use(self,token):
        self.client.cookies.clear();self.client.headers['X-CRM-API-Key']=token
    def owner(self):
        self.client.headers.pop('X-CRM-API-Key',None);self.client.post('/api/login',json={'token':'test-access-token'})
    def test_read_scopes_preview_only_and_no_key_disclosure(self):
        self.load();r=self.token();listing=self.client.get('/api/integrations').text
        self.assertNotIn(r['token'],listing)
        with db.connect() as c:self.assertNotIn(r['token'],json.dumps(dict(c.execute('SELECT * FROM api_tokens').fetchone())))
        self.use(r['token']);self.assertEqual(self.client.get('/api/dashboard').status_code,200)
        self.assertEqual(self.client.post('/api/reports/preview',json={'template':'executive'}).status_code,200)
        self.assertEqual(self.client.get('/api/backup').status_code,403)
        self.assertEqual(self.client.get('/api/integrations').status_code,403)
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049',json={'_version':1,'owner':'No'}).status_code,403)
        self.assertEqual(self.client.post('/api/reports/runs',json={'template':'executive'}).status_code,403)
    def test_write_scope_attribution_revocation_and_invalid_header_precedence(self):
        self.load();r=self.token('write');self.use(r['token'])
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049',json={'_version':1,'owner':'API owner'}).status_code,200)
        changes=self.client.get('/api/changes').json()['changes'];self.assertEqual(changes[-1]['actor'],'api:'+r['id']+':Test client')
        self.assertEqual(self.client.post('/api/integrations',json={'name':'Escalation','scope':'admin'}).status_code,403)
        self.owner();self.assertEqual(self.client.delete('/api/integrations/'+r['id']).status_code,200)
        self.client.headers['X-CRM-API-Key']=r['token'];self.assertEqual(self.client.get('/api/dashboard').status_code,401)
    def test_expiry_and_bearer_access(self):
        r=self.token();self.client.cookies.clear();self.client.headers['Authorization']='Bearer '+r['token']
        self.assertEqual(self.client.get('/api/config').status_code,200)
        with db.connect() as c:c.execute("UPDATE api_tokens SET expires_at='2000-01-01' WHERE id=?",(r['id'],))
        self.assertEqual(self.client.get('/api/config').status_code,401)
    def test_api_documentation_covers_routes_and_header(self):
        schema=self.client.get('/api/openapi.json').json()
        for path in ['/api/intake/photo','/api/intake/{rid}/apply-update','/api/reports/runs','/api/backup','/api/integrations','/api/changes']:
            self.assertIn(path,schema['paths'])
        op=schema['paths']['/api/records/{kind}/{rid}']['patch'];self.assertEqual(op['x-crm-required-scope'],'write')
        self.assertIn('X-CRM-Request',[p['name'] for p in op['parameters']]);self.assertIn('X-CRM-API-Key',self.client.get('/api/guide').text)
    def test_change_cursor_has_no_gaps(self):
        self.load();rows=[];cursor=0
        while True:
            result=self.client.get('/api/changes',params={'after_seq':cursor,'limit':2}).json();rows.extend(result['changes']);cursor=result['next_seq']
            if not result['has_more']:break
        self.assertEqual(len(rows),len({r['seq'] for r in rows}));self.assertGreater(len(rows),3)
