"""Report snapshots, relationship analysis and portable exports for the local CRM."""
import csv
import io
import itertools
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from html import escape
from zoneinfo import ZoneInfo
from . import db, importer, finance, pipeline, report_charts, reviews, taxonomy

TEMPLATES = [
 ('executive','Executive review','Portfolio, financial coverage, ownership and next actions.'),
 ('financial','Contract value and revenue','GACV, partner take, Net to KZ, pipeline CARR, CARR, ARR and evidence gaps.'),
 ('pipeline','Pipeline by stage','Owner decisions and source status with service and owner breakdowns.'),
 ('agencies','Agency and owner coverage','Where the portfolio is concentrated and who owns the next conversation.'),
 ('actions','Action and deadline review','Confirmed dates, original timing, owners and linked pursuits.'),
 ('relationships','Contact coverage','Government, partner and support classifications with exact opportunity links.'),
 ('network','Opportunity connections','Scope references, shared contacts, coordination clusters and focus candidates.'),
 ('contact_network','Contact connections','People associated through the same pursuits, with evidence and role boundaries.'),
 ('review','Review and data gaps','Missing sponsors, unassigned accounts, applied review activity and financial evidence gaps.'),
 ('evidence','Evidence and source coverage','Source records, linked pursuits and retained coverage limitations.'),
 ('activity','Change history','Recorded owner edits, imports and review decisions within a date range.'),
 ('custom','Custom register','Choose a register, columns and filters for a reusable report.'),
]
FIELDS = {
 'opportunities': [('id','Opportunity ID'),('initiative','Initiative'),('group','Government group'),('service','Service'),('owner','Owner'),('stage','Pipeline stage'),('stage_basis','Stage basis'),('progress_milestones','Engagement milestones'),('progress_reason','Progress evidence'),('progress_historical','Historical evidence'),('status','Source status'),('gov','Government contact'),('partner','Partner route'),('contact_coverage','Contact coverage'),('review_date','Latest applied activity date'),('review_basis','Activity basis'),('last_verified','Explicit owner verification date'),('nextstep','Next step'),('overlap','Scope boundaries'),('refs','Source references'),('note','Limitations'),('value','Opportunity value USD'),('value_high','Upper value USD'),('value_basis','Value basis'),('value_period','Value period'),('value_rollup','Rollup'),('reported_funded_amount','Reported funding USD'),('reported_carr','Reported CARR USD'),('gacv','GACV USD'),('net_to_kz','Net to Kamiwaza USD'),('net_to_kz_basis','Net calculation basis'),('carr','CARR USD'),('carr_basis','CARR basis'),('carr_override','Manual CARR USD'),('contracted_carr','Contracted recurring allocation USD'),('arr','ARR USD'),('pop_months','Entered contract duration months'),('annualization_months','Effective period months'),('pop_start','Period start'),('pop_end','Period end'),('pop_status','Period evidence')],
 'contacts': [('id','Contact ID'),('name','Name'),('organization','Organization'),('role','Role'),('kind','Source classification'),('email','Email'),('opportunities','Opportunity IDs'),('refs','Source references'),('note','Limitations')],
 'actions': [('id','Action ID'),('text','Action'),('owner','Owner'),('opportunities','Opportunity IDs'),('due_date','Confirmed due date'),('timing','Source timing'),('status','Status'),('basis','Basis'),('refs','Source references')],
 'sources': [('id','Source ID'),('title','Title'),('kind','Type'),('date','Source date'),('who','Participants'),('scope','Location'),('note','Limitations')],
}

def today(): return datetime.now(ZoneInfo(os.getenv('CRM_TIMEZONE','America/Denver'))).date()
def stage(r): return pipeline.stage(r)
def missing_owner(r): return str(r.get('owner','')).strip().lower() in ('','unassigned','tbd','not assigned')
def missing_contact(r): return str(r.get('contact_coverage','')).lower() != 'named contact'
def text(v): return json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else '' if v is None else str(v)
def iso_date(v):
    try: return date.fromisoformat(str(v)[:10]) if re.match(r'^\d{4}-\d{2}-\d{2}(?:$|T)',str(v)) else None
    except ValueError: return None
def section(title, columns, rows): return {'title':title,'columns':[{'key':k,'label':v} for k,v in columns],'rows':rows,'total':len(rows)}

def normalize(spec):
    if not isinstance(spec,dict): raise ValueError('Expected a report definition.')
    allowed = {'template','q','service','group','owner','stage','date_from','date_to','as_of','view','dataset','columns','min_shared','include_partner','focus_id','pdf_rows','title'}
    out = {k:v for k,v in spec.items() if k in allowed}
    out.setdefault('template','executive')
    if out['template'] not in {t[0] for t in TEMPLATES}: raise ValueError('Unknown report template.')
    for key in ['date_from','date_to','as_of']:
        if out.get(key):
            try: date.fromisoformat(str(out[key]))
            except ValueError: raise ValueError(f'Invalid {key}.')
    if out.get('date_from') and out.get('date_to') and out['date_to'] < out['date_from']: raise ValueError('Date range is reversed.')
    out['as_of'] = out.get('as_of') or today().isoformat()
    out['dataset'] = out.get('dataset') or 'opportunities'
    if out['dataset'] not in FIELDS: raise ValueError('Unknown register.')
    out['min_shared'] = max(1,min(20,int(out.get('min_shared') or 2)))
    out['include_partner'] = out.get('include_partner') in (True,'true','1',1)
    out['pdf_rows'] = max(0,min(1000,int(out.get('pdf_rows',30))))
    cols = out.get('columns') or []
    if not isinstance(cols,list) or any(c not in dict(FIELDS[out['dataset']]) for c in cols): raise ValueError('Unknown report column.')
    if len(json.dumps(out)) > 12000: raise ValueError('Report definition is too large.')
    return out

