"""Compact, shared visual summaries for the UI and integrations."""
from collections import Counter
from datetime import datetime
from . import db,finance,importer,pipeline,reporting,taxonomy

COLORS=['#00CC88','#197E65','#4B9BDF','#AA8BE8','#E6AE46','#EA7963','#547C90']

def series(counts,limit=9):
    pairs=sorted(counts.items(),key=lambda p:-p[1]);top=pairs[:limit]
    if len(pairs)>limit:top.append(('Other',sum(n for _,n in pairs[limit:])))
    return [{'label':str(k),'value':n,'color':COLORS[i%len(COLORS)]} for i,(k,n) in enumerate(top)]

def chart(title,rows,kind='bar',unit='count'):
    return {'title':title,'type':kind,'unit':unit,'rows':rows}

def value_summary(opps):
    known=[r for r in opps if any(finance.number(r,k) is not None for k in finance.MONEY)]
    included=[r for r in opps if finance.included(r)]
    totals={}
    for key in ('gacv','reported_carr','reported_funded_arr','reported_arr'):
        values=[finance.number(r,key) for r in included if finance.number(r,key) is not None]
        totals[key]=float(sum(values)) if values else None
    carr_values=[finance.calculate(r) for r in included]
    values=[r['carr'] for r in carr_values if r['carr'] is not None]
    totals['carr']=round(sum(values),2) if values else None
    net_values=[r['net_to_kz'] for r in carr_values if r['net_to_kz'] is not None]
    totals['net_to_kz']=round(sum(net_values),2) if net_values else None
    net_by_basis={}
    for r in carr_values:
        if r['net_to_kz'] is not None:
            label=r['net_to_kz_basis'];net_by_basis[label]=round(net_by_basis.get(label,0)+r['net_to_kz'],2)
    carr_counts={'estimated':sum(r['carr_is_estimate'] for r in carr_values),'manual':sum(r['carr_basis']=='Manual' for r in carr_values)}
    carr_by_basis={}
    for label in ('Estimated: 70% of GACV','Manual'):
        amounts=[r['carr'] for r in carr_values if r['carr_basis']==label]
        if amounts:carr_by_basis[label]=round(sum(amounts),2)
    basis=Counter()
    for r in included:
        value=finance.number(r,'gacv')
        if value is not None:basis[r.get('gacv_basis') or 'Unknown basis']+=float(value)
    return {'known':len(known),'unknown':len(opps)-len(known),'excluded':sum(not finance.included(r) for r in known),'totals':totals,'gacv_by_basis':dict(basis),'carr_counts':carr_counts,'carr_by_basis':carr_by_basis,'net_by_basis':net_by_basis}

def register(app):
    @app.get('/api/visuals')
    def summaries():
        with db.connect() as c:
            data={k:db.records(c,k) for k in db.KINDS}
            intake=Counter(dict(c.execute('SELECT status,count(*) FROM intake GROUP BY status')))
            imports=Counter(dict(c.execute('SELECT status,count(*) FROM imports GROUP BY status')))
            jobs=Counter(dict(c.execute('SELECT status,count(*) FROM ai_jobs GROUP BY status')))
        opps=data['opportunities'];today=reporting.today().isoformat()
        stages=Counter(pipeline.stage(r) for r in opps)
        due=Counter()
        for r in data['actions']:
            status=str(r.get('status','')).lower();d=r.get('due_date','')
            due['Completed' if status=='done' else 'No confirmed date' if not d else 'Overdue' if d<today else 'Due today' if d==today else 'Upcoming']+=1
        valued=sorted([r for r in opps if any(finance.number(r,k) is not None for k in finance.MONEY)],key=lambda r:(r.get('gacv_basis')=='Estimate',r['id']))
        highlights=[{**{k:r.get(k) for k in ('id','initiative','value','value_high','gacv','gacv_basis','value_basis','value_period','value_rollup')},'_stage':pipeline.stage(r),'_financial':finance.calculate(r)} for r in valued[:12]]
        return {'opportunities':{'stages':dict(stages),'values':value_summary(opps),'valued_deals':highlights},
                'overview':[chart('Pursuit stages',series(stages)),chart('Service portfolio',series(Counter(taxonomy.service_name(r.get('service')) for r in opps)),'donut')],
                'accounts':[chart('Leading government groups',series(Counter(r.get('group') or 'Unassigned' for r in opps)))],
                'contacts':[chart('Relationship roles',series(Counter(r.get('kind') or r.get('type') or 'Unclassified' for r in data['contacts'])),'donut'),
                            chart('Connections per person',series(Counter('Multiple pursuits' if len(importer.links(r.get('opportunities')))>1 else '1 pursuit' if importer.links(r.get('opportunities')) else 'Unlinked' for r in data['contacts'])),'donut')],
                'actions':[chart('Follow up timing',series(due)),chart('Action owners',series(Counter(r.get('owner') or 'Unassigned' for r in data['actions'])))],
                'sources':[chart('Evidence types',series(Counter(r.get('kind') or 'Unclassified' for r in data['sources'])),'donut')],
                'intake':[chart('Evidence review',series(intake),'donut')],
                'imports':[chart('Register import history',series(imports),'donut')],
                'ai':[chart('Assessment runs',series(jobs),'donut')]}
