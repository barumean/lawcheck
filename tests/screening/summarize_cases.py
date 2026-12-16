#!/usr/bin/env python3
"""결과 폴더(C01.json…)에서 사례별 법령 수·해당·검토 필요를 표로 낸다. 사용: python -X utf8 -I tests/screening/summarize_cases.py <결과폴더>"""
import json, sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
rd = Path(sys.argv[1])
print("| 사례 | 법령 | 해당 | 꼭 확인 | 입력 확인 | 공통 | 첫화면 | 이름 |\n|---|---|---|---|---|---|---|---|")
for f in sorted(rd.glob("C??.json")):
    d = json.loads(f.read_text(encoding="utf8"))
    s = d.get("요약", {})
    g = lambda k: s.get(k, "-")
    # S3 형식(검토필요_법령)과 S4 이후 3단 형식(꼭확인·입력확인·공통)을 모두 처리
    print(f"| {f.stem} | {g('법령수')} | {g('해당_법령')} | {g('꼭확인_법령') if '꼭확인_법령' in s else g('검토필요_법령')} | {g('입력확인_법령')} | {g('공통_법령')} | {g('첫화면_법령')} | {d.get('사업명','')[:24]} |")