def in_dates(value, spec):
    if not spec.get('date_from') and not spec.get('date_to'): return True
    value = iso_date(value)
    return bool(value and (not spec.get('date_from') or value.isoformat() >= spec['date_from']) and (not spec.get('date_to') or value.isoformat() <= spec['date_to']))

def network(opps, contacts, actions, spec):
    indexed = {r['id']:r for r in opps}
    edges = defaultdict(lambda:{'explicit':set(),'contacts':set()})
    bycontact = {r['id']:r for r in contacts}
    contact_links = {}
    for r in opps:
        for other in importer.links(r.get('overlap')) & indexed.keys() - {r['id']}:
            edges[tuple(sorted((r['id'],other)))]['explicit'].add(r['id'])
    for r in contacts:
        linked = importer.links(r.get('opportunities')) & indexed.keys()
        contact_links[r['id']] = linked
        for pair in itertools.combinations(sorted(linked),2): edges[pair]['contacts'].add(r['id'])
    action_counts = Counter(oid for a in actions if str(a.get('status','')).lower() != 'done' for oid in importer.links(a.get('opportunities')) & indexed.keys())
    rows, graph_edges, degrees = [], [], Counter()
    for (a,b), e in edges.items():
        specific = {cid for cid in e['contacts'] if 'partner' not in str(bycontact[cid].get('kind','')).lower()}
        selected_contacts = e['contacts'] if spec['include_partner'] else specific
        if not e['explicit'] and len(selected_contacts) < spec['min_shared']: continue
        if spec.get('focus_id') and spec['focus_id'] not in (a,b): continue
        for oid in (a,b): degrees[oid] += 1
        row = {'a':a,'a_title':indexed[a]['initiative'],'b':b,'b_title':indexed[b]['initiative'],
               'basis':'Scope reference and shared contacts' if e['explicit'] and e['contacts'] else 'Scope reference' if e['explicit'] else 'Shared contacts',
               'shared_contacts':len(e['contacts']),'nonpartner_contacts':len(specific),
               'names':'; '.join(bycontact[c]['name'] for c in sorted(e['contacts'])),
               'contact_ids':'; '.join(sorted(e['contacts'])),
               'scope_note':'\n'.join(f"{oid}: {indexed[oid].get('overlap','')}" for oid in sorted(e['explicit'])),
               'source_refs':'; '.join(dict.fromkeys(str(indexed[oid].get('refs','')) for oid in (a,b))),
               'open_actions':action_counts[a]+action_counts[b],
               'owner_gaps':sum(missing_owner(indexed[oid]) for oid in (a,b))}
        rows.append(row)
    rows.sort(key=lambda r:(-('Scope reference' in r['basis']),-r['nonpartner_contacts'],-r['shared_contacts'],r['a'],r['b']))
    adjacency = defaultdict(set)
    for r in rows: adjacency[r['a']].add(r['b']);adjacency[r['b']].add(r['a'])
    components, visited = [], set()
    for oid in sorted(adjacency):
        if oid in visited: continue
        queue, ids = [oid], set()
        while queue:
            n=queue.pop()
            if n in ids: continue
            ids.add(n);queue.extend(adjacency[n]-ids)
        visited |= ids
        components.append({'opportunities':'; '.join(sorted(ids)),'count':len(ids),
            'groups':'; '.join(sorted({indexed[n].get('group','') for n in ids})),
            'owner_gaps':sum(missing_owner(indexed[n]) for n in ids),
            'open_actions':sum(action_counts[n] for n in ids)})
    components.sort(key=lambda r:(-r['count'],-r['owner_gaps']))
    focus = [{'id':oid,'initiative':indexed[oid]['initiative'],'connections':count,
              'owner':indexed[oid].get('owner',''),'owner_gap':'Yes' if missing_owner(indexed[oid]) else 'No',
              'contact_gap':'Yes' if missing_contact(indexed[oid]) else 'No','open_actions':action_counts[oid],
              'nextstep':indexed[oid].get('nextstep',''),'refs':indexed[oid].get('refs','')}
             for oid,count in degrees.most_common()]
    bridges = [{'id':c['id'],'name':c['name'],'organization':c.get('organization',''),'kind':c.get('kind',''),
                'opportunity_count':len(contact_links[c['id']]),'opportunities':'; '.join(sorted(contact_links[c['id']])),
                'refs':c.get('refs',''),'note':c.get('note','')}
               for c in contacts if len(contact_links[c['id']]) >= 2]
    bridges.sort(key=lambda r:(-r['opportunity_count'],r['name']))
    visible_rows = rows[:65]
    node_ids = sorted({r[k] for r in visible_rows for k in ('a','b')})
    graph = {'nodes':[{'id':oid,'label':indexed[oid]['initiative'],'group':taxonomy.service_name(indexed[oid].get('service')),'connections':degrees[oid]} for oid in node_ids],
             'edges':[{'source':r['a'],'target':r['b'],'basis':r['basis'],'shared':r['shared_contacts']} for r in visible_rows],
             'total_edges':len(rows),'shown_edges':len(visible_rows),'kind':'opportunities'}
    counts = {'explicit_pairs':sum(bool(e['explicit']) for e in edges.values()),
              'shared_contact_pairs':sum(bool(e['contacts']) for e in edges.values()),
              'bridge_contacts':len(bridges),'displayed_pairs':len(rows)}
    return rows,components,focus,bridges,graph,counts

