"""S14b: 추진법령 후보별 의제 집합 계산(재현용). 출력 curated/screening/deemed-map.json
실행: python -X utf8 scripts/idea_deemed.py [--show]
입력: curated/screening/driver-map.json, curated/consolidations/graph.json(인허가의제만),
      curated/screening/deemed-extra-지역개발.json(법령 별표 구조화), curated/screening/factors.merged.json
규칙: 의제 집합 = 후보 의제조항(법령,조)과 일치하는 graph 항목의 호 인용(법령,조,항). 2차 의제는 따르지 않음(민투법 제17조①만 예외, 미확정).
대조: 요인(법령,조,항,행위) ↔ 호 인용. 조 일치 + (항 교집합 또는 한쪽 항 없음) → 후보. 행위(허가·신고·승인…)가 호 문언에 모두 있고 단서 없으면 '확정', 아니면 '미확정(사유)'."""
import json,re,sys,os
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'))
norm=lambda s:re.sub(r'[\s·ㆍ]','',s or '')
ALIAS={'수질및수생태계보전에관한법률':'물환경보전법','문화재보호법':'문화유산의보존및활용에관한법률','대중교통의육성및이용촉진에관한법률':'대중교통의육성및이용촉진에관한법률'}
ACTS=['허가','신고','승인','인가','협의','면허','지정','등록','심의','동의','결정','확인']
def acts(s): return {a for a in ACTS if a in (s or '')}
def refs(jo):
    """요인 조문 문자열 → [(조, 항set)] (시행령·시행규칙 이하 제외)"""
    head=re.split(r'같은 법 시행|시행령|시행규칙',jo)[0]
    out=[]
    for m in re.finditer(r'(제\d+조(?:의\d+)?)((?:제\d+항(?:[·,]\s*)?(?:제\d+항)?)*)',head):
        out.append((m.group(1),set(re.findall(r'제\d+항',m.group(2)))))
    if not out:
        m=re.search(r'제\d+조(?:의\d+)?',jo); out=[(m.group(0),set())] if m else []
    return out
def load():
    dm=json.load(open('curated/screening/driver-map.json',encoding='utf-8'))
    cands=dm['후보'] if '후보' in dm else dm
    g=[e for e in json.load(open('curated/consolidations/graph.json',encoding='utf-8')) if e['유형']=='인허가의제' and all(h['호']!='본문' for h in e['항목'])]  # 한 문장짜리 의제(호 '본문')는 요건이 달라 뺀다
    g.append(json.load(open('curated/screening/deemed-extra-지역개발.json',encoding='utf-8')))
    m=[x for x in json.load(open('curated/screening/factors.merged.json',encoding='utf-8'))['항목'] if not x.get('영향평가')]
    return cands,g,m
def ho_refs(e,h):
    """호 하나의 인용 → [(법령norm,조,항set,호원문)]"""
    out=[]
    for c in h.get('인용',[]):
        for a in c['조문']:
            jm=re.match(r'(제\d+조(?:의\d+)?)((?:제\d+항)*)',a); 
            jo=jm.group(1); hang=set(re.findall(r'제\d+항',jm.group(2)))
            if not hang:
                mm=re.search(re.escape(jo)+r'((?:제\d+항)?)',h['원문'])
                if mm and mm.group(1): hang={mm.group(1)}
            L=norm(c['법령']); L=ALIAS.get(L,L)
            out.append((L,jo,hang,h['원문']))
    return out
def deemed_refs(cand,g):
    res=[];src=[]
    for a in cand.get('의제조항',[]):
        for e in g:
            if norm(e['법령'])==norm(a['법령']) and e['조문']==a['조문']:
                src.append(f"{e['법령']} {e['조문']}"+(e.get('항') or ''))
                for h in e['항목']: res+=ho_refs(e,h)
    return res,src
def match(fm,R):
    """요인 merged 항목 fm ↔ 의제 인용 목록 R → 'ok' | ('부분',사유) | None"""
    L=norm(fm['법령']);fr=refs(fm['조문']);fa=acts(' '.join(fm['인허가']) if isinstance(fm['인허가'],list) else fm['인허가'])
    best=None
    for (l,jo,hang,txt) in R:
        if l!=L: continue
        for (fj,fh) in fr:
            if fj!=jo: continue
            if hang and fh and not (hang&fh): continue
            why=[]
            if re.search(r'다만|한정|만 해당|경우에만|제외',txt): why.append('단서·한정')
            ha=acts(txt)
            if fa and ha and not fa<=ha: why.append('행위 일부만 해당('+'·'.join(sorted(fa-ha))+' 제외)')
            if hang and not fh: why.append('항 구분 확인')
            if not why: return 'ok'
            best=('부분','; '.join(why))
    return best
def key(fm):
    r=refs(fm['조문'])
    return (norm(fm['법령']),)+tuple((j,tuple(sorted(h))) for j,h in r[:1])
def compute():
    cands,g,m=load()
    out={}
    base={}
    for c in cands:
        R,src=deemed_refs(c,g); ok={};part={}
        for fm in m:
            r=match(fm,R)
            if r=='ok': ok.setdefault(key(fm),fm['id'])
            elif r: part.setdefault(key(fm),(fm['id'],r[1]))
        for k in list(part):
            if k in ok: del part[k]
        out[c['id']]={'법령':c['법령'],'조문':c['조문'],'의제근거':src,'확정':sorted(ok.values()),'미확정':[{'id':i,'사유':w} for i,w in part.values()]}
        base[c['id']]=(c,ok,part)
    # 민투법 제17조①: 시설 근거법 후보의 인허가와 그 의제까지(연쇄, 미확정)
    for c in cands:
        if c['id']=='민투-실시계획':
            chain={}
            for d in cands:
                if d['id']==c['id'] or '민간투자사업(BTO·BTL 등)' not in d.get('사업방식',[]): continue
                for f in d.get('시설',[]):
                    chain.setdefault(f,[]).append(d['id'])
            out[c['id']]['연쇄']={'근거':'민간투자법 제17조①(관계법률의 인허가와 그 법률이 의제하는 인허가)','시설별_근거후보':chain,'처리':'선택 시설의 근거후보들의 확정+미확정 의제를 모두 미확정으로 합산'}
            out[c['id']]['비고']='의제 범위 확인 필요: 해당 시설 근거법·실시계획 협의(제17조②)가 확인된 범위만'
    return cands,out,m
if __name__=='__main__':
    cands,out,m=compute()
    json.dump({'버전':'s14b','기준일':'2026-12-18','생성':'scripts/idea_deemed.py','규칙':__doc__,'후보':out},open('curated/screening/deemed-map.json','w',encoding='utf-8'),ensure_ascii=False,indent=1)
    rows=sorted(out.items(),key=lambda kv:(-len(kv[1]['확정']),-len(kv[1]['미확정'])))
    for k,v in rows[: (80 if '--show' in sys.argv else 14)]: print(k,len(v['확정']),len(v['미확정']),v['의제근거'][:1])
    print('의제 0:',[k for k,v in out.items() if not v['확정'] and not v['미확정']])
