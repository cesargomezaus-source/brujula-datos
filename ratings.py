#!/usr/bin/env python3
"""ratings.py — cambios de calificación de los bancos (suben, bajan, inician) desde Finviz.

Por qué existe (18 dic 2026): Yahoo entrega la historia de calificaciones con semanas
de retraso. Finviz muestra los cambios reales más recientes en la página de cada acción,
gratis y sin clave. Solo acciones de EE. UU.

Uso: python3 -I ratings.py data/core.json data/ratings.json
Salida: {"asof": segundos, "fuente": "Finviz", "r": {"AAPL": [[ts, firma, accion, de, a, objetivo, objetivo_anterior], ...]}}
Mismo formato que fund[s]['ud'] de core.json; accion = up | down | init | reit | main.
"""
import html, json, re, subprocess, sys, time

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36'
ACC = {'upgrade': 'up', 'downgrade': 'down', 'initiated': 'init', 'resumed': 'init',
       'reiterated': 'reit', 'maintains': 'main', 'target': 'main'}
DIAS = 120


def curl(url):
    r = subprocess.run(['curl', '-sSL', '--max-time', '25', '-A', UA, url], capture_output=True)
    return r.stdout.decode('utf-8', 'ignore')


def num(s):
    m = re.findall(r'[\d.]+', (s or '').replace(',', ''))
    return float(m[-1]) if m else None


def de_finviz(sym):
    t = curl('https://finviz.com/quote.ashx?t=%s&p=d' % sym)
    out = []
    for m in re.finditer(r'\{"dateTimestamp":(\d+),"eventType":"chartEvent/ratings","ratings":(\[.*?\])\}', t):
        ts = int(m.group(1))
        try:
            lst = json.loads(m.group(2))
        except Exception:
            continue
        for x in lst:
            rat = html.unescape(html.unescape(x.get('rating') or ''))
            de, _, a = rat.partition('→') if '→' in rat else ('', '', rat)
            tp = html.unescape(html.unescape(x.get('targetPrice') or ''))
            tps = [num(p) for p in tp.split('→')] if tp else []
            out.append([ts, (x.get('analyst') or '')[:40], ACC.get((x.get('action') or '').strip().lower(), 'main'),
                        de.strip()[:24], a.strip()[:24], tps[-1] if tps else None, tps[0] if len(tps) > 1 else None])
    return out


def main():
    core = json.load(open(sys.argv[1]))
    syms = [e['s'] for e in core.get('list', []) if e.get('type') == 'EQUITY' and '.' not in e['s']]
    lim = time.time() - DIAS * 86400
    res, fallos = {}, 0
    for s in syms:
        try:
            r = [x for x in de_finviz(s) if x[0] >= lim]
        except Exception:
            r = None
        if r is None:
            fallos += 1
        elif r:
            vistos, uno = set(), []
            for x in sorted(r, key=lambda x: -x[0]):
                k = (x[0] // 86400, x[1], x[2])
                if k not in vistos:
                    vistos.add(k); uno.append(x)
            res[s] = uno[:8]
        time.sleep(1.5)
    if len(syms) and fallos > len(syms) / 2:
        print('NO SE PUBLICA: Finviz falló en %d de %d' % (fallos, len(syms)))
        sys.exit(1)
    json.dump({'asof': int(time.time()), 'fuente': 'Finviz', 'r': res}, open(sys.argv[2], 'w'), separators=(',', ':'))
    nuevo = max((v[0][0] for v in res.values()), default=0)
    print('OK ratings %d acciones con cambios, el más nuevo %s' % (len(res), time.strftime('%Y-%m-%d', time.gmtime(nuevo))))


if __name__ == '__main__':
    main()