def build(spec):
    spec = normalize(spec)
    with db.connect() as c:
        c.execute('BEGIN')
        data = {k:db.records(c,k) for k in db.KINDS}
        audits = [dict(r) for r in c.execute('SELECT seq,at,kind,record_id,action FROM audit ORDER BY seq DESC')]
        latest = c.execute("SELECT filename,digest,applied_at,payload FROM imports WHERE status='applied' ORDER BY applied_at DESC LIMIT 1").fetchone()
    template = spec['template']; asof = date.fromisoformat(spec['as_of'])
    opps = data['opportunities']
    for key in ['service','group','owner']:
        if spec.get(key): opps=[r for r in opps if (taxonomy.service_name(r.get(key)) if key=='service' else str(r.get(key,''))) == (taxonomy.service_name(spec[key]) if key=='service' else spec[key])]
    if spec.get('stage'): opps=[r for r in opps if stage(r) == spec['stage']]
    if spec.get('q'): opps=[r for r in opps if spec['q'].casefold() in json.dumps({k:v for k,v in r.items() if not k.startswith('_')},ensure_ascii=False).casefold()]
    if template not in ('actions','activity','evidence'):
        opps = [r for r in opps if in_dates(reviews.review_date(r),spec)]
    if spec.get('view')=='unassigned': opps=[r for r in opps if missing_owner(r)]
    if spec.get('view')=='missing_contacts': opps=[r for r in opps if missing_contact(r)]
    if spec.get('view')=='never_verified': opps=[r for r in opps if not reviews.review_date(r)]
    ids = {r['id'] for r in opps}
    scoped = len(opps)!=len(data['opportunities']) or any(spec.get(k) for k in ['q','service','group','owner','stage','view'])
    contacts = [r for r in data['contacts'] if not scoped or importer.links(r.get('opportunities')) & ids]
    actions = [r for r in data['actions'] if (not scoped or importer.links(r.get('opportunities')) & ids) and (template!='actions' or in_dates(r.get('due_date'),spec))]
    source_refs = set(re.findall(r'[A-Za-z0-9_-]+',';'.join(str(r.get('refs','')) for r in opps)))
    sources = [r for r in data['sources'] if (not scoped or r['id'] in source_refs) and (template!='evidence' or in_dates(r.get('date'),spec))]
    prepared = []
    for r in opps:
        f=finance.calculate(r)
        verified=iso_date(reviews.review_date(r))
        prepared.append({**{k:v for k,v in r.items() if not k.startswith('_')},'service':taxonomy.service_name(r.get('service')),'stage':stage(r),'stage_basis':pipeline.assessment(r)['basis'],
            'review_date':reviews.review_date(r),'review_basis':(r.get('_review') or {}).get('basis',''),
            'review_age':(asof-verified).days if verified else None,**{k:v for k,v in f.items() if k not in ['issues']},
            'financial_issues':'; '.join(f['issues'])})
    stages = Counter(r['stage'] for r in prepared)
    def sums(key):
        vals=[r[key] for r in prepared if r.get(key) is not None and finance.included(r)]
        return {'value':round(sum(vals),2) if vals else None,'records':len(vals),'missing':len(prepared)-len(vals)}
    financial = {k:sums(k) for k in ['gacv','net_to_kz','recurring_net','one_time_annual','pipeline_carr','carr','contracted_carr','arr']}
    financial['net_to_kz'].update(default_estimate_records=sum(r['net_default_used'] and finance.included(r) for r in prepared),
        estimate_records=sum(r['net_to_kz_is_estimate'] and finance.included(r) for r in prepared))
    overdue = [r for r in actions if str(r.get('status','')).lower()!='done' and iso_date(r.get('due_date')) and iso_date(r['due_date'])<asof]
    metrics = {'opportunities':len(opps),'contacts':len(contacts),'actions':len(actions),'sources':len(sources),
               'unassigned':sum(missing_owner(r) for r in opps),'missing_contacts':sum(missing_contact(r) for r in opps),
               'never_reviewed':sum(not reviews.review_date(r) for r in opps),'overdue_actions':len(overdue)}
    columns=FIELDS['opportunities']; financial_cols=[('id','ID'),('initiative','Initiative'),('value','Opportunity value USD'),('value_high','Upper opportunity value USD'),('value_scope','Value scope'),('financial_notes','Value evidence notes'),('value_basis','Opportunity value basis'),('value_period','Value period'),('value_rollup','Rollup'),('value_as_of','Value evidence date'),('pop_status','Performance period evidence'),('reported_funded_amount','Reported total funding USD'),('reported_funded_arr','Reported funded ARR USD'),('reported_carr','Reported CARR USD'),('reported_arr','Reported billing ARR USD'),('gacv','GACV USD'),('prime_partner','Prime or partner'),('calculated_take_pct','Partner take %'),('take_source','Take source'),('net_to_kz','Net to Kamiwaza USD'),('net_to_kz_basis','Net calculation basis'),('contract_status','Contract status'),('recurring_net','Recurring USD'),('one_time_annual','One time annual allocation USD'),('pipeline_carr','Pipeline CARR USD'),('carr','CARR USD'),('carr_basis','CARR basis'),('carr_override','Manual CARR USD'),('contracted_carr','Contracted recurring allocation USD'),('arr','ARR USD'),('gacv_basis','Gross basis'),('net_basis','Net basis'),('contract_ref','PO reference'),('contract_face_value','PO total USD'),('funded_amount','Funded total USD'),('pop_months','Entered contract duration months'),('annualization_months','Effective period months'),('pop_start','Period start'),('pop_end','Period end'),('contract_url','PO document'),('financial_issues','Missing inputs or evidence')]
    sections=[]; graph=None; notes=[]
    summary=[f"{len(opps):,} opportunities in this report, with {len(contacts):,} linked or in-scope contacts and {len(actions):,} actions.",
             f"{metrics['unassigned']:,} opportunities need an owner, {metrics['missing_contacts']:,} need government contact confirmation, and {metrics['never_reviewed']:,} have no applied review activity."]
    groupcols=[('group','Group'),('count','Opportunities'),('unassigned','Owner gaps'),('contact_gaps','Contact gaps'),('unreviewed','No applied review yet')]
    def grouping(key):
        result=[]
        for name in sorted({str(r.get(key) or 'Unspecified') for r in prepared}):
            rs=[r for r in prepared if str(r.get(key) or 'Unspecified')==name]
            result.append({'group':name,'count':len(rs),'unassigned':sum(missing_owner(r) for r in rs),'contact_gaps':sum(missing_contact(r) for r in rs),'unreviewed':sum(not r.get('review_date') for r in rs)})
        return sorted(result,key=lambda r:-r['count'])
    if template in ('executive','pipeline'):
        sections.extend([section('Pipeline stage',groupcols,grouping('stage')),section('Service portfolio',groupcols,grouping('service'))])
    if template in ('executive','financial'):
        valued=sorted([r for r in prepared if any(finance.number(r,k) is not None for k in finance.MONEY)],key=lambda r:(r.get('gacv_basis')=='Estimate',r['id']))
        sections.append(section('CARR estimates and manual values',[('id','ID'),('initiative','Opportunity'),('gacv','GACV USD'),('carr','CARR USD'),('carr_basis','CARR basis')],[r for r in valued if finance.included(r) and r.get('carr') is not None]))
        notes.append('CARR uses a manual annual amount when entered; otherwise it is estimated at 70% of GACV, at every stage. Clearing the manual amount restores automatic calculation. Contracted recurring allocation and billing ARR remain separate measures. Estimated CARR is not proof of contracted revenue.')
        sections.append(section('Included deal values',[('id','ID'),('initiative','Opportunity'),('gacv','GACV USD'),('value','Opportunity value USD'),('value_period','Value period'),('value_basis','Value basis')],[r for r in valued if finance.included(r)]))
        notes.append('Net to Kamiwaza defaults to 70% of GACV after a conservative 30% partner allowance. The partner deduction is applied once. Entered partner percentages, confirmed direct routes and annualizable Kamiwaza PO amounts take precedence. Estimates remain labeled; a missing or conflicting PO period remains unresolved. CARR uses its separate manual override or 70% gross default.')
        sections.append(section('Net to Kamiwaza calculation basis',[('id','ID'),('initiative','Opportunity'),('gacv','GACV USD'),('net_to_kz','Net to Kamiwaza USD'),('net_to_kz_basis','Calculation basis')],[r for r in valued if finance.included(r) and r.get('net_to_kz') is not None]))
        sections.append(section('Annual financial measures',[('metric','Measure'),('value','USD'),('records','Records with value'),('missing','Records without value')],[{'metric':k.replace('_',' ').upper(),**v} for k,v in financial.items()]))
        if template=='financial':
            valued_ids={r['id'] for r in valued}
            sections.append(section('Contract values and evidence',financial_cols,valued+[r for r in prepared if r['id'] not in valued_ids]))
            quality=[]
            for status in finance.CONTRACT_STATUSES:
                rows=[r for r in prepared if r['contract_status']==status]
                values=[r for r in rows if r['gacv'] is not None and finance.included(r)]
                backed=[r for r in values if r.get('gacv_basis') in ('Proposal','Award notice','PO/contract')]
                total=sum(r['gacv'] for r in values)
                quality.append({'status':status,'count':len(rows),'gacv':total if values else None,
                    'supported_gacv':sum(r['gacv'] for r in backed) if values else None,
                    'supported_pct':round(sum(r['gacv'] for r in backed)/total*100,2) if total else None,
                    'evidence_gaps':sum(bool(r['financial_issues']) for r in rows)})
            sections.append(section('Value basis and contract status',[('status','Contract status'),('count','Opportunities'),('gacv','GACV USD'),('supported_gacv','Proposal or stronger GACV USD'),('supported_pct','Proposal or stronger %'),('evidence_gaps','Records with input or evidence gaps')],quality))
        notes.append('GACV and Net to KZ are annual measures. One time annual allocation is not recurring revenue. PO and funded totals retain their full period. Missing values remain unavailable, not zero. CARR and ARR can overlap and must not be added together.')
        notes.append('Contract status and financial inputs are owner maintained. Evidence gaps remain visible; source examples and legacy potential values are not automatically promoted into these fields.')
    if template in ('executive','actions'):
        ordered=sorted(actions,key=lambda r:(str(r.get('status','')).lower()=='done',not bool(r.get('due_date')),r.get('due_date') or '9999',r['id']))
        sections.append(section('Actions and source timing',FIELDS['actions'],ordered))
        notes.append('Date filters on the Actions report use confirmed due dates. Narrative timing is preserved separately and does not create a deadline.')
    if template in ('agencies','executive'):
        sections.append(section('Government groups',groupcols,grouping('group')))
        if template=='agencies':sections.append(section('Account owners',groupcols,grouping('owner')))
    if template in ('pipeline','review','custom'):
        if template=='review':
            prepared=[r for r in prepared if missing_owner(r) or missing_contact(r) or r['review_age'] is None or r['review_age']>=30]
            sections.append(section('Review activity and contact gaps',[('id','ID'),('initiative','Initiative'),('owner','Owner'),('contact_coverage','Contact coverage'),('review_age','Days since applied activity'),('review_basis','Activity basis'),('nextstep','Next step'),('refs','Sources')],prepared))
        elif template=='pipeline':sections.append(section('Opportunity register',columns,prepared))
        else:
            dataset=spec['dataset'];rows={'opportunities':prepared,'contacts':contacts,'actions':actions,'sources':sources}[dataset]
            selected=spec.get('columns') or [k for k,v in FIELDS[dataset]]
            sections.append(section('Custom '+dataset,[(k,dict(FIELDS[dataset])[k]) for k in selected],rows))
    if template=='relationships':
        sections.append(section('Source classifications',[('kind','Source classification'),('count','Contacts')],[{'kind':k,'count':v} for k,v in Counter(r.get('kind','Unspecified') for r in contacts).most_common()]))
        sections.append(section('Contact register',FIELDS['contacts'],contacts))
    if template in ('network','contact_network'):
        rows,components,focus,bridges,graph,counts=network(opps,contacts,actions,spec)
        metrics.update(counts)
        summary.append(f"{counts['explicit_pairs']:,} opportunity pairs have explicit scope references; {counts['bridge_contacts']:,} contacts span multiple pursuits. The current connection filters select {len(rows):,} opportunity pairs.")
        if template=='network':
            sections.extend([
                section('Opportunity connections',[('a','Opportunity A'),('a_title','Initiative A'),('b','Opportunity B'),('b_title','Initiative B'),('basis','Connection basis'),('shared_contacts','Shared contacts'),('names','Shared contact names'),('scope_note','Scope reference or boundary'),('source_refs','Evidence references'),('owner_gaps','Owner gaps'),('open_actions','Open actions')],rows),
                section('Coordination focus',[('id','Opportunity ID'),('initiative','Initiative'),('connections','Connections'),('owner','Owner'),('owner_gap','Needs owner'),('contact_gap','Needs contact'),('open_actions','Open actions'),('nextstep','Next step'),('refs','Sources')],focus),
                section('Connected groups',[('count','Opportunity count'),('opportunities','Opportunity IDs'),('groups','Government groups'),('owner_gaps','Owner gaps'),('open_actions','Open actions')],components),
                section('Contacts spanning pursuits',[('name','Name'),('kind','Source classification'),('organization','Organization'),('opportunity_count','Pursuits'),('opportunities','Opportunity IDs'),('refs','Sources')],bridges)])
        else:
            contact_pairs=defaultdict(set);cmap={c['id']:c for c in contacts}
            for o in opps:
                linked=[c['id'] for c in contacts if o['id'] in importer.links(c.get('opportunities')) and (spec['include_partner'] or 'partner' not in str(c.get('kind','')).lower())]
                for pair in itertools.combinations(sorted(linked),2):contact_pairs[pair].add(o['id'])
            pairs=[{'a':a,'name_a':cmap[a]['name'],'role_a':cmap[a].get('kind',''),'b':b,'name_b':cmap[b]['name'],'role_b':cmap[b].get('kind',''),'shared':len(oids),'opportunities':'; '.join(sorted(oids)),'refs':'; '.join([str(cmap[a].get('refs','')),str(cmap[b].get('refs',''))])} for (a,b),oids in contact_pairs.items() if len(oids)>=spec['min_shared']]
            pairs.sort(key=lambda r:(-r['shared'],r['name_a'],r['name_b']))
            sections.append(section('Contact coassociation',[('name_a','Contact A'),('role_a','Classification A'),('name_b','Contact B'),('role_b','Classification B'),('shared','Shared pursuits'),('opportunities','Opportunity IDs'),('refs','Sources')],pairs))
            shown=pairs[:65];nodes={r[k] for r in shown for k in ('a','b')}
            graph={'nodes':[{'id':cid,'label':cmap[cid]['name'],'group':cmap[cid].get('kind','')} for cid in sorted(nodes)],'edges':[{'source':r['a'],'target':r['b'],'shared':r['shared'],'basis':'Shared opportunity association'} for r in shown],'total_edges':len(pairs),'shown_edges':len(shown),'kind':'contacts'}
        notes.append('A scope reference may describe overlap or a boundary, not a common buyer. Shared contacts and shared pursuits show association, not proof that people know each other or that deals should merge. Broad partner links are optional. Connection counts indicate coordination reach, not predicted revenue or impact.')
        notes.append('The network preview shows at most 65 connections. Tables and workbook exports retain every connection selected by the filters. Shared evidence alone does not create a connection.')
    if template=='evidence':
        sections.append(section('Evidence register',FIELDS['sources'],sources))
        supplementary=json.loads(latest['payload']).get('supplementary',{}) if latest else {}
        for key in ['coverage','handoff','upkeep','unresolved']:
            values=supplementary.get(key,[])
            rows=[{'item':i+1,'detail':' | '.join(map(str,v)) if isinstance(v,list) else text(v)} for i,v in enumerate(values)]
            sections.append(section(key.capitalize(),[('item','Item'),('detail','Preserved source context')],rows))
        notes.append('Coverage, handoff and upkeep describe the full imported register, including when opportunity filters are applied. Source dates filter only explicit ISO dates; uncertain date text remains unchanged.')
    if template=='activity':
        associated=ids|{r['id'] for r in contacts+actions+sources}
        rows=[r for r in audits if in_dates(r['at'],spec) and (not scoped or r['record_id'] in associated)]
        sections.append(section('Recorded changes',[('at','Recorded time UTC'),('kind','Register'),('record_id','Record ID'),('action','Action')],rows))
        notes.append('This is the CRM audit history. Import timestamps are not dates of underlying government activity.')
    notes.append(reviews.POLICY)
    notes.append('Opportunity date filters use the latest applied review or update date in the workspace timezone, including explicit owner verification, except in Actions, Evidence and Change history, which use their stated date fields. Pipeline stage uses an explicit owner decision or a reviewed evidence assessment. Missing assessments are not unqualified deals. Historical evidence retains its age and limitations.')
    title=spec.get('title') or next(t[1] for t in TEMPLATES if t[0]==template)
    from .visuals import value_summary
    result={'title':title,'generated_at':db.now(),'as_of':spec['as_of'],'definition':spec,'metrics':metrics,
            'financial':financial,'summary':summary,'sections':sections,'graph':graph,'notes':notes,
            'source':{'filename':latest['filename'],'digest':latest['digest'],'imported_at':latest['applied_at']} if latest else None,
            'financial_definition_source':finance.SOURCE_URL,'value_summary':value_summary(opps)}
    result['charts']=report_charts.for_report(result)
    result['notes'].append('Source reported metrics, estimates and proposed totals are labeled separately from calculated contracted or billing measures. Shared, historical and unvalidated portfolio estimates are excluded from summed values. Unknown values remain unknown.')
    return result

