import io
import unittest
from copy import deepcopy
from openpyxl import load_workbook
from app import finance
from test_crm import CRMTest, FIXTURE


class NetDefaultTests(unittest.TestCase):
    def test_default_share_applies_once_with_or_without_a_partner_route(self):
        for route in ('Unknown','Partner',''):
            value=finance.calculate({'gacv':1000000,'deal_route':route})
            self.assertEqual(value['net_to_kz'],700000)
            self.assertEqual(value['carr'],700000)
            self.assertEqual(value['calculated_take_pct'],30)
            self.assertTrue(value['net_default_used'])
            self.assertTrue(value['net_to_kz_is_estimate'])
            self.assertEqual(value['net_to_kz_basis'],'Estimated: 70% of GACV')
            self.assertIsNone(value['recurring_net'])
            self.assertIsNone(value['arr'])

    def test_entered_percentage_and_direct_route_override_default(self):
        for take in (0,20,35,100):
            value=finance.calculate({'gacv':1000000,'partner_take_pct':take,'partner_take_source':'Actual'})
            self.assertEqual(value['net_to_kz'],1000000*(1-take/100))
            self.assertFalse(value['net_default_used'])
        value=finance.calculate({'gacv':1000000,'deal_route':'Direct','partner_take_pct':30})
        self.assertEqual(value['net_to_kz'],1000000)
        self.assertEqual(value['calculated_take_pct'],0)
        # An entered value is retained even while its evidence basis needs clarification.
        value=finance.calculate({'gacv':1000000,'partner_take_pct':20})
        self.assertEqual(value['net_to_kz'],800000)
        self.assertIn('source unconfirmed',value['take_source'])

    def test_po_is_already_net_and_is_not_reduced_again(self):
        value=finance.calculate({'gacv':2000000,'contract_face_value':3000000,'pop_months':36,
                                 'partner_take_pct':30,'partner_take_source':'Assumed'})
        self.assertEqual(value['net_to_kz'],1000000)
        self.assertEqual(value['calculated_take_pct'],50)
        self.assertFalse(value['net_default_used'])
        self.assertEqual(value['net_to_kz_basis'],'Annualized Kamiwaza PO')
        for extra in ({},{'pop_months':36,'pop_status':'Conflicting evidence'}):
            blocked=finance.calculate({'gacv':2000000,'contract_face_value':3000000,**extra})
            self.assertIsNone(blocked['net_to_kz'])
            self.assertEqual(blocked['carr'],1400000)

    def test_zero_unknown_and_manual_carr_stay_distinct(self):
        self.assertEqual(finance.calculate({'gacv':0})['net_to_kz'],0)
        self.assertIsNone(finance.calculate({})['net_to_kz'])
        value=finance.calculate({'gacv':1000000,'carr_override':800000})
        self.assertEqual(value['carr'],800000)
        self.assertEqual(value['net_to_kz'],700000)
        self.assertEqual(value['carr_basis'],'Manual')


class NetReportTests(unittest.TestCase):
    setUp=CRMTest.setUp
    tearDown=CRMTest.tearDown
    preview=CRMTest.preview

    def test_api_reports_exports_and_visuals_share_net_default(self):
        data=deepcopy(FIXTURE)
        data['opportunities'][0].update(gacv=1000000,gacv_basis='Estimate')
        data['opportunities'].append({'id':'OPP050','initiative':'Example contracted scope',
            'gacv':2000000,'contract_face_value':1200000,'pop_months':12})
        p=self.preview(data);self.client.post('/api/imports/'+p['id']+'/apply')
        before=self.client.get('/api/records/opportunities/OPP049').json()['record']
        self.assertEqual(before['_financial']['net_to_kz'],700000)
        self.assertNotIn('partner_take_pct',before['_source'])
        self.assertEqual(self.client.get('/api/config').json()['finance']['partner_default_take_pct'],30)
        self.assertEqual(self.client.get('/api/finance/fields').json()['net_default_pct'],70)
        response=self.client.post('/api/reports/runs',json={'template':'financial'})
        self.assertEqual(response.status_code,200,response.text)
        report=response.json()
        self.assertEqual(report['financial']['net_to_kz']['value'],1900000)
        self.assertEqual(report['financial']['net_to_kz']['records'],2)
        self.assertEqual(report['financial']['net_to_kz']['default_estimate_records'],1)
        basis=next(s for s in report['sections'] if s['title']=='Net to Kamiwaza calculation basis')
        self.assertEqual(next(r for r in basis['rows'] if r['id']=='OPP049')['net_to_kz_basis'],'Estimated: 70% of GACV')
        self.assertTrue(any('partner deduction is applied once' in note for note in report['notes']))
        path='/api/reports/runs/'+report['id']+'/export?format='
        workbook=load_workbook(io.BytesIO(self.client.get(path+'xlsx').content))
        self.assertTrue(any('Estimated: 70% of GACV' in str(cell.value) for sheet in workbook for row in sheet for cell in row))
        summary=self.client.get('/api/visuals').json()['opportunities']['values']
        self.assertEqual(summary['totals']['net_to_kz'],1900000)
        self.assertEqual(summary['net_by_basis']['Estimated: 70% of GACV'],700000)
        after=self.client.get('/api/records/opportunities/OPP049').json()['record']
        self.assertEqual(before['_source'],after['_source'])
        self.assertEqual(before['_version'],after['_version'])
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049',json={'_version':after['_version'],'net_to_kz_basis':'Fake actual'}).status_code,422)
