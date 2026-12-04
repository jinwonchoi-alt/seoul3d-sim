#!/usr/bin/env python3
"""시뮬레이션 자동 점검.

배포 직전에 실행해서 site/sim/*.json 의 상태를 검사하고 site/sim/health.json 에 요약을 쓴다.
- 구별: 생성 시각, 보정 지점 수, 평균 오차(%), 실측 대비 합계(%), 20% 넘게 틀린 지점 수
- 전체: 평균 오차, 합계 비율, 오래됐거나 빠진 구
- 이상이 있으면 alerts.txt 에 한 줄씩 적는다 (워크플로가 GitHub 이슈로 올려 메일 알림이 가게 함)
- 기록은 최근 96회분(약 2일)만 health.json 의 history 에 이어 붙인다 (--prev 로 이전 파일을 받아옴)

사용: python health_check.py --sim site/sim [--prev prev_health.json] [--alerts alerts.txt]
"""
import os, sys, json, glob, gzip, argparse, datetime

GUS = ['11110', '11140', '11170', '11200', '11215', '11230', '11260', '11290', '11305', '11320', '11350', '11380', '11410',
       '11440', '11470', '11500', '11530', '11545', '11560', '11590', '11620', '11650', '11680', '11710', '11740']

# 기준값 (필요하면 여기서 조정)
MAX_AGE_H = 3.0        # 이보다 오래된 구 결과는 "멈춤"
MAX_MEAN_ERR = 15.0    # 전체 평균 오차(%) 이 값을 넘으면 경고
SUM_LO, SUM_HI = 85.0, 115.0   # 전체 합계 비율(%) 허용 범위
MAX_STALE_GUS = 3      # 오래된·빠진 구가 이만큼 이상이면 경고
MIN_SPOTS = 3          # 이보다 지점이 적은 구는 오차 계산에서 제외


def kst_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=9)


def analyze(path, now):
    d = json.load(open(path, encoding='utf-8'))
    gen = d.get('gen')
    age = None
    if gen:
        try:
            age = (now - datetime.datetime.strptime(gen, '%Y-%m-%d %H:%M')).total_seconds() / 3600
        except Exception:
            pass
    sp = [s for s in ((d.get('calib') or {}).get('spots') or []) if (s.get('obs') or 0) > 0]
    r = {'gen': gen, 'age_h': None if age is None else round(age, 2), 'n': len(sp)}
    r['_sp'] = sp
    c = d.get('calib') or {}
    if c.get('ymd') and c.get('hh'):
        r['obs_at'] = '%s-%s-%s %s시' % (c['ymd'][:4], c['ymd'][4:6], c['ymd'][6:], c['hh'])
    if len(sp) >= MIN_SPOTS:
        errs = [abs(s['sim'] - s['obs']) / s['obs'] * 100 for s in sp]
        r['err'] = round(sum(errs) / len(errs), 1)
        r['ratio'] = round(sum(s['sim'] for s in sp) / sum(s['obs'] for s in sp) * 100, 1)
        r['over20'] = sum(1 for e in errs if e > 20)
        r['_o'] = sum(s['obs'] for s in sp)
        r['_s'] = sum(s['sim'] for s in sp)
    return r


