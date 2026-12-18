"""S14b: 미입력 조건 문구 기준 구현(참조·시험용). project는 같은 규칙으로 screen.py에 구현.
phrase(item, unknown_keys, known) → ['굴착깊이 미입력 — 10m 이상 20m 미만이면 소규모 지하안전평가', ...]
known: {'입지.용도지역':'계획관리지역', ...} 이미 입력된 값(조건 분기 거르기용)"""
import json,re,os,sys
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'))
UNIT={'_m2':'㎡','_m':'m','_억원':'억원','층수':'층','세대수':'세대','_m3':'㎥'}
LAB={'규모.부지면적_m2':'부지면적','규모.연면적_m2':'연면적','규모.길이_m':'길이','규모.굴착깊이_m':'굴착깊이','규모.높이_m':'높이','규모.층수':'층수','규모.공사비_억원':'공사비','규모.총사업비_억원':'총사업비','규모.바닥면적_m2':'바닥면적','규모.세대수':'세대수'}
def unit(k): return next((u for s,u in UNIT.items() if k.endswith(s)),'')
def num(v): return f'{v:,}' if isinstance(v,int) else str(v)
def rng(y):
    k=y['키'];u=unit(k);v=num(y['값'])+u;o=y.get('비교') or '>='
    if o=='>=' and y.get('상한') is not None: return f'{v} 이상 {num(y["상한"])}{u} 미만'
    return {'>=':f'{v} 이상','>':f'{v} 초과','<':f'{v} 미만','<=':f'{v} 이하'}[o]
def region(y):
    m=re.search(r'←\s*(?:\d+\)\s*)?([^:：]+)[:：]',y.get('표기') or ''); return m.group(1).strip() if m else None
def cond_ok(c,known):
    for x in c.get('입력',[]):
        kv=known.get(x['키'])
        if kv is None or kv=='모름' or '*' in x['값']: continue
        if kv not in x['값']: return False
    return True
OV=json.load(open('curated/screening/phrase-override.json',encoding='utf-8'))
def phrase(item,unknown,known):
    out=[]
    ov=OV.get(item['id'],{})
    name=item['인허가'][0] if isinstance(item['인허가'],list) else item['인허가']
    for k in unknown:
        if k in ov:
            out.append(f"{LAB.get(k,k.split('.')[-1])} 미입력 — {ov[k]}"); continue
        parts=[]
        for c in item['조건']:
            if not cond_ok(c,known): continue
            r=c.get('규모기준')
            if isinstance(r,str): parts.append(r); continue
            for y in r or []:
                if y['키']!=k: continue
                lab=region(y)
                if lab and known.get('입지.용도지역') not in (None,'모름') and lab not in known['입지.용도지역']: continue
                if not lab:
                    iv=[x['값'] for x in c.get('입력',[]) if x['키'].startswith('입지.') and '*' not in x['값'] and not set(x['값'])<={'예','아니오','모름'}]
                    lab='·'.join(v for v in (iv[0] if iv else []) if v!='모름') or None
                parts.append((lab+' ' if lab else '')+rng(y))
        if parts:
            uniq=[];[uniq.append(p) for p in parts if p not in uniq]
            out.append(f"{LAB.get(k,k.split('.')[-1])} 미입력 — {' 또는 '.join(uniq)}이면 {name}")
    return out
if __name__=='__main__':
    m=json.load(open('curated/screening/factors.merged.json',encoding='utf-8'))['항목']
    def show(sub,unk,known={}):
        for x in m:
            if sub in x['id'] or sub in json.dumps(x['인허가'],ensure_ascii=False):
                p=phrase(x,unk,known)
                if p: print(x['id'][:34],'→',p)
    show('소규모 지하안전',['규모.굴착깊이_m']); show('지하안전평가',['규모.굴착깊이_m'])
    show('건축신고',['규모.연면적_m2','규모.바닥면적_m2'])
    show('소규모 환경영향평가(협의)',['규모.부지면적_m2'],{'입지.용도지역':'계획관리지역'})
    show('소규모 환경영향평가(협의)',['규모.부지면적_m2'])
