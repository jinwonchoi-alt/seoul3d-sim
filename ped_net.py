"""보행자 도로망 만들기 (12/4) — 서울시 도보 네트워크(TbTraficWlkNet) → SUMO 보행 전용 도로망

사용: python ped_net.py <walknet_<구>.json.gz> <출력 ped_<구>.net.xml.gz>
- 링크 양 끝점을 노드로 씀(자료의 노드 목록에 없는 끝점도 있어서 링크 좌표로 만듦)
- 모든 길은 보행자만 다님(allow=pedestrian). 사람은 길 방향과 상관없이 양쪽으로 걸음
- 링크 성격(횡단보도·육교·건물 안·지하철 통로·공원)은 도로 type 에 남겨 둠 (나중에 그림·분석용)
"""
import sys, os, json, gzip, re, subprocess, tempfile, shutil
from xml.sax.saxutils import quoteattr


def sumo_bin(name):
    try:
        import sumo
        p = os.path.join(sumo.SUMO_HOME, 'bin', name + ('.exe' if os.name == 'nt' else ''))
        if os.path.exists(p):
            return p
    except Exception:
        pass
    return name


def kind(r):
    for k, nm in (('CRSWK', 'crossing'), ('OVRP', 'overpass'), ('SBWY_NTW', 'subway'), ('BLDG', 'building'), ('PARK', 'park'), ('BRG', 'bridge')):
        if str(r.get(k)) == '1':
            return nm
    return 'walk'


def main(src, out):
    rows = json.load(gzip.open(src))
    links = [r for r in rows if r.get('NODE_TYPE') == 'LINK' and r.get('LNKG_WKT')]
    nodes = {}
    edges = []
    for r in links:
        pts = [tuple(map(float, p.split())) for p in re.sub(r'^LINESTRING\s*\(|\)$', '', r['LNKG_WKT'].strip()).split(',')]
        if len(pts) < 2:
            continue
        a, b = str(r['BGNG_LNKG_ID']), str(r['END_LNKG_ID'])
        if a == b:
            continue
        nodes.setdefault(a, pts[0]); nodes.setdefault(b, pts[-1])
        edges.append((str(r['LNKG_ID']), a, b, pts, kind(r)))
    tmp = tempfile.mkdtemp(prefix='pednet_')
    nf, ef = os.path.join(tmp, 'n.nod.xml'), os.path.join(tmp, 'e.edg.xml')
    with open(nf, 'w') as f:
        f.write('<nodes>\n')
        for k, (x, y) in nodes.items():
            f.write('  <node id="n%s" x="%.7f" y="%.7f" type="priority"/>\n' % (k, x, y))
        f.write('</nodes>\n')
    with open(ef, 'w') as f:
        f.write('<edges>\n')
        for eid, a, b, pts, kd in edges:
            shape = ' '.join('%.7f,%.7f' % p for p in pts)
            f.write('  <edge id="w%s" from="n%s" to="n%s" type="%s" numLanes="1" speed="2.0" width="3" allow="pedestrian" shape=%s/>\n'
                    % (eid, a, b, kd, quoteattr(shape)))
        f.write('</edges>\n')
    plain = os.path.join(tmp, 'out.net.xml')
    subprocess.run([sumo_bin('netconvert'), '-n', nf, '-e', ef, '--proj.utm', '--no-internal-links', '--no-turnarounds',
                    '--junctions.corner-detail', '0', '--default.junctions.radius', '0.5', '--geometry.remove', 'false',
                    '--ignore-errors', '--no-warnings', '-o', plain], check=True, stdout=subprocess.DEVNULL)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(plain, 'rb') as fi, gzip.open(out, 'wb', compresslevel=9) as fo:
        shutil.copyfileobj(fi, fo)
    shutil.rmtree(tmp, ignore_errors=True)
    print('보행 도로망: 노드 %d · 길 %d (%s)' % (len(nodes), len(edges), out))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