def csv_export(report):
    output=io.StringIO();writer=csv.writer(output)
    writer.writerow(['Report','Section','Row','Field','Value'])
    for s in report['sections']:
        for i,row in enumerate(s['rows'],1):
            for col in s['columns']:
                vals=[report['title'],s['title'],i,col['label'],row.get(col['key'])]
                writer.writerow([("'"+text(v)) if text(v).lstrip().startswith(('=','+','-','@')) else text(v) for v in vals])
    return ('\ufeff'+output.getvalue()).encode()

def xlsx_export(report):
    # App-runtime export: the isolated Python CRM has no Codex authoring runtime.
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    book=Workbook();summary=book.active;summary.title='Report summary'
    from pathlib import Path
    from openpyxl.chart import BarChart,DoughnutChart,Reference
    from openpyxl.drawing.image import Image as XLImage
    dashboard=book.create_sheet('Visual dashboard',0);dashboard.sheet_view.showGridLines=False
    for col in range(1,16):dashboard.column_dimensions[get_column_letter(col)].width=12
    logo=XLImage(str(Path(__file__).parent/'static/brand/logo-dark.png'));logo.height=logo.height*190/logo.width;logo.width=190;dashboard.add_image(logo,'A1')
    dashboard.merge_cells('A5:N6');dashboard['A5']=report['title'];dashboard['A5'].font=Font(name='Arial',size=22,bold=True,color='153B2B')
    dashboard.merge_cells('A7:N7');dashboard['A7']='As of '+report['as_of']+' | Kamiwaza Federal CRM';dashboard['A7'].font=Font(name='Arial',size=10,color='597466')
    dashboard.merge_cells('A8:N8');dashboard['A8']='Estimates and reported figures retain their basis. Unknown values are not zero.';dashboard['A8'].font=Font(size=10,color='597466')
    visual_data=book.create_sheet('Chart data');visual_data.sheet_view.showGridLines=False
    cursor=1
    for i,c in enumerate(report.get('charts') or report_charts.for_report(report)):
        if not c['rows']:continue
        start=cursor;visual_data.cell(cursor,1,c['title']);visual_data.cell(cursor,2,'USD' if c['unit']=='USD' else 'Count');cursor+=1
        for r in c['rows']:
            visual_data.cell(cursor,1,r['label']);visual_data.cell(cursor,2,r['value']);cursor+=1
        obj=DoughnutChart() if c['type']=='donut' else BarChart()
        if c['type']!='donut':obj.type='bar';obj.y_axis.title='';obj.x_axis.title='USD' if c['unit']=='USD' else 'Count';obj.legend=None
        else:obj.holeSize=65;obj.legend.position='r'
        obj.title=c['title'];obj.style=10;obj.height=10;obj.width=21
        obj.add_data(Reference(visual_data,min_col=2,min_row=start,max_row=cursor-1),titles_from_data=True)
        obj.set_categories(Reference(visual_data,min_col=1,min_row=start+1,max_row=cursor-1))
        if c['type']!='donut':obj.series[0].graphicalProperties.solidFill='00CC88'
        dashboard.add_chart(obj,'A'+str(11+i*21));cursor+=2
    visual_data.sheet_state='hidden';dashboard.freeze_panes='A9'
    dashboard.sheet_properties.pageSetUpPr.fitToPage=True;dashboard.page_setup.orientation='landscape';dashboard.page_setup.fitToWidth=1;dashboard.page_setup.fitToHeight=0
    def setcell(ws,row,col,value):
        v=text(value) if isinstance(value,(dict,list)) else value
        cell=ws.cell(row,col,v)
        if isinstance(v,str): cell.data_type='s'
        cell.font=Font(name='Arial',size=10,color='18231E')
        cell.alignment=Alignment(vertical='top',wrap_text=True)
        return cell
    summary.sheet_view.showGridLines=False
    setcell(summary,2,1,report['title']).font=Font(name='Arial',size=16,bold=True,color='18231E')
    setcell(summary,3,1,'As of '+report['as_of']);setcell(summary,4,1,'Generated '+report['generated_at'])
    n=6
    for line in report['summary']+report['notes']:
        setcell(summary,n,1,line);summary.row_dimensions[n].height=max(30,min(100,len(line)/100*15));n+=1
    setcell(summary,n+1,1,'Filters');setcell(summary,n+1,2,json.dumps(report['definition'],ensure_ascii=False))
    setcell(summary,n+3,1,'Financial definitions');setcell(summary,n+3,2,finance.SOURCE_URL)
    summary.column_dimensions['A'].width=100;summary.column_dimensions['B'].width=70
    summary.sheet_properties.pageSetUpPr.fitToPage=True
    summary.page_setup.orientation='landscape';summary.page_setup.paperSize=summary.PAPERSIZE_A4
    summary.page_setup.fitToWidth=1;summary.page_setup.fitToHeight=0
    for index,s in enumerate(report['sections']):
        ws=book.create_sheet(s['title'][:31]);ws.sheet_view.showGridLines=False
        setcell(ws,2,1,s['title']).font=Font(name='Arial',size=14,bold=True,color='18231E')
        setcell(ws,3,1,f"{len(s['rows']):,} records. Static report snapshot as of {report['as_of']}.")
        ws.cell(2,1).alignment=Alignment(vertical='center',wrap_text=False);ws.row_dimensions[2].height=24
        ws.cell(3,1).alignment=Alignment(vertical='center',wrap_text=False);ws.row_dimensions[3].height=20
        for j,col in enumerate(s['columns'],1):
            cell=setcell(ws,5,j,col['label']);cell.font=Font(name='Arial',size=10,bold=True,color='FFFFFF');cell.fill=PatternFill('solid',fgColor='18231E');cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
            key=col['key'];ws.column_dimensions[get_column_letter(j)].width=16 if key in ('id','a','b','count','shared','carr','arr','gacv','net_to_kz') else 42 if any(x in key for x in ['note','title','initiative','text','nextstep','scope','refs']) else 27
        ws.row_dimensions[5].height=32
        for i,row in enumerate(s['rows'],6):
            height=30
            for j,col in enumerate(s['columns'],1):
                value=row.get(col['key']);cell=setcell(ws,i,j,value)
                if isinstance(value,(int,float)) and not isinstance(value,bool):cell.number_format='"$"#,##0.00' if 'USD' in col['label'] else '#,##0.00' if isinstance(value,float) else '#,##0'
                elif col['key'] in ('due_date','pop_start','pop_end','contract_date','last_verified','review_date') and iso_date(value):cell.value=iso_date(value);cell.number_format='mm/dd/yyyy'
                if i%2==0:cell.fill=PatternFill('solid',fgColor='F1F5F6')
                width=ws.column_dimensions[get_column_letter(j)].width
                height=max(height,min(260,(len(text(value))/max(width-3,1)+text(value).count('\n'))*13+10))
            ws.row_dimensions[i].height=height
        ws.freeze_panes='B6';ws.auto_filter.ref=f'A5:{get_column_letter(len(s["columns"]))}{max(5,5+len(s["rows"]))}'
        ws.print_title_rows='1:5';ws.page_setup.orientation='landscape';ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0;ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.print_options.horizontalCentered=True
    stream=io.BytesIO();book.save(stream);return stream.getvalue()

