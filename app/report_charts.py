"""Chart data and vector drawings from an immutable report snapshot."""
from collections import Counter
import math

COLORS=['#00CC88','#197E65','#4B9BDF','#AA8BE8','#E6AE46','#EA7963','#547C90']

def chart(title,pairs,kind='bar',unit='count',limit=8):
    rows=[{'label':str(k),'value':float(v),'color':COLORS[i%len(COLORS)]} for i,(k,v) in enumerate(pairs) if v is not None]
    return {'title':title,'type':kind,'unit':unit,'rows':rows[:limit]}

def for_report(r):
    out=[];kind=r['definition']['template'];sections=r['sections']
    for s in sections:
        if s['title'] in ('Pipeline stage','Service portfolio'):
            out.append(chart(s['title'],[(x['group'],x['count']) for x in s['rows']],'donut' if s['title']=='Service portfolio' else 'bar',limit=12))
    if kind in ('executive','financial'):
        financial=r.get('financial',{})
        basis=r.get('value_summary',{}).get('gacv_by_basis',{})
        out.append(chart('Gross annual value by evidence basis',list(basis.items()),unit='USD') if basis else chart('Annual values, including labeled estimates',[(k.replace('_',' ').upper(),financial.get(k,{}).get('value')) for k in ('gacv','net_to_kz','carr','arr')],unit='USD'))
        if basis and any(financial.get(k,{}).get('value') is not None for k in ('net_to_kz','contracted_carr','arr')):
            out.append(chart('Calculated annual net and recurring revenue',[(k.replace('_',' ').upper(),financial.get(k,{}).get('value')) for k in ('net_to_kz','contracted_carr','arr')],unit='USD'))
        net=r.get('value_summary',{}).get('net_by_basis',{})
        if net:out.append(chart('Net to Kamiwaza by calculation basis',list(net.items()),unit='USD'))
        carr=r.get('value_summary',{}).get('carr_by_basis',{})
        if carr:out.append(chart('CARR by estimate or manual entry',list(carr.items()),unit='USD'))
        reported=r.get('value_summary',{}).get('totals',{})
        if any(reported.get(k) is not None for k in ('reported_carr','reported_funded_arr','reported_arr')):
            out.append(chart('Source reported annual metrics',[(k.replace('reported_','').replace('_',' ').upper(),reported.get(k)) for k in ('reported_carr','reported_funded_arr','reported_arr')],unit='USD'))
        coverage=r.get('value_summary',{})
        if coverage:out.append(chart('Opportunity value coverage',[('Recorded',coverage['known']),('To confirm',coverage['unknown'])],'donut'))
    if r.get('graph'):
        counts=Counter(x for edge in r['graph']['edges'] for x in (edge['source'],edge['target']))
        out.append(chart('Most connected records',counts.most_common(10),limit=10))
    if not out:
        candidates=[]
        for s in sections:
            keys=[c['key'] for c in s['columns']]
            numeric=next((k for k in ('count','connections','shared_contacts','open_actions','shared') if k in keys),None)
            if numeric:
                label=next((k for k in ('group','name','id','owner','status','a') if k in keys),keys[0])
                candidates.append(chart(s['title'],[(x.get(label,'Unknown'),x.get(numeric,0)) for x in s['rows']]))
            else:
                group=next((k for k in ('status','kind','classification','owner','action') if k in keys),None)
                if group:candidates.append(chart(s['title'],Counter(str(x.get(group) or 'Unspecified') for x in s['rows']).most_common(8),'donut'))
        out=candidates[:2]
    if not out:out=[chart('Report scope',[(k.title(),r['metrics'].get(k,0)) for k in ('opportunities','contacts','actions','sources')])]
    return out

def drawing(c,width=510):
    from reportlab.graphics.shapes import Drawing,Rect,String,Wedge,Circle
    from reportlab.lib.colors import HexColor
    rows=c['rows'];height=max(190 if c['type']=='donut' else 110,44+len(rows)*25);d=Drawing(width,height)
    d.add(String(0,height-15,c['title'],fontName='CRM-Bold',fontSize=12,fillColor=HexColor('#183328')))
    def label(v):return ('$'+format(v/1e6,'.1f')+'M' if abs(v)>=1e6 else '$'+format(v,',.0f')) if c['unit']=='USD' else format(v,',.0f')
    if not rows:
        d.add(String(0,height-55,'Awaiting supported values',fontName='CRM',fontSize=10,fillColor=HexColor('#668174')));return d
    if c['type']=='donut':
        height=max(190,height);d.height=height;cx=85;cy=height/2-12;total=sum(r['value'] for r in rows);angle=90
        if not total:d.add(Circle(cx,cy,65,fillColor=HexColor('#E7EFEB'),strokeColor=None))
        for i,r in enumerate(rows):
            sweep=360*r['value']/total if total else 0
            if sweep:d.add(Wedge(cx,cy,65,angle,angle+sweep,fillColor=HexColor(r['color']),strokeColor=None))
            angle+=sweep;y=height-45-i*19
            d.add(Rect(190,y-3,7,7,fillColor=HexColor(r['color']),strokeColor=None))
            d.add(String(205,y,str(r['label'])[:42],fontName='CRM',fontSize=8,fillColor=HexColor('#334C3E')))
            d.add(String(width-5,y,label(r['value']),textAnchor='end',fontName='CRM-Bold',fontSize=8))
        d.add(Circle(cx,cy,43,fillColor=HexColor('#FFFFFF'),strokeColor=None))
        d.add(String(cx,cy-4,label(total),textAnchor='middle',fontName='CRM-Bold',fontSize=18,fillColor=HexColor('#183328')))
    else:
        maximum=max([r['value'] for r in rows]+[1]);left=170;available=width-left-65
        for i,r in enumerate(rows):
            y=height-45-i*25
            d.add(String(0,y+3,r['label'][:35],fontName='CRM',fontSize=8,fillColor=HexColor('#334C3E')))
            d.add(Rect(left,y,available,13,fillColor=HexColor('#EDF3EF'),strokeColor=None))
            d.add(Rect(left,y,max(0,r['value']/maximum*available),13,fillColor=HexColor(r['color']),strokeColor=None))
            d.add(String(width,y+3,label(r['value']),textAnchor='end',fontName='CRM-Bold',fontSize=8))
    return d

def network_drawing(g,width=510,height=350):
    from reportlab.graphics.shapes import Drawing,Line,Circle,String
    from reportlab.lib.colors import HexColor
    d=Drawing(width,height);nodes=g['nodes'][:30];ids={n['id'] for n in nodes}
    points={n['id']:(width/2+145*math.cos(i*2*math.pi/max(len(nodes),1)),height/2+135*math.sin(i*2*math.pi/max(len(nodes),1))) for i,n in enumerate(nodes)}
    for e in g['edges']:
        if e['source'] in ids and e['target'] in ids:
            a,b=points[e['source']],points[e['target']];d.add(Line(*a,*b,strokeColor=HexColor('#B5D5C7'),strokeWidth=.6))
    for i,n in enumerate(nodes):
        x,y=points[n['id']];d.add(Circle(x,y,5,fillColor=HexColor(COLORS[i%len(COLORS)]),strokeColor=None))
        d.add(String(x+(-8 if x<width/2 else 8),y+1,n['id'],textAnchor='end' if x<width/2 else 'start',fontName='CRM',fontSize=6))
    d.add(String(0,height-12,'Connection map',fontName='CRM-Bold',fontSize=12))
    d.add(String(0,8,f'{len(nodes)} of {len(g["nodes"])} snapshot nodes. Full links are in the detail sections.',fontName='CRM',fontSize=8))
    return d
