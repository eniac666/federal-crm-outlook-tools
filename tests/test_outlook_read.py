import json,unittest
from unittest.mock import AsyncMock,patch
import test_outlook
from app import db

class OutlookReadTests(unittest.TestCase):
 setUp=test_outlook.OutlookTest.setUp
 tearDown=test_outlook.OutlookTest.tearDown
 def test_search_is_bounded_literal_and_read_only(self):
  mail={**test_outlook.MAIL,'subject':'ORION contract discussion','preview':'Scope for 3 years'}
  wrong={**mail,'id':'wrong','subject':'Exploration update','preview':''}
  settings=self.client.get('/api/outlook/status').json()['settings']
  revision=self.client.get('/api/revision').json()
  with patch('app.outlook.host',autospec=True,return_value={'messages':[mail,wrong,{**mail,'id':'bad','ambiguous':True}],'coverage':[{'partial':True}]}) as host,patch('app.outlook.propose',AsyncMock()) as model:
   r=self.client.post('/api/outlook/search',json={'q':'ORION','limit':1})
   self.assertEqual(r.status_code,200,r.text);data=r.json();self.assertEqual(data['total'],1);self.assertEqual(data['messages'][0]['id'],mail['id'])
   self.assertTrue(data['read_only']);self.assertEqual(data['crm_writes'],0);self.assertIn('not full body',data['search_scope'])
   self.assertEqual(host.call_args.args[1]['folders'],['inbox1']);model.assert_not_awaited()
  self.assertEqual(self.client.get('/api/outlook/status').json()['settings'],settings)
  self.assertEqual(self.client.get('/api/revision').json(),revision)
  self.assertEqual(self.client.get('/api/intake').json(),[])
 def test_search_validation_and_explicit_dates(self):
  for bad in [{'limit':0},{'limit':51},{'limit':True},{'offset':-1},{'q':'x'*201},{'folders':[]},{'date_from':'next year'},{'date_from':'2026-12-01','date_to':'2026-11-01'}]:
   with patch('app.outlook.host',AsyncMock()) as host:
    r=self.client.post('/api/outlook/search',json=bad);self.assertEqual(r.status_code,422,r.text);host.assert_not_awaited()
  with patch('app.outlook.host',AsyncMock(return_value={'messages':[],'coverage':[]})) as host:
   r=self.client.post('/api/outlook/search',json={'folders':['sent1'],'date_from':'2026-01-01','date_to':'2026-11-30'})
   self.assertEqual(r.status_code,200,r.text);self.assertEqual(host.call_args.args[1]['date_from'],'2026-01-01')
 def test_read_full_missing_ambiguous_and_truncated_body(self):
  base={**test_outlook.MAIL,'body':{'kind':'inline','text':'Synthetic email content.'}}
  for message,available,complete in [(base,True,True),({**base,'ambiguous':True},False,False),({**base,'body':{'kind':'none','text':''}},False,False),({**base,'body':{'kind':'inline','text':'x'*60001}},True,False),({**base,'body':{'kind':'inline','text':'partial','truncated':True}},True,False)]:
   with patch('app.outlook.host',AsyncMock(return_value={'result':[message],'partial':True})):
    r=self.client.get('/api/outlook/cached-messages/abc123?account=account1');self.assertEqual(r.status_code,200,r.text)
    value=r.json();self.assertEqual(value['body_available'],available);self.assertEqual(value['body_complete'],complete);self.assertLessEqual(len(value['body']),60000)
    self.assertEqual(value['crm_writes'],0)
  with patch('app.outlook.host',AsyncMock(return_value={'result':[]})):
   self.assertEqual(self.client.get('/api/outlook/cached-messages/abc123?account=account1').status_code,404)
  with patch('app.outlook.host',AsyncMock()) as host:
   self.assertEqual(self.client.get('/api/outlook/cached-messages/abc123?account=../secrets').status_code,422);host.assert_not_awaited()
  self.assertEqual(self.client.get('/api/intake').json(),[])
 def test_read_scope_can_search_but_not_write(self):
  token=self.client.post('/api/integrations',json={'name':'read test','scope':'read','expires_days':1}).json()['token']
  self.client.headers['Authorization']='Bearer '+token
  with patch('app.outlook.host',AsyncMock(return_value={'messages':[],'coverage':[]})):
   self.assertEqual(self.client.post('/api/outlook/search',json={'q':'ORION'}).status_code,200)
  self.assertEqual(self.client.post('/api/outlook/run').status_code,403)
  self.assertEqual(self.client.patch('/api/records/opportunities/OPP001',json={'_version':1,'gacv':5}).status_code,403)

class RealHostSignatureTests(unittest.TestCase):
 setUp=test_outlook.OutlookTest.setUp
 tearDown=test_outlook.OutlookTest.tearDown
 def test_search_calls_http_reader_scan_with_json(self):
  import httpx
  observed=[]
  def handle(request):
   observed.append((request.method,request.url.path,json.loads(request.content)))
   return httpx.Response(200,json={'messages':[test_outlook.MAIL],'coverage':[]})
  client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
  with patch('app.outlook.httpx.AsyncClient',return_value=client):
   result=self.client.post('/api/outlook/search',json={'q':'Example','limit':1})
  self.assertEqual(result.status_code,200,result.text)
  self.assertEqual(observed[0][0:2],('POST','/scan'))
  self.assertEqual(observed[0][2]['folders'],['inbox1'])
  self.assertEqual(result.json()['total'],1)
