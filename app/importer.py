"""Lossless import of the federal extraction JSON and human-readable XLSX register."""
import hashlib
import io
import json
import re
import zipfile
from datetime import date, datetime
from openpyxl import load_workbook
from .db import KINDS

ALIASES = {
 'id':['id','opportunity id','opp id','contact id','source id','source ref','action id'],
 'service':['service','service / branch','service / community','branch','department'],
 'group':['group','government group','government group / office','agency','agency / office','organization / unit','government organization'],
 'initiative':['initiative','initiative / program','initiative / opportunity','opportunity','opportunity / initiative','program','title'],
 'usecase':['usecase','use case','use cases','associated use cases','use case / need','mission / use case'],
 'gov':['gov','government contact','government contacts','known government contact','government poc'],
 'contact_coverage':['contact coverage','contact status'],
 'partner':['partner','partner / route','partner / referral','partner route'],
 'poc':['poc','partner poc','partner / internal poc','internal / partner poc'],
 'owner':['owner','account owner','proposed owner','action owner'],
 'status':['status','stage','current status','engagement status'],
 'date':['date','last evidence date','latest evidence date','last contact','last evidence / interaction'],
 'nextstep':['nextstep','next step','next action','recommended next step'],
 'evidence':['evidence','evidence summary','engagement / evidence','engagement evidence'],
 'refs':['refs','source refs','source references','source reference(s)','sources','source ids','source / evidence refs'],
 'note':['note','notes','caveats','notes / caveats','limitations / notes'],
 'overlap':['overlap','overlap / duplicate risk','related opportunities','overlap / boundary'],
 'name':['name','contact name','person'], 'email':['email','email address'],
 'organization':['organization','org','affiliation','organization / affiliation'],
 'role':['role','title / role','role / title'], 'kind':['kind','type','contact type','source type','contact category'],
 'opportunities':['opportunities','linked opportunities','opportunity ids','linked opportunity ids','related opportunity ids'],
 'text':['text','action','action / follow-up','follow-up','action / decision','action description'],
 'timing':['timing','due / timing','due date / timing','due date','suspense / timing'],
 'basis':['basis','action basis'], 'title':['title','source title','subject / title'],
 'who':['who','participants','people / participants'], 'scope':['scope','location / scope','location','source location','location / link']
}

def key(s):
    return re.sub(r'\s+',' ',str(s or '').strip().lower().replace('_',' '))

def safe_value(v):
    if isinstance(v,(date,datetime)): return v.isoformat()
    return v if v is not None else ''

def canonical(row, kind):
    # Retain every original field alongside normalized fields.
    out = dict(row)
    normalized = {key(k):v for k,v in row.items()}
    for dest, names in ALIASES.items():
        if dest == 'initiative' and kind != 'opportunities': continue
        if dest == 'title' and kind == 'opportunities': continue
        if dest in out: continue
        for name in names:
            if name in normalized:
                out[dest] = normalized[name]; break
    if kind == 'contacts' and not out.get('organization') and out.get('group'):
        # Native extraction contacts use group for affiliation. Keep both fields.
        out['organization'] = out['group']
    if kind == 'actions' and isinstance(out.get('opportunities'),int):
        out['opportunities'] = f"OPP{out['opportunities']:03d}"
    if kind == 'contacts' and not out.get('id'):
        # Prefer an email identity so title/role corrections update the same contact.
        email=str(out.get('email','')).strip().casefold()
        identity=['email',email] if re.fullmatch(r'[^\s@;]+@[^\s@;]+\.[^\s@;]+',email) else ['name-org',str(out.get('name','')).strip().casefold(),str(out.get('organization','')).strip().casefold()]
        out['id'] = 'CON-' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
    if kind == 'opportunities' and not out.get('initiative'):
        raise ValueError('Opportunity is missing initiative/title. Use opportunity_data.json or check the workbook headers.')
    if kind == 'contacts' and not out.get('name'):
        raise ValueError('Contact is missing name.')
    if not out.get('id'):
        raise ValueError(f'{kind}: a stable ID is required.')
    out['id'] = str(out['id']).strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,150}',out['id']):
        raise ValueError(f'Invalid record ID: {out["id"][:60]}')
    return out

