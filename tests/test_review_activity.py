import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from app import db, pipeline, reviews
from test_crm import CRMTest, FIXTURE


class ReviewActivityTests(unittest.TestCase):
    setUp = CRMTest.setUp
    tearDown = CRMTest.tearDown
    preview = CRMTest.preview
    load = CRMTest.load

    def row(self):
        return self.client.get('/api/records/opportunities/OPP049').json()['record']

    def gaps(self):
        return self.client.get('/api/dashboard').json()['counts']['never_verified']

    def test_service_charts_filters_and_reports_share_labels_preserving_evidence(self):
        data = json.loads(json.dumps(FIXTURE))
        data['opportunities'][0]['service'] = 'Intelligence community'
        data['opportunities'].append({**data['opportunities'][0], 'id': 'OPP050',
                                      'service': '  INTELLIGENCE   COMMUNITY  '})
        draft = self.preview(data)
        self.client.post('/api/imports/'+draft['id']+'/apply')
        original = self.row()
        digest = pipeline.digest(original)
        self.assertEqual(original['_service'], 'Intelligence Community')
        self.assertEqual(original['service'], 'Intelligence community')
        self.assertEqual(original['_source']['service'], 'Intelligence community')
        self.assertEqual(self.client.get('/api/dashboard').json()['services'], {'Intelligence Community': 2})
        chart = self.client.get('/api/visuals').json()['overview'][1]['rows']
        self.assertEqual([(r['label'], r['value']) for r in chart], [('Intelligence Community', 2)])
        for value in ('Intelligence community', 'Intelligence Community', ' intelligence   community '):
            self.assertEqual(self.client.get('/api/records/opportunities', params={'service': value}).json()['total'], 2)
            report = self.client.post('/api/reports/preview', json={'template': 'pipeline', 'service': value}).json()
            self.assertEqual(report['metrics']['opportunities'], 2)
            self.assertEqual(report['sections'][1]['rows'][0]['group'], 'Intelligence Community')
        options = self.client.get('/api/reports/options').json()
        self.assertEqual(options['filters']['service'], ['Intelligence Community'])
        self.assertEqual(pipeline.digest(self.row()), digest)
        self.assertEqual(self.row()['_version'], 1)

    def test_direct_api_write_counts_but_import_read_noop_and_stale_write_do_not(self):
        self.load()
        self.assertIsNone(self.row()['_review'])
        self.assertEqual(self.gaps(), 1)
        token = self.client.post('/api/integrations', json={'name': 'Local AI test', 'scope': 'write', 'expires_days': 1}).json()
        self.client.cookies.clear()
        self.client.headers['X-CRM-API-Key'] = token['token']
        before = self.row()
        same = self.client.patch('/api/records/opportunities/OPP049', json={'_version': before['_version'], 'owner': before['owner']}).json()
        self.assertIsNone(same['_review'])
        written = self.client.patch('/api/records/opportunities/OPP049', json={'_version': same['_version'], 'gacv': 1000000}).json()
        self.assertEqual(written['_review']['basis'], 'API update')
        self.assertEqual(written['_review']['actor'], 'api:'+token['id']+':Local AI test')
        self.assertEqual(written['_source'], before['_source'])
        self.assertFalse(written.get('last_verified'))
        self.assertEqual(self.row()['_review'], written['_review'])
        self.assertEqual(self.gaps(), 0)
        self.assertEqual(self.client.get('/api/records/opportunities?view=never_verified').json()['total'], 0)
        self.assertEqual(self.client.patch('/api/records/opportunities/OPP049', json={'_version': same['_version'], 'owner': 'Stale'}).status_code, 409)
        unchanged = self.client.patch('/api/records/opportunities/OPP049', json={'_version': written['_version'], 'gacv': 1000000}).json()
        self.assertEqual(unchanged['_review'], written['_review'])
        self.assertEqual(self.client.post('/api/reports/preview', json={'template': 'pipeline'}).json()['metrics']['never_reviewed'], 0)

    def test_pending_notebook_proposal_does_not_count_until_accepted(self):
        self.load()
        item = self.client.post('/api/intake', json={'title': 'Example review', 'body': 'Requested next step', 'origin': 'Synthetic note'}).json()
        proposal = self.client.post('/api/intake/'+item['id']+'/propose-update', json={'kind': 'opportunities', 'target_id': 'OPP049', 'use_model': False})
        self.assertEqual(proposal.status_code, 200, proposal.text)
        self.assertIsNone(self.row()['_review'])
        applied = self.client.post('/api/intake/'+item['id']+'/apply-update', json={'fields': {'nextstep': 'Schedule example discussion'}})
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(self.row()['_review']['basis'], 'Accepted evidence update')
        self.assertEqual(self.gaps(), 0)

    def test_pending_pipeline_proposal_does_not_count_until_applied(self):
        self.load()
        with patch.dict('os.environ', {'CRM_DISABLE_JOB_WORKER': '1', 'OPENAI_BASE_URL': 'http://local.test/v1', 'CRM_MODEL': 'test'}):
            response = self.client.post('/api/ai/jobs', json={'ids': ['OPP049'], 'title': 'Synthetic review'})
        self.assertEqual(response.status_code, 200, response.text)
        jid = response.json()['id']
        row = self.row()
        proposal = {'id': 'OPP049', 'stage': 'Discovery', 'reason': 'Example evidence reviewed.',
                    'citations': [{'field': 'note', 'quote': row['note']}], 'milestones': [],
                    'historical': True, 'source_date': row['date'], 'source_refs': row['refs']}
        with db.connect() as c:
            c.execute("UPDATE ai_job_items SET status='Ready',result=? WHERE job_id=?", (json.dumps(proposal), jid))
            c.execute("UPDATE ai_jobs SET status='Awaiting review' WHERE id=?", (jid,))
        self.assertEqual(self.gaps(), 1)
        applied = self.client.post('/api/ai/jobs/'+jid+'/apply', json={'ids': ['OPP049']})
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(self.row()['_review']['basis'], 'Accepted AI pipeline review')
        self.assertEqual(self.gaps(), 0)

    def test_historical_backfill_preserves_dates_and_survives_restart(self):
        self.load()
        before = self.row()
        at = '2026-10-02T00:30:00+00:00'
        with db.connect() as c:
            c.execute("DELETE FROM schema_migrations WHERE name='review_activity_v1'")
            c.execute("INSERT INTO audit(at,kind,record_id,action,before_json,after_json,actor) VALUES(?,?,?,?,?,?,?)",
                      (at, 'opportunities', 'OPP049', 'apply reviewed pipeline assessment',
                       json.dumps(before), json.dumps({**before, 'progress_stage': 'Discovery'}), 'local owner'))
            # A later import must not reset activity.
            db.audit(c, 'opportunities', 'OPP049', 'reimport', before, {**before, 'note': 'New source'})
        db.init()
        reviewed = self.row()['_review']
        self.assertEqual(reviewed['at'], at)
        self.assertEqual(reviewed['date'], '2026-10-01')
        self.assertEqual(self.row()['_source'], before['_source'])
        self.assertEqual(self.row()['_version'], before['_version'])
        db.init()
        self.assertEqual(self.row()['_review'], reviewed)
        with patch('app.main.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 30, tzinfo=timezone.utc)
            self.assertEqual(self.client.get('/api/dashboard').json()['counts']['stale_30'], 1)
            self.assertEqual(self.client.get('/api/records/opportunities?view=stale_60').json()['total'], 1)
            self.assertEqual(self.client.get('/api/records/opportunities?view=stale_90').json()['total'], 0)
        report = self.client.post('/api/reports/preview', json={'template': 'custom', 'as_of': '2026-11-30', 'date_from': '2026-10-01', 'date_to': '2026-10-01', 'columns': ['id', 'review_date', 'review_basis', 'last_verified']}).json()
        self.assertEqual(report['metrics']['opportunities'], 1)
        self.assertEqual(report['sections'][0]['rows'][0]['review_date'], '2026-10-01')
        self.assertEqual(self.client.post('/api/reports/preview', json={'template': 'pipeline', 'date_from': '2026-10-02'}).json()['metrics']['opportunities'], 0)

    def test_explicit_owner_date_remains_a_separate_fallback(self):
        data = json.loads(json.dumps(FIXTURE))
        data['opportunities'][0]['last_verified'] = '2026-10-15'
        draft = self.preview(data)
        self.client.post('/api/imports/'+draft['id']+'/apply')
        self.assertEqual(self.row()['_review']['basis'], 'Explicit owner verification')
        self.assertEqual(self.row()['_review']['date'], '2026-10-15')
        self.assertEqual(self.gaps(), 0)
        self.assertEqual(reviews.review_date(self.row()), '2026-10-15')

    def test_accepted_intake_creation_and_link_count(self):
        self.load()
        for target in ('OPP049', ''):
            item = self.client.post('/api/intake', json={'title': 'Example evidence', 'body': 'Synthetic body'}).json()
            response = self.client.post('/api/intake/'+item['id']+'/review', json={'decision': 'accept', 'opportunity_id': target, 'fields': {'initiative': 'Synthetic new pursuit'}})
            self.assertEqual(response.status_code, 200, response.text)
        rows = self.client.get('/api/records/opportunities').json()['records']
        self.assertEqual({r['_review']['basis'] for r in rows}, {'Accepted evidence creation', 'Accepted evidence link'})