def pdf_export(report):
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak,Image,KeepTogether
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from pathlib import Path
    import reportlab
    fontdir=Path(reportlab.__file__).parent/'fonts'
    if 'CRM' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('CRM',str(fontdir/'Vera.ttf')))
        pdfmetrics.registerFont(TTFont('CRM-Bold',str(fontdir/'VeraBd.ttf')))
        pdfmetrics.registerFontFamily('CRM',normal='CRM',bold='CRM-Bold',italic='CRM',boldItalic='CRM-Bold')
    styles=getSampleStyleSheet()
    for name in styles.byName:
        styles[name].fontName='CRM';styles[name].textColor=colors.HexColor('#18231E')
    styles.add(ParagraphStyle(name='CRMTitle',fontName='CRM-Bold',fontSize=23,leading=29,spaceAfter=18))
    styles.add(ParagraphStyle(name='CRMBody',fontName='CRM',fontSize=9,leading=14,spaceAfter=7))
    styles.add(ParagraphStyle(name='CRMLabel',fontName='CRM-Bold',fontSize=8,leading=12,spaceAfter=3,keepWithNext=True))
    styles.add(ParagraphStyle(name='CRMCell',fontName='CRM',fontSize=8,leading=12))
    stream=io.BytesIO();doc=SimpleDocTemplate(stream,pagesize=A4,rightMargin=42,leftMargin=42,topMargin=48,bottomMargin=42,title=report['title'],author='Federal CRM')
    def para(v,style='CRMBody'):
        clean=text(v).replace('\x00','')
        return Paragraph(escape(clean).replace('\n','<br/>'),styles[style])
    def cell_value(value,column):
        if value is None or value=='':return 'Not available'
        if isinstance(value,(int,float)) and 'USD' in column['label']:
            return f'${value:,.0f}' if value==int(value) else f'${value:,.2f}'
        return value
    logo=Image(str(Path(__file__).parent/'static/brand/logo-dark.png'));logo.drawHeight=logo.imageHeight*145/logo.imageWidth;logo.drawWidth=145;logo.hAlign='LEFT'
    story=[logo,Spacer(1,22),para('FEDERAL CRM  /  INTELLIGENCE BRIEF','CRMLabel'),para(report['title'],'CRMTitle'),para('As of '+report['as_of']),Spacer(1,10)]
    metrics=report['metrics'];cards=[[para(str(metrics.get(k,0)),'CRMTitle') for k in ('opportunities','contacts','actions','sources')],[para(k.title(),'CRMLabel') for k in ('opportunities','contacts','actions','sources')]]
    cardtable=Table(cards,colWidths=[(A4[0]-84)/4]*4,hAlign='LEFT');cardtable.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#E9FAF2')),('TOPPADDING',(0,0),(-1,0),12),('LEFTPADDING',(0,0),(-1,-1),12),('BOTTOMPADDING',(0,1),(-1,1),12)]));story.extend([cardtable,Spacer(1,24)])
    for chart in report.get('charts') or report_charts.for_report(report):story.extend([KeepTogether([report_charts.drawing(chart),Spacer(1,20)])])
    if report.get('graph'):story.extend([PageBreak(),report_charts.network_drawing(report['graph'])])
    story.extend([PageBreak(),para('Context and definitions','CRMTitle'),para('Generated '+report['generated_at'])])
    for line in report['summary']:story.append(para(line))
    active={k:v for k,v in report['definition'].items() if v and k not in ('template','columns','title','pdf_rows','dataset','min_shared','as_of')}
    if active:story.append(para('Filters: '+', '.join(f'{k}: {text(v)}' for k,v in active.items())))
    for note in report['notes']:story.append(para(note))
    limit=report['definition']['pdf_rows']
    for s in report['sections']:
        story.extend([PageBreak(),para(s['title'],'CRMTitle'),para(f'{s["total"]:,} matching records')])
        rows=s['rows'] if not limit else s['rows'][:limit]
        if len(rows)<s['total']:story.append(para(f'This PDF shows {len(rows)} of {s["total"]} records in this section. Excel, CSV and JSON retain all selected rows. Choose All rows for a complete PDF.'))
        if not rows:story.append(para('No matching records.'));continue
        compact=len(s['columns'])<=6 and all(len(text(r.get(c['key'])))<180 for r in rows for c in s['columns'])
        if compact:
            table=[[para(c['label'],'CRMLabel') for c in s['columns']]]+[[para(cell_value(r.get(c['key']),c),'CRMCell') for c in s['columns']] for r in rows]
            t=Table(table,colWidths=[(A4[0]-84)/len(s['columns'])]*len(s['columns']),repeatRows=1,hAlign='LEFT')
            t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#E2FAF1')),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),8),('LINEBELOW',(0,0),(-1,0),1,colors.HexColor('#0DCC8A')),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#F3F6F7')])]))
            story.append(t)
        else:
            for i,r in enumerate(rows,1):
                story.extend([Spacer(1,9),para(str(i)+'. '+text(r.get('id') or r.get('name') or r.get('a') or r.get('initiative') or 'Record'),'Heading3')])
                for c in s['columns']:
                    value=r.get(c['key'])
                    if value not in ('',None):
                        story.append(para(c['label'],'CRMLabel'))
                        content=text(cell_value(value,c))
                        for start in range(0,len(content),2500):story.append(para(content[start:start+2500]))
        story.append(Spacer(1,12))
    def footer(canvas,doc):
        canvas.saveState();canvas.setStrokeColor(colors.HexColor('#00CC88'));canvas.setLineWidth(2);canvas.line(42,35,A4[0]-42,35);canvas.setFont('CRM',8);canvas.setFillColor(colors.HexColor('#647987'));canvas.drawString(42,21,'KAMIWAZA  /  Federal CRM  |  '+report['as_of']);canvas.drawRightString(A4[0]-42,21,str(doc.page));canvas.restoreState()
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return stream.getvalue()