def parse_json(raw):
    data = json.loads(raw)
    if not isinstance(data,dict) or not any(k in data for k in KINDS):
        raise ValueError('Expected an extraction JSON object with opportunities, contacts, sources, or actions.')
    result = {k:[] for k in KINDS}
    for kind in KINDS:
        rows = data.get(kind,[])
        if not isinstance(rows,list): raise ValueError(f'{kind} must be an array.')
        for row in rows:
            if kind=='actions' and isinstance(row,list):
                if len(row)!=8: raise ValueError('Expected 8 columns in extraction action rows.')
                row = dict(zip(('id','opportunities','text','owner','timing','status','basis','refs'),row))
            if not isinstance(row,dict): raise ValueError(f'{kind} records must be objects.')
            result[kind].append(canonical(row,kind))
    return result, {k:v for k,v in data.items() if k not in KINDS}

def parse_xlsx(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sum(i.file_size for i in z.infolist()) > 100*1024*1024:
            raise ValueError('Expanded workbook exceeds 100 MB.')
    book = load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
    result = {k:[] for k in KINDS}; extra = {}
    sheet_kinds = {'opportunities':'opportunities','opportunity register':'opportunities',
                   'contacts':'contacts','contact register':'contacts','sources':'sources',
                   'source register':'sources','actions':'actions','action register':'actions'}
    for sheet in book:
        rows = [[safe_value(v) for v in row] for row in sheet.iter_rows(values_only=True)]
        kind = sheet_kinds.get(key(sheet.title))
        if kind is None:
            extra[sheet.title] = rows; continue
        header_index = None
        for i,row in enumerate(rows[:25]):
            cells = {key(v) for v in row}
            id_headers = set(ALIASES['id'])
            if cells & id_headers or kind=='contacts' and cells & set(ALIASES['name']):
                header_index=i; break
        if header_index is None: raise ValueError(f'Could not locate headers in {sheet.title}. Use the extraction JSON.')
        headers = [str(v).strip() or f'column_{n+1}' for n,v in enumerate(rows[header_index])]
        for row in rows[header_index+1:]:
            if not any(v != '' for v in row): continue
            # Skip footer notes outside the table, but not malformed data rows.
            obj = dict(zip(headers,row))
            result[kind].append(canonical(obj,kind))
    book.close()
    if not any(result.values()): raise ValueError('No recognized register sheets found. Use opportunity_data.json.')
    return result, extra

def parse(raw, filename):
    if len(raw)>25*1024*1024: raise ValueError('Import exceeds 25 MB.')
    if filename.lower().endswith('.json'): rows,extra=parse_json(raw)
    elif filename.lower().endswith('.xlsx'): rows,extra=parse_xlsx(raw)
    else: raise ValueError('Choose a .json or .xlsx register.')
    for kind, values in rows.items():
        ids=[v['id'] for v in values]
        if len(ids)!=len(set(ids)): raise ValueError(f'Duplicate IDs in {kind}; resolve them before importing.')
    return {'records':rows,'supplementary':extra}

def links(value, prefix='OPP'):
    if isinstance(value,list): value='; '.join(map(str,value))
    return set(re.findall(r'\b'+re.escape(prefix)+r'\d+\b', str(value or '')))

def summarize(c, payload):
    summary = {'counts':{},'warnings':[], 'changed_records':[]}
    all_opps={r[0] for r in c.execute("SELECT id FROM records WHERE kind='opportunities'")}
    all_opps.update(r['id'] for r in payload['records']['opportunities'])
    all_sources={r[0] for r in c.execute("SELECT id FROM records WHERE kind='sources'")}
    all_sources.update(r['id'] for r in payload['records']['sources'])
    for kind,rows in payload['records'].items():
        counts={'new':0,'updated':0,'unchanged':0,'owner_edits_preserved':0}
        for row in rows:
            old=c.execute('SELECT source,edits FROM records WHERE kind=? AND id=?',(kind,row['id'])).fetchone()
            state='new' if not old else 'unchanged' if json.loads(old['source'])==row else 'updated'
            counts[state]+=1
            if state!='unchanged': summary['changed_records'].append({'kind':kind,'id':row['id'],'change':state})
            if old and json.loads(old['edits']): counts['owner_edits_preserved']+=1
            for oid in links(row.get('opportunities'))-all_opps:
                summary['warnings'].append(f"{row['id']}: unresolved opportunity {oid}")
            # Parenthetical annotations describe references, not additional IDs.
            refs=re.sub(r'\([^)]*\)', '', str(row.get('refs','')))
            for sid in re.findall(r'\b(?:FR-[A-Za-z0-9_-]+|[A-Z]{1,4}\d+)\b',refs):
                if not sid.startswith('OPP') and sid not in all_sources:
                    summary['warnings'].append(f"{row['id']}: unresolved source {sid}")
        summary['counts'][kind]=counts
    summary['supplementary_sections']=list(payload['supplementary'])
    return summary
