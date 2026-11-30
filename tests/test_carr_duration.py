import io
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock,patch
from openpyxl import load_workbook
from pypdf import PdfReader
import test_crm
from app import finance,visuals,outlook

class CarrCalculationTests(unittest.TestCase):
    def test_70_percent_all_stages_and_contract_statuses(self):
        for status in finance.CONTRACT_STATUSES:
            f=finance.calculate({'gacv':8900000,'contract_status':status,'stage':'Lead','pop_months':36})
            self.assertEqual(f['carr'],6230000)
            self.assertEqual(f['carr_basis'],'Estimated: 70% of GACV')
            self.assertTrue(f['carr_is_estimate'])
            self.assertIsNone(f['arr'])
        self.assertEqual(finance.calculate({'gacv':3000000})['carr'],2100000)
        self.assertEqual(finance.calculate({'gacv':100.01})['carr'],70.01)

    def test_manual_zero_missing_and_clearing(self):
        for gross in [None,0,1000000,3000000]:
            for manual in [0,12345.67]:
                f=finance.calculate({'gacv':gross,'carr_override':manual})
                self.assertEqual(f['carr'],manual);self.assertFalse(f['carr_is_estimate']);self.assertEqual(f['carr_basis'],'Manual')
        for clear in ['',None]:
            self.assertEqual(finance.calculate({'gacv':3000000,'carr_override':clear})['carr'],2100000)
        self.assertIsNone(finance.calculate({})['carr'])
        self.assertEqual(finance.calculate({'gacv':0})['carr'],0)
        self.assertIsNone(finance.calculate({'value':3000000,'reported_carr':10000})['carr'])

    def test_duration_and_annualization(self):
        f=finance.calculate({'gacv':2000000,'pop_months':36,'contract_face_value':3000000})
        self.assertEqual(f['annualization_months'],36);self.assertEqual(f['net_to_kz'],1000000)
        self.assertEqual(f['carr'],1400000)
        self.assertEqual(finance.calculate({'pop_start':'2026-10-01','pop_end':'2029-09-30'})['annualization_months'],36)
        self.assertIsNone(finance.calculate({'pop_months':36,'pop_status':'Conflicting evidence'})['annualization_months'])
        for bad in [0,-1,1201,True,'three years',float('inf')]:
            with self.assertRaises(ValueError):finance.validate({'pop_months':bad})
        for good in [1,14,36,60,1200]:self.assertEqual(finance.validate({'pop_months':good})['pop_months'],good)

    def test_carr_validation(self):
        for bad in [-1,True,'wrong',float('nan'),1e15]:
            with self.assertRaises(ValueError):finance.validate({'carr_override':bad})
        for derived in ['carr','carr_is_estimate','carr_basis','contracted_carr']:
            with self.assertRaises(ValueError):finance.validate({derived:1})

    def test_rollups_distinguish_estimates_manual_and_excluded(self):
        rows=[{'gacv':100},{'gacv':200,'carr_override':45},{'gacv':0},{'value':500},
              {'gacv':900,'value_rollup':'Shared scope'},{'gacv':300,'value_rollup':'Historical'},
              {'gacv':800,'value_rollup':'Unvalidated portfolio estimate'}]
        v=visuals.value_summary(rows)
        self.assertEqual(v['totals']['carr'],115)
        self.assertEqual(v['carr_counts'],{'estimated':2,'manual':1})

    def test_duration_model_citations(self):
        for phrase in ['3 years','three-year','36 months','three years','3-year POP']:
            self.assertTrue(finance.duration_in_quote(36,phrase),phrase)
        self.assertFalse(finance.duration_in_quote(36,'36 dollars'))
        self.assertFalse(finance.duration_in_quote(36,'3 months'))
        text='Example opportunity has a three-year period of performance.'
        candidate={'id':'OPP049','_version':2}
        result=outlook.validated_proposal({'relevant':True,'target_id':'OPP049','match_quote':text,
            'fields':{'pop_months':36,'carr_override':900},'citations':{'pop_months':text,'carr_override':text}},text,[candidate])
        self.assertEqual(result['fields'],{'pop_months':36})
        result=outlook.validated_proposal({'relevant':True,'target_id':'OPP049','match_quote':text,
            'fields':{'pop_months':12},'citations':{'pop_months':text}},text,[candidate])
        self.assertNotIn('pop_months',result['fields'])

