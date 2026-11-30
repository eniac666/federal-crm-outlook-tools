import os
import unittest
from unittest.mock import patch
import server

class BoundaryTests(unittest.TestCase):
    @patch.dict(os.environ, {'CRM_ALLOWED_SUB': 'owner', 'FEDERAL_CRM_API_KEY': 'secret-for-test'})
    def test_denies_other_member(self):
        with patch.object(server, 'request_json', return_value={'sub': 'someone-else'}) as call:
            with self.assertRaises(server.SafeError):
                server.execute('crm_dashboard', {}, {'Authorization': 'Bearer test'})
            self.assertEqual(call.call_count, 1)

    def test_denies_missing_member_token(self):
        with self.assertRaises(server.SafeError): server.execute('crm_dashboard', {}, {})

    def test_denies_path_traversal(self):
        with self.assertRaises(server.SafeError):
            server.execute('crm_get_record', {'kind': 'opportunities', 'record_id': '../integrations'}, {})

    @patch.dict(os.environ, {'CRM_ALLOWED_SUB': 'owner', 'FEDERAL_CRM_API_KEY': 'secret-for-test'})
    def test_forwards_both_credentials_and_version(self):
        with patch.object(server, 'request_json', side_effect=[{'sub': 'owner'}, {'id': 'OPP001'}, {'record':{'id':'OPP001','nextstep':'Reviewed action','_version':8}}]) as call:
            server.execute('crm_update_record', {'kind': 'opportunities', 'record_id': 'OPP001', 'version': 7, 'fields': {'nextstep': 'Reviewed action'}}, {'Authorization': 'Bearer member-token'})
            args = call.call_args_list[1].args
            self.assertEqual(args[1]['Authorization'], 'Bearer member-token')
            self.assertEqual(args[1]['X-CRM-API-Key'], 'secret-for-test')
            self.assertEqual(args[1]['X-CRM-Request'], '1')
            self.assertEqual(args[3]['_version'], 7)

    @patch.dict(os.environ, {'CRM_ALLOWED_SUB': 'owner', 'FEDERAL_CRM_API_KEY': 'secret-for-test'})
    def test_preserves_source_snapshots(self):
        with patch.object(server, 'request_json', return_value={'sub': 'owner'}) as call:
            with self.assertRaises(server.SafeError):
                server.execute('crm_update_record', {'kind': 'opportunities', 'record_id': 'OPP001', 'version': 7, 'fields': {'_source': {}}}, {'Authorization': 'Bearer test'})
            self.assertEqual(call.call_count, 1)

    def test_write_tools_are_annotated(self):
        for name in ['crm_update_record', 'crm_create_intake', 'crm_analyze_intake', 'crm_review_intake']:
            self.assertFalse(server.BY_NAME[name]['annotations']['readOnlyHint'])

    @patch.dict(os.environ, {'CRM_ALLOWED_SUB': 'owner', 'CRM_PLATFORM_TOKEN': 'gateway-token','TRUST_KAMIWAZA_GATEWAY':'true'})
    def test_gateway_identity_binds_owner(self):
        headers = {'x-kz-tool-gateway-attested': 'v1', 'x-user-id': 'owner', 'x-user-signature': 'signed-by-platform'}
        self.assertEqual(server.authorize(headers), 'Bearer gateway-token')
        headers['x-user-id'] = 'another-member'
        with self.assertRaises(server.SafeError): server.authorize(headers)

    def test_attested_identity_is_disabled_by_default(self):
        with patch.dict(os.environ, {'TRUST_KAMIWAZA_GATEWAY':'false','CRM_ALLOWED_SUB':'owner','CRM_PLATFORM_TOKEN':'gateway-token'}):
            with self.assertRaises(server.SafeError):
                server.authorize({'x-kz-tool-gateway-attested':'v1','x-user-id':'owner','x-user-signature':'forged'})

    def test_unsupported_gateway_marker_denied(self):
        with self.assertRaises(server.SafeError):
            server.authorize({'x-kz-tool-gateway-attested': 'yes', 'x-user-id': 'owner'})

class OutlookToolsTests(unittest.TestCase):
    def test_large_history_keeps_record_readable(self):
        r={'record':{'id':'OPP001','gacv':1000,'note':'Owner evidence'},'related':{},'history':[{'seq':i,'before':{'note':'a'*30000},'after':{'note':'b'*30000}} for i in range(8)]}
        out=server.record_result(r)
        self.assertEqual(out['record'],r['record']);self.assertEqual(len(out['history']),5)
        self.assertEqual(out['history'][0]['changed_fields'],['note'])
        self.assertLess(len(str(out)),5000)
    def test_read_tools_are_read_only_and_do_not_accept_arbitrary_urls(self):
        for name in ['crm_outlook_status','crm_outlook_folders','crm_outlook_search','crm_outlook_read_message']:
            self.assertTrue(server.BY_NAME[name]['annotations']['readOnlyHint'])
        with self.assertRaises(server.SafeError):server.validate({'q':'mail','url':'http://evil.test'},server.BY_NAME['crm_outlook_search']['inputSchema'])
        with self.assertRaises(server.SafeError):server.validate({'message_id':'../config','account_id':'abc'},server.BY_NAME['crm_outlook_read_message']['inputSchema'])
        with self.assertRaises(server.SafeError):server.validate({'folders':['ok',3]},server.BY_NAME['crm_outlook_search']['inputSchema'])
    @patch.dict(os.environ, {'CRM_ALLOWED_SUB': 'owner', 'FEDERAL_CRM_API_KEY': 'secret-for-test'})
    def test_search_and_read_use_crm_reader_and_both_credentials(self):
        cases=[('crm_outlook_search',{'q':'SSIO','limit':5},'/outlook/search','POST'),('crm_outlook_read_message',{'message_id':'abc','account_id':'account1'},'/outlook/cached-messages/abc?account=account1','GET')]
        for name,args,path,method in cases:
            with patch.object(server,'request_json',side_effect=[{'sub':'owner'},{'read_only':True}]) as call:
                result=server.execute(name,args,{'Authorization':'Bearer member-token'})
                self.assertFalse(result['isError']);self.assertEqual(call.call_args.args[0],server.CRM+path)
                self.assertEqual(call.call_args.args[2],method);self.assertEqual(call.call_args.args[1]['X-CRM-API-Key'],'secret-for-test')

if __name__ == '__main__': unittest.main()