def fc_eval(sim_dir):
    """예측 정확도: 방금 끝난 시각(calib.hh)의 예측 파일(sim/fc/<구>_<HH>.json.gz)이 아직 있으면 실제 실측과 비교.
    obs(예측 파일) = 예측에 목표로 준 '지난주 같은 시각' 교통량, sim = 예측 시뮬레이션 결과, 실제 = 이번 실행의 calib obs"""
    A = L = F = eL = eF = n = 0
    used = 0
    for code in GUS:
        try:
            m = json.load(open(os.path.join(sim_dir, code + '.json'), encoding='utf-8'))
            c = m.get('calib') or {}
            ymd, hh = c.get('ymd'), c.get('hh')
            if not ymd or not hh:
                continue
            fp = os.path.join(sim_dir, 'fc', '%s_%s.json.gz' % (code, hh))
            if not os.path.exists(fp):
                continue
            f = json.load(gzip.open(fp))
            if f.get('fc') != '%s-%s-%s %s:00' % (ymd[:4], ymd[4:6], ymd[6:], hh):
                continue
            act = {s['nm']: s['obs'] for s in c.get('spots', []) if s.get('obs', 0) > 0}
            rows = [(act[s['nm']], s['obs'], s['sim']) for s in (f.get('calib') or {}).get('spots', []) if s['nm'] in act]
            if len(rows) < MIN_SPOTS:
                continue
            used += 1
            for a, lw, fs in rows:
                A += a; L += lw; F += fs
                eL += abs(lw - a) / a * 100; eF += abs(fs - a) / a * 100; n += 1
        except Exception:
            continue
    if not n:
        return None
    return {'gus': used, 'spots': n, 'lastweek_err': round(eL / n, 1), 'fc_err': round(eF / n, 1),
            'lastweek_ratio': round(100.0 * L / A, 1), 'fc_ratio': round(100.0 * F / A, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sim', default='site/sim')
    ap.add_argument('--prev', default=None, help='이전 health.json (기록 이어 붙이기용)')
    ap.add_argument('--alerts', default='alerts.txt')
    a = ap.parse_args()
    now = kst_now()

    gus, stale = {}, []
    for code in GUS:
        p = os.path.join(a.sim, code + '.json')
        if not os.path.exists(p):
            stale.append('%s(없음)' % code)
            continue
        try:
            r = analyze(p, now)
        except Exception as e:
            stale.append('%s(읽기 실패)' % code)
            continue
        gus[code] = r
        if r['age_h'] is None or r['age_h'] > MAX_AGE_H:
            stale.append('%s(%s시간 전)' % (code, '?' if r['age_h'] is None else '%.1f' % r['age_h']))

    scored = [r for r in gus.values() if 'err' in r]
    tot_n = sum(r['n'] for r in scored)
    summ = {
        'at': now.strftime('%Y-%m-%d %H:%M'),
        'gus': len(gus),
        'stale': len(stale),
        'spots': tot_n,
        'err': round(sum(r['err'] * r['n'] for r in scored) / tot_n, 1) if tot_n else None,
        'ratio': round(sum(r['_s'] for r in scored) / max(1, sum(r['_o'] for r in scored)) * 100, 1) if scored else None,
        'over20': sum(r['over20'] for r in scored),
    }
    # 지점별 실측·시뮬 (지도 오차 표시·정확도 페이지용). 한 지점이 여러 구에 걸리면 구마다 시뮬값을 따로 둠
    spots = {}
    for code, r in gus.items():
        for s in r.get('_sp', []):
            k = s.get('nm')
            if not k or s.get('lon') is None:
                continue
            o = spots.setdefault(k, {'nm': k, 'lon': s['lon'], 'lat': s['lat'], 'obs': s['obs'], 'sim': {}})
            o['sim'][code] = s['sim']
    for r in gus.values():
        r.pop('_o', None); r.pop('_s', None); r.pop('_sp', None)

    alerts = []
    if len(stale) >= MAX_STALE_GUS:
        alerts.append('결과가 오래됐거나 빠진 구 %d곳: %s' % (len(stale), ', '.join(stale[:10])))
    if summ['err'] is None:
        alerts.append('보정 지점 정보가 하나도 없음 (실측 교통량을 못 받았을 가능성)')
    else:
        if summ['err'] > MAX_MEAN_ERR:
            alerts.append('전체 평균 오차 %.1f%% (기준 %.0f%%)' % (summ['err'], MAX_MEAN_ERR))
        if not (SUM_LO <= summ['ratio'] <= SUM_HI):
            alerts.append('시뮬/실측 합계 비율 %.1f%% (정상 범위 %.0f~%.0f%%)' % (summ['ratio'], SUM_LO, SUM_HI))
    summ['ok'] = not alerts
    fe = fc_eval(a.sim)

    hist = []
    if a.prev and os.path.exists(a.prev):
        try:
            hist = json.load(open(a.prev, encoding='utf-8')).get('history', [])
        except Exception:
            hist = []
    hist.append({k: summ[k] for k in ('at', 'err', 'ratio', 'over20', 'stale')})
    fhist = []
    if a.prev and os.path.exists(a.prev):
        try:
            fhist = json.load(open(a.prev, encoding='utf-8')).get('fc_history', [])
        except Exception:
            fhist = []
    if fe:
        fhist.append(dict(fe, at=summ['at']))
    fhist = fhist[-96:]
    hist = hist[-96:]

    out = {'summary': summ, 'alerts': alerts, 'gu': gus, 'history': hist, 'fc_eval': fe, 'fc_history': fhist,
           'spots': sorted(spots.values(), key=lambda x: x['nm'])}
    json.dump(out, open(os.path.join(a.sim, 'health.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    open(a.alerts, 'w', encoding='utf-8').write('\n'.join(alerts))

    print('점검:', json.dumps(summ, ensure_ascii=False))
    for c, r in gus.items():
        print(' ', c, r)
    print('예측 정확도:', fe or '비교할 예측 없음')
    print('경고:', alerts or '없음')


if __name__ == '__main__':
    main()
