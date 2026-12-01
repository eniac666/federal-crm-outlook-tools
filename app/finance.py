"""Owner maintained financial inputs and deterministic federal contract metrics."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import math
import re
import os

SOURCE_URL = os.getenv('CRM_FINANCIAL_DEFINITIONS_URL','')
CONTRACT_STATUSES = ['Not assessed', 'Not contracted', 'Written commitment', 'Award pending', 'Under contract', 'Funded']
BASES = ['Unknown', 'Estimate', 'Customer ROM', 'Proposal', 'Award notice', 'PO/contract']
CARR_DEFAULT_RATE = Decimal('0.70')
PARTNER_DEFAULT_TAKE_PCT = Decimal('30')
NET_DEFAULT_RATE = 1 - PARTNER_DEFAULT_TAKE_PCT / 100
MONEY = ('gacv', 'contract_face_value', 'funded_amount', 'billing_recurring_annual','value','value_high',
         'reported_funded_amount','reported_funded_arr','reported_carr','reported_arr','carr_override')
NUMERIC = (*MONEY, 'partner_take_pct', 'recurring_pct', 'pop_months')
DATES = ('pop_start', 'pop_end', 'contract_date', 'billing_start','value_as_of')
CHOICES = {'contract_status': CONTRACT_STATUSES, 'gacv_basis': BASES, 'net_basis': BASES,
           'deal_route': ['Unknown', 'Direct', 'Partner'],
           'partner_take_source': ['Unknown', 'Assumed', 'Actual'],
           'billing_status': ['Not assessed', 'Not billing', 'Billing', 'Paused'],
           'pop_status':['Unconfirmed','Confirmed','Conflicting evidence'],
           'value_basis':['Unknown','ROM','Estimate','Customer ROM','Proposal','Internal report','Government ceiling','Verified award','PO/contract'],
           'value_period':['Unknown','Total','Annual'],
           'value_rollup':['Include','Shared scope','Historical','Unvalidated portfolio estimate']}
DERIVED = {'net_to_kz', 'calculated_take_pct', 'recurring_net', 'one_time_annual',
           'net_to_kz_basis', 'net_to_kz_is_estimate', 'net_default_used',
           'one_time_total', 'pipeline_carr', 'carr', 'contracted_carr', 'carr_basis', 'carr_is_estimate', 'arr', 'annualization_months'}

def field_definitions():
    """Discoverable, writable financial inputs for people and API clients."""
    fields={k:{'type':['number','null'],'minimum':0,'maximum':100 if k.endswith('_pct') else 1200 if k=='pop_months' else 1e14,
               'description':k.replace('_',' ')} for k in NUMERIC}
    fields['gacv']['description']='Gross annual contract value in USD, not the total multi-year contract value. Zero is allowed.'
    fields['carr_override']['description']='Manual annual CARR in USD. Null or blank restores the automatic estimate of 70% of GACV. Zero is a manual override.'
    fields['partner_take_pct']['description']='Partner share of gross annual value. Blank defaults to a conservative 30% partner allowance, leaving 70% Net to Kamiwaza. An entered percentage overrides that allowance; 0 is valid. Direct deals use 0%. An annualizable Kamiwaza PO total takes precedence. The partner deduction is applied once.'
    fields['pop_months'].pop('minimum')
    fields['pop_months'].update(exclusiveMinimum=0,description='Contract / period of performance duration in months. For 3 years send 36. May be stored without start or end dates. Overrides date-based annualization unless pop_status is Conflicting evidence.',examples=[12,24,36,60])
    fields.update({k:{'type':['string','null'],'format':'date','description':k.replace('_',' ')} for k in DATES})
    fields.update({k:{'type':'string','enum':v} for k,v in CHOICES.items()})
    fields['pop_status']['description']='Evidence status, not duration. Store duration in pop_months. Confirmed does not supply missing dates.'
    return fields

def validate(data):
    if DERIVED.intersection(data):
        raise ValueError('Calculated financial values cannot be edited directly.')
    for key in NUMERIC:
        if key not in data or data[key] in ('', None):
            continue
        if isinstance(data[key],bool):raise ValueError(f'{key} must be numeric.')
        try:
            n = float(data[key])
        except (TypeError, ValueError):
            raise ValueError(f'{key} must be numeric.')
        upper = 100 if key.endswith('_pct') else 1200 if key == 'pop_months' else 1e14
        if not math.isfinite(n) or not 0 <= n <= upper or key == 'pop_months' and n == 0:
            raise ValueError(f'{key} is outside its allowed range.')
        data[key] = n
    for key in DATES:
        if data.get(key):
            try:
                date.fromisoformat(str(data[key]))
            except ValueError:
                raise ValueError(f'{key} must be a date.')
    if data.get('pop_start') and data.get('pop_end') and data['pop_end'] < data['pop_start']:
        raise ValueError('Period of performance must end on or after its start.')
    if data.get('value_high') not in ('',None) and data.get('value') not in ('',None) and float(data['value_high'])<float(data['value']):
        raise ValueError('The upper opportunity value cannot be below the lower value.')
    for key, values in CHOICES.items():
        if data.get(key) and data[key] not in values:
            raise ValueError(f'Unknown {key}.')
    return data

def number(r, key):
    try:
        value = r.get(key)
        if value in ('', None) or isinstance(value, bool): return None
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, TypeError):
        return None

def amount_in_quote(amount,quote):
    """Check the amount appears numerically in its supporting excerpt."""
    pattern=r'(?<![\w.])\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(billion|million|thousand|[bmk])?(?![\w.])'
    for match in re.finditer(pattern,quote,re.I):
        try:
            n=Decimal(match.group(1).replace(',',''))
            n*= {'billion':10**9,'b':10**9,'million':10**6,'m':10**6,'thousand':1000,'k':1000}.get((match.group(2) or '').lower(),1)
            if n==Decimal(str(amount)):return True
        except InvalidOperation:pass
    return False

def duration_in_quote(months, quote):
    """Allow only explicit month/year quantities, including spelled small numbers."""
    words={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,'eleven':11,'twelve':12}
    for match in re.finditer(r'(?<![\w.\-])('+'|'.join(words)+r'|\d+(?:\.\d+)?)[\s\-–]*(years?|months?)\b',quote,re.I):
        raw=match.group(1).lower()
        n=Decimal(str(words[raw])) if raw in words else Decimal(raw)
        if match.group(2).lower().startswith('year'):n*=12
        try:
            if n==Decimal(str(months)):return True
        except InvalidOperation:pass
    return False

def included(r):return (r.get('value_rollup') or 'Include')=='Include'

def period_months(r):
    if r.get('pop_status')=='Conflicting evidence':return None
    explicit = number(r, 'pop_months')
    if explicit and explicit <= 1200: return explicit
    if not r.get('pop_start') or not r.get('pop_end'): return None
    try:
        start, end = date.fromisoformat(r['pop_start']), date.fromisoformat(r['pop_end']) + timedelta(days=1)
        months = (end.year - start.year) * 12 + end.month - start.month
        if months > 0 and end.day == start.day: return Decimal(months)
    except (ValueError, TypeError): pass
    return None

def calculate(r):
    issues = []
    if r.get('pop_status')=='Conflicting evidence':issues.append('Period of performance sources conflict. PO annualization is withheld until resolved.')
    gross = number(r, 'gacv')
    face, funded = number(r, 'contract_face_value'), number(r, 'funded_amount')
    months = period_months(r)
    take = number(r, 'partner_take_pct')
    take_source = r.get('partner_take_source') or 'Unknown'
    status = r.get('contract_status') or 'Not assessed'
    route = r.get('deal_route') or 'Unknown'
    net = None
    net_basis = 'Unavailable'
    net_default_used = False
    net_estimate = False
    if face is not None:
        if months:
            net = face * 12 / months
            net_basis = 'Annualized Kamiwaza PO'
            take = None
            if gross and gross > 0:
                take = (1 - net / gross) * 100
                take_source = 'Actual' if r.get('contract_ref') and r.get('contract_url') else 'PO value; evidence incomplete'
                if take < 0 or take > 100: issues.append('PO annual value and GACV disagree; check scope and period.')
        else:
            net_basis = 'Unavailable: PO period needed'
            issues.append('Confirm the PO period before annualizing its total value.')
    elif gross is not None:
        if route == 'Direct':
            take, take_source = Decimal(0), 'Direct'
            net_basis = 'Direct: 100% of GACV'
        elif take is None:
            take, take_source = PARTNER_DEFAULT_TAKE_PCT, 'Default assumption'
            net_basis = 'Estimated: 70% of GACV'
            net_default_used = True
        else:
            net_basis = 'GACV less entered partner share'
            if take_source not in ('Assumed','Actual'):
                take_source = 'Entered percentage; source unconfirmed'
                issues.append('Confirm the evidence basis for the entered partner percentage.')
        if take is not None and 0 <= take <= 100:
            net = gross * (1 - take / 100)
            net_estimate = net_default_used or take_source not in ('Actual','Direct') or r.get('gacv_basis')!='PO/contract'
        else: issues.append('Partner share must be between 0% and 100%.')
    if gross is None: issues.append('GACV has not been entered.')
    split = number(r, 'recurring_pct')
    recurring = net * split / 100 if net is not None and split is not None and split <= 100 else None
    one_time = net - recurring if recurring is not None else None
    if net is not None and recurring is None: issues.append('Confirm the recurring and one time split.')
    contracted = status in ('Under contract', 'Funded')
    override=number(r,'carr_override')
    carr=override if override is not None else gross*CARR_DEFAULT_RATE if gross is not None else None
    carr_basis='Manual' if override is not None else 'Estimated: 70% of GACV' if gross is not None else 'Unavailable'
    if contracted and not (r.get('contract_ref') and r.get('contract_url')):
        issues.append('Contract status needs a contract reference and document link.')
    if status == 'Funded' and funded is None: issues.append('Record the obligated amount for funded status.')
    if face is not None and funded is not None and funded > face:
        issues.append('Funded amount exceeds PO face value; check scope and currency.')
    if take_source == 'Actual' and face is None:
        issues.append('Actual partner take needs supporting contract evidence.')
    if gross is not None and (r.get('gacv_basis') or 'Unknown') == 'Unknown': issues.append('Record the gross value basis.')
    billed = number(r, 'billing_recurring_annual')
    arr = billed if contracted and r.get('billing_status') == 'Billing' else None
    if r.get('billing_status') == 'Billing':
        if not contracted: issues.append('Billing is recorded without contracted status; review before reporting ARR.')
        if billed is None: issues.append('Enter the recurring annual value actually being billed.')
        if not r.get('billing_evidence'): issues.append('Link the invoice or billing evidence.')
        if billed is not None and recurring is not None and billed > recurring:
            issues.append('Billed recurring value exceeds the contract recurring allocation.')
    def amount(v): return None if v is None else float(v.quantize(Decimal('0.01')))
    return {'gacv': amount(gross), 'net_to_kz': amount(net),
            'net_to_kz_basis':net_basis,'net_to_kz_is_estimate':net_estimate,'net_default_used':net_default_used,
            'value':amount(number(r,'value')),'value_high':amount(number(r,'value_high')),'value_basis':r.get('value_basis') or 'Unknown',
            'value_period':r.get('value_period') or 'Unknown','value_rollup':r.get('value_rollup') or 'Include',
            'value_as_of':r.get('value_as_of',''),'rollup_included':included(r),'pop_status':r.get('pop_status','Unconfirmed'),
            **{k:amount(number(r,k)) for k in ('reported_funded_amount','reported_funded_arr','reported_carr','reported_arr')},
            'calculated_take_pct': amount(take), 'take_source': take_source,
            'annualization_months': amount(months), 'recurring_net': amount(recurring),
            'one_time_annual': amount(one_time),
            'one_time_total': amount(face * (1 - split / 100)) if face is not None and split is not None and split <= 100 else None,
            'pipeline_carr': amount(carr) if not contracted else None,
            'carr':amount(carr),'carr_override':amount(override),'carr_basis':carr_basis,
            'carr_is_estimate':carr is not None and override is None,
            'contracted_carr': amount(recurring) if contracted else None, 'arr': amount(arr),
            'contract_status': status, 'issues': issues,
            'basis': 'Annualized PO total' if face is not None else 'GACV less partner take',
            'definition_source': SOURCE_URL}
