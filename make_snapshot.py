"""부산 미분양 참고자료 검산과 오프라인 비교표 생성. Python 3.9 이상, 외부 패키지 불필요."""
import csv, json
from pathlib import Path
from datetime import date
from html import escape
from string import Template

ROOT = Path(__file__).resolve().parent
def rows(name):
    with (ROOT/'reference'/name).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))
def check(test, message):
    if not test:
        raise ValueError(message)
def build():
    areas=rows('district_202610.csv')
    series=rows('busan_36m.csv')
    examples=rows('project_examples_202610.csv')
    check(len(areas)==len({x['구군'] for x in areas})==16, "구군 누락 또는 중복")
    check(len(series)==36, '기준 기간 오류')
    for i,r in enumerate(series):
        y,m=divmod(2023*12+10+i,12)
        check(r['기준월']==date(y,m+1,1).strftime('%Y-%m'), '월 누락')
    for r in areas+series:
        check(0<=int(r['준공후'])<=int(r['전체']), '준공 후 물량 범위 오류')
    def total(k):return sum(int(r[k]) for r in areas)
    for k in ('전체','준공후'):
        check(total(k)==int(series[-1][k]),k+' 시 합계 불일치')
    for k,offset in [('전월증감',2),('전년동월증감',13)]:
        check(total('전체')-int(series[-offset]['전체'])==total(k),k+' 불일치')
    for r in areas:
        check(r['기준월']=='2026-10','검산용 기준월이 다릅니다')
    check(total('전체')==6625 and total('준공후')==2552,'기준월 값 변경')
    data=[[r['구군']]+[int(r[k]) for k in ['전체','준공후','전월증감','전년동월증감']] for r in areas]
    trend=[[r['기준월'],int(r['전체']),int(r['준공후'])] for r in series]
    tab=''.join('<tr>'+''.join('<td>'+escape(r[k])+'</td>' for k in ['구군','표기명','미분양'])+'</tr>' for r in examples)
    def safe(d):
        return json.dumps(d,ensure_ascii=False).replace('<',r'\u003c')
    page=Template((ROOT/'template.html.in').read_text(encoding='utf-8')).substitute(areas=safe(data),trend=safe(trend),tab=tab)
    (ROOT/'index.html').write_text(page,encoding='utf-8')
    print('검산 통과 | 구군 16개 · 시계열 36개월 | 전체',total('전체'),'준공 후',total('준공후'),'전월',total('전월증감'),'전년',total('전년동월증감'))
if __name__=='__main__':
    build()