class CarrAPITests(test_crm.CRMTest):
    def get_record(self):return self.client.get('/api/records/opportunities/OPP049').json()['record']
    def edit(self,**fields):
        r=self.get_record();out=self.client.patch('/api/records/opportunities/OPP049',json={'_version':r['_version'],**fields})
        self.assertEqual(out.status_code,200,out.text);return self.get_record()

    def test_manual_override_roundtrip_and_clear(self):
        self.load();r=self.edit(gacv=3000000,pop_months=36)
        self.assertEqual(r['_financial']['carr'],2100000)
        self.assertEqual(r['_financial']['annualization_months'],36)
        self.assertNotIn('pop_start',r)
        r=self.edit(carr_override=1250000);self.assertEqual(r['_financial']['carr'],1250000)
        stale=r['_version'];r=self.edit(gacv=4000000)
        self.assertEqual(r['_financial']['carr'],1250000)
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049',json={'_version':stale,'carr_override':5}).status_code,409)
        self.assertEqual(self.edit(carr_override=0)['_financial']['carr'],0)
        self.assertEqual(self.edit(carr_override=None)['_financial']['carr'],2800000)
        self.assertEqual(self.edit(carr_override='')['_financial']['carr'],2800000)
        self.assertNotIn('gacv',self.get_record()['_source'])
        backup=self.client.get('/api/backup');c=sqlite3.connect(':memory:');c.deserialize(backup.content)
        saved=json.loads(c.execute("SELECT edits FROM records WHERE id='OPP049'").fetchone()[0]);c.close()
        self.assertEqual(saved['pop_months'],36);self.assertEqual(saved['gacv'],4000000)
        self.assertEqual(finance.calculate(saved)['carr'],2800000)

    def test_invalid_bundle_atomic_and_discovery(self):
        self.load();before=self.get_record()
        out=self.client.patch('/api/records/opportunities/OPP049',json={'_version':before['_version'],'stage':'Negotiation','gacv':0,'pop_months':0})
        self.assertEqual(out.status_code,422);self.assertEqual(self.get_record(),before)
        r=self.edit(stage='Negotiation',gacv=0,pop_months=36)
        self.assertEqual(r['_financial']['carr'],0);self.assertEqual(r['_financial']['annualization_months'],36)
        self.assertEqual(r['stage'],'Negotiation')
        config=self.client.get('/api/config').json()['finance']
        self.assertIn('pop_months',config['numeric_fields']);self.assertEqual(config['carr_default_pct'],70)
        fields=self.client.get('/api/finance/fields').json()['fields']
        self.assertIn(36,fields['pop_months']['examples']);self.assertIn('carr_override',fields)
        schema=self.client.get('/api/openapi.json').json()
        self.assertIn('pop_months',schema['components']['schemas']['OpportunityFinancialInputs']['properties'])
        self.assertIn('pop_months',schema['paths']['/api/records/{kind}/{rid}']['patch']['requestBody']['content']['application/json']['schema']['properties'])
        self.assertIn('pop_months',self.client.get('/api/notebook/fields').json()['opportunities'])

    def test_reports_exports_and_snapshots(self):
        self.load();self.edit(gacv=3000000,pop_months=36)
        out=self.client.post('/api/reports/runs',json={'template':'financial'});self.assertEqual(out.status_code,200,out.text)
        r=out.json();self.assertEqual(r['financial']['carr']['value'],2100000)
        section=next(s for s in r['sections'] if s['title']=='CARR estimates and manual values')
        self.assertEqual(section['rows'][0]['carr_basis'],'Estimated: 70% of GACV')
        self.edit(carr_override=1000000)
        self.assertEqual(self.client.get('/api/reports/runs/'+r['id']).json()['financial']['carr']['value'],2100000)
        path='/api/reports/runs/'+r['id']+'/export?format='
        pdf=self.client.get(path+'pdf');self.assertEqual(pdf.status_code,200)
        text='\n'.join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
        self.assertIn('70% of GACV',text);self.assertIn('2,100,000',text)
        book=load_workbook(io.BytesIO(self.client.get(path+'xlsx').content))
        cells=[c.value for ws in book for row in ws for c in row]
        self.assertIn('Estimated: 70% of GACV',cells)
        self.assertIn('Entered contract duration months',cells)

    def test_api_edit_advances_revision_and_updates_rollups(self):
        self.load();before=self.client.get('/api/revision').json()['revision']
        self.edit(gacv=100.01)
        after=self.client.get('/api/revision').json()['revision'];self.assertGreater(after,before)
        self.assertEqual(self.client.get('/api/revision').json()['revision'],after)
        values=self.client.get('/api/visuals').json()['opportunities']['values']
        self.assertEqual(values['totals']['gacv'],100.01);self.assertEqual(values['totals']['carr'],70.01)
        self.assertEqual(self.client.get('/api/visuals').headers['Cache-Control'],'no-store')

    def test_notebook_model_cannot_override_manual_carr(self):
        self.load();self.edit(gacv=3000000,carr_override=1230000)
        i=self.client.post('/api/intake',json={'title':'Duration note','body':'The contract lasts 3 years.'}).json()['id']
        with patch('app.notebook.model_proposal',AsyncMock(return_value={'fields':{'carr_override':100,'pop_months':36},'note':''})):
            out=self.client.post('/api/intake/'+i+'/propose-update',json={'kind':'opportunities','target_id':'OPP049','use_model':True})
        self.assertEqual(out.status_code,200,out.text)
        self.assertNotIn('carr_override',out.json()['fields']);self.assertEqual(out.json()['fields']['pop_months'],36)
        self.assertEqual(self.get_record()['_financial']['carr'],1230000)

if __name__=='__main__':unittest.main()
