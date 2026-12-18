# Valor y riesgo de la Brújula (18 dic 2026).
# Fórmulas adaptadas de astra-bloomberg-terminal (MIT, Phosphenq) y reescritas aquí:
#  1) Valor propio de cada empresa: DCF en dos etapas + DCF inverso (empresas normales)
#     y valor justo por ROE para bancos y aseguradoras (P/VL justificado), con chequeo por dividendos.
#  2) Riesgo: Monte Carlo con colas gruesas (t de Student) a 52 semanas, VaR y CVaR al 95 %,
#     caída máxima histórica, por posición y para la cartera entera.
#  3) Sharpe deflactado (Bailey y López de Prado): probabilidad de que una regla gane por algo más que suerte.
# Datos gratis: precios semanales de data/flt.json; estados financieros de Yahoo fundamentals-timeseries (sin clave).
# Uso: python3 -I valor.py data/flt.json data/cartera.json data/valor.json
import json, sys, time, math, random, subprocess, urllib.parse
from datetime import datetime, timezone

UA = 'Mozilla/5.0'
def curl(url):
    return subprocess.run(['curl', '-sS', '--max-time', '60', '-A', UA, url], capture_output=True, text=True).stdout

# Empresas a valorar: la cesta, las australianas en cartera y la lista del plan de dilución.
NORMALES = ['LLY', 'MAR', 'MRK', 'CVX', 'CSX', 'FCX', 'PANW', 'CRWD', 'ABNB', 'KO', 'AMGN',
            'BHP.AX', 'AMC.AX', 'COL.AX', 'WOW.AX', 'AGL.AX', 'ORG.AX', 'TLS.AX', 'WDS.AX', 'GMG.AX', 'SCG.AX', 'CSL.AX', 'WES.AX']
FINANCIERAS = ['SUN.AX', 'QBE.AX', 'IAG.AX', 'CBA.AX', 'NAB.AX', 'WBC.AX', 'ANZ.AX', 'MQG.AX']
REIT = {'GMG.AX', 'SCG.AX'}  # su flujo libre mezcla desarrollo inmobiliario: valor menos fiable
FS = ('annualFreeCashFlow,annualTotalRevenue,annualOperatingRevenue,annualNetIncome,annualOrdinarySharesNumber,annualTotalDebt,'
      'annualCashAndCashEquivalents,annualStockholdersEquity,annualCashDividendsPaid')
RF = {'USD': 0.043, 'AUD': 0.044}   # bono a 10 años; el de EE. UU. se reemplaza cada día por la curva del Tesoro (ver tesoro())
ERP = 0.05                          # prima de riesgo del mercado accionario
G_TERM = 0.025                      # crecimiento perpetuo
BENCH = {'USD': 'SPY', 'AUD': 'A200.AX'}

def fundamentals(s):
    p1 = int(time.time()) - 6 * 365 * 86400; p2 = int(time.time())
    for k in range(3):
        try:
            r = json.loads(curl(f'https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{urllib.parse.quote(s)}?type={FS}&period1={p1}&period2={p2}'))['timeseries']['result']
            D, cur = {}, None
            for row in r:
                t = [x for x in row if x.startswith('annual')]
                if not t: continue
                vals = [x for x in row[t[0]] if x and x.get('reportedValue')]
                D[t[0][6:]] = {x['asOfDate']: x['reportedValue']['raw'] for x in vals}
                cur = cur or (vals[0].get('currencyCode') if vals else None)
            return D, cur
        except Exception:
            time.sleep(3 + 5 * k)
    return {}, None

def fx(a, b):
    # precio de 1 unidad de a en b, último cierre de Yahoo
    if not a or not b or a == b: return 1.0
    try:
        r = json.loads(curl(f'https://query2.finance.yahoo.com/v8/finance/chart/{a}{b}=X?range=5d&interval=1d'))['chart']['result'][0]
        c = [x for x in r['indicators']['quote'][0]['close'] if x]
        return c[-1]
    except Exception:
        return None

def last(D, k, n=1):
    v = D.get(k) or {}
    ks = sorted(v)
    return [v[x] for x in ks[-n:]] if ks else []

def beta(w, wb):
    n = min(len(w), len(wb), 157)
    a = [w[-n + i] / w[-n + i - 1] - 1 for i in range(1, n)]
    b = [wb[-n + i] / wb[-n + i - 1] - 1 for i in range(1, n)]
    mb = sum(b) / len(b); ma = sum(a) / len(a)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)); var = sum((y - mb) ** 2 for y in b)
    return max(0.5, min(2.0, cov / var)) if var else 1.0

def dcf(fcf0, g1, r, shares, netdebt, years=5):
    # dos etapas: g1 baja en línea recta hasta G_TERM en `years` años; luego perpetuidad
    if r <= G_TERM + 0.005: return None
    pv, f = 0.0, fcf0
    for t in range(1, years + 1):
        g = g1 + (G_TERM - g1) * (t - 1) / max(1, years - 1)
        f *= 1 + g; pv += f / (1 + r) ** t
    tv = f * (1 + G_TERM) / (r - G_TERM)
    pv += tv / (1 + r) ** years
    return (pv - netdebt) / shares

def reverse_dcf(price, fcf0, r, shares, netdebt):
    # crecimiento inicial que el precio de hoy ya supone
    lo, hi = -0.3, 0.6
    f = lambda g: (dcf(fcf0, g, r, shares, netdebt) or 0) - price
    if f(lo) > 0 or f(hi) < 0: return None
    for _ in range(80):
        m = (lo + hi) / 2
        if f(m) > 0: hi = m
        else: lo = m
    return (lo + hi) / 2

def valor_normal(s, D, cur, pcur, price, beta_):
    fcf = last(D, 'FreeCashFlow', 3); sh = last(D, 'OrdinarySharesNumber')
    if not fcf or not sh or not sh[0]: return {'nota': 'sin datos de flujo libre o acciones'}
    k = fx(cur, pcur)
    if k is None: return {'nota': 'sin tipo de cambio'}
    fcf0 = sum(fcf) / len(fcf) * k              # promedio de 3 años: menos ruido que un solo año
    if fcf0 <= 0: return {'nota': 'flujo libre negativo: el DCF no aplica'}
    debt = (last(D, 'TotalDebt') or [0])[0] * k; cash = (last(D, 'CashAndCashEquivalents') or [0])[0] * k
    # Yahoo deja vacío annualTotalRevenue; los ingresos vienen en annualOperatingRevenue (comprobado el 18 dic 2026)
    rev = last(D, 'TotalRevenue', 4) or last(D, 'OperatingRevenue', 4)
    g = (rev[-1] / rev[0]) ** (1 / (len(rev) - 1)) - 1 if len(rev) >= 2 and rev[0] and rev[-1] and rev[0] > 0 else 0.05
    g = max(0.0, min(0.20, g))
    g_fuente = 'ingresos' if len(rev) >= 2 else 'supuesto 5 %'
    r = RF.get(pcur, 0.044) + beta_ * ERP
    v = dcf(fcf0, g, r, sh[0], debt - cash)
    grid = [[round(dcf(fcf0, g + dg, r + dr, sh[0], debt - cash) or 0, 2) for dg in (-0.04, -0.02, 0, 0.02, 0.04)] for dr in (-0.02, -0.01, 0, 0.01, 0.02)]
    ig = reverse_dcf(price, fcf0, r, sh[0], debt - cash)
    if v is not None and v <= 0:
        return {'metodo': 'DCF', 'valor': None, 'g': round(g, 4), 'r': round(r, 4), 'beta': round(beta_, 2),
                'nota': 'la deuda neta pesa más que el flujo de caja descontado: el DCF no aplica'}
    return {'metodo': 'DCF', 'valor': round(v, 2) if v else None, 'g': round(g, 4), 'g_fuente': g_fuente, 'r': round(r, 4), 'beta': round(beta_, 2),
            'g_implicito': round(ig, 4) if ig is not None else None, 'grid': grid,
            'grid_g': [-0.04, -0.02, 0, 0.02, 0.04], 'grid_r': [-0.02, -0.01, 0, 0.01, 0.02],
            'nota': 'REIT: el flujo libre incluye desarrollo, valor orientativo' if s in REIT else ''}

def valor_financiera(s, D, cur, pcur, price, beta_):
    ni = last(D, 'NetIncome', 3); eq = last(D, 'StockholdersEquity', 3); sh = last(D, 'OrdinarySharesNumber')
    if not ni or not eq or not sh or not sh[0]: return {'nota': 'sin utilidad, patrimonio o acciones'}
    k = fx(cur, pcur)
    if k is None: return {'nota': 'sin tipo de cambio'}
    roe = sum(n / e for n, e in zip(ni, eq) if e) / len(ni)
    bvps = eq[-1] * k / sh[0]
    r = RF.get(pcur, 0.044) + beta_ * ERP
    g = min(G_TERM + 0.01, roe * 0.35)          # crecimiento sostenible con ~35 % de utilidad retenida, tope 3,5 %
    v = bvps * (roe - g) / (r - g) if r > g else None
    div = last(D, 'CashDividendsPaid')
    dps = abs(div[0]) * k / sh[0] if div and div[0] else None
    ddm = dps * (1 + g) / (r - g) if dps and r > g else None
    return {'metodo': 'ROE (P/VL justificado)', 'valor': round(v, 2) if v else None, 'roe': round(roe, 4), 'vl_accion': round(bvps, 2),
            'r': round(r, 4), 'g': round(g, 4), 'beta': round(beta_, 2), 'dividendos': round(ddm, 2) if ddm else None,
            'nota': 'banco o aseguradora: el DCF no aplica'}

# ---------- curva del Tesoro de EE. UU. (gratis, sin clave) ----------
PLAZOS = [('1M', 'BC_1MONTH'), ('3M', 'BC_3MONTH'), ('6M', 'BC_6MONTH'), ('1A', 'BC_1YEAR'), ('2A', 'BC_2YEAR'),
          ('5A', 'BC_5YEAR'), ('10A', 'BC_10YEAR'), ('20A', 'BC_20YEAR'), ('30A', 'BC_30YEAR')]

def tesoro_mes(yyyymm):
    import re
    x = curl('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month=' + yyyymm)
    filas = []
    for e in x.split('<m:properties>')[1:]:
        f = re.search(r'NEW_DATE[^>]*>([0-9-]{10})', e)
        if not f: continue
        d = {}
        for k, tag in PLAZOS:
            m = re.search(r'<d:' + tag + r'[^>]*>([0-9.]+)<', e)
            if m: d[k] = float(m.group(1))
        if '10A' in d and '3M' in d: filas.append((f.group(1), d))
    return sorted(filas)

def tesoro():
    # Curva oficial diaria (home.treasury.gov). Devuelve la de hoy y la de hace un año, y los dos diferenciales que se vigilan.
    hoy = datetime.now(timezone.utc)
    def ym(y, m): return '%04d%02d' % (y, m)
    filas = tesoro_mes(ym(hoy.year, hoy.month)) or tesoro_mes(ym(hoy.year - (hoy.month == 1), 12 if hoy.month == 1 else hoy.month - 1))
    if not filas: return None
    f, d = filas[-1]
    antes = tesoro_mes(ym(hoy.year - 1, hoy.month))
    a = [r for r in antes if r[0] <= str(hoy.year - 1) + f[4:]]
    out = {'fecha': f, 'curva': d, 'fuente': 'Departamento del Tesoro de EE. UU. (Daily Treasury Par Yield Curve)',
           'd10_2': round(d['10A'] - d['2A'], 2) if '2A' in d else None, 'd10_3m': round(d['10A'] - d['3M'], 2)}
    if a: out['hace_un_ano'] = {'fecha': a[-1][0], 'curva': a[-1][1]}
    return out

# ---------- riesgo ----------
def rets(w):
    return [math.log(w[i] / w[i - 1]) for i in range(1, len(w)) if w[i] and w[i - 1]]

def tdraw(nu):
    # t de Student con varianza 1
    z = random.gauss(0, 1); c = sum(random.gauss(0, 1) ** 2 for _ in range(nu))
    return z / math.sqrt(c / nu) / math.sqrt(nu / (nu - 2))

def monte_carlo(rs, paths=4000, h=52, nu=4):
    mu = sum(rs) / len(rs); sd = (sum((x - mu) ** 2 for x in rs) / (len(rs) - 1)) ** 0.5
    out = sorted(math.exp(sum(mu + sd * tdraw(nu) for _ in range(h))) - 1 for _ in range(paths))
    q = lambda p: out[int(p * (paths - 1))]
    var = -q(0.05); cvar = -sum(out[:int(0.05 * paths)]) / int(0.05 * paths)
    return {'p5': round(q(0.05), 4), 'p50': round(q(0.5), 4), 'p95': round(q(0.95), 4), 'var95': round(var, 4), 'cvar95': round(cvar, 4)}

def max_dd(w):
    pk, dd = w[0], 0
    for x in w:
        pk = max(pk, x); dd = min(dd, x / pk - 1)
    return round(dd, 4)

# ---------- Sharpe deflactado ----------
def ncdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))
def ninv(p):
    lo, hi = -10.0, 10.0
    for _ in range(100):
        m = (lo + hi) / 2
        if ncdf(m) < p: lo = m
        else: hi = m
    return (lo + hi) / 2

def deflated_sharpe(r, trials, sr_var):
    # r: retornos del período de la regla elegida; trials: cuántas variantes se probaron; sr_var: varianza de sus Sharpe
    n = len(r); mu = sum(r) / n; sd = (sum((x - mu) ** 2 for x in r) / (n - 1)) ** 0.5
    if not sd: return None
    sr = mu / sd
    sk = sum(((x - mu) / sd) ** 3 for x in r) / n; ku = sum(((x - mu) / sd) ** 4 for x in r) / n
    e = 0.5772156649
    sr0 = math.sqrt(max(sr_var, 1e-12)) * ((1 - e) * ninv(1 - 1 / trials) + e * ninv(1 - 1 / (trials * math.e))) if trials > 1 else 0
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    return {'sharpe_anual': round(sr * math.sqrt(52), 2), 'umbral_anual': round(sr0 * math.sqrt(52), 2),
            'prob_real': round(ncdf((sr - sr0) * math.sqrt(n - 1) / den), 3), 'pruebas': trials}

def ema(w, n):
    a = 2 / (n + 1); e = sum(w[:n]) / n; out = [None] * (n - 1) + [e]
    for x in w[n:]:
        e = a * x + (1 - a) * e; out.append(e)
    return out

def regla_semanal(w, n):
    # en el mercado cuando el cierre está sobre su media de n semanas y la media sube frente a 10 semanas antes
    e = ema(w, n); r = []
    for i in range(n + 10, len(w) - 1):
        dentro = w[i] > e[i] and e[i] > e[i - 10]
        r.append(math.log(w[i + 1] / w[i]) if dentro else 0.0)
    return r

def main(flt_p, cart_p, out_p):
    random.seed(7)
    flt = json.load(open(flt_p))
    try: cart = json.load(open(cart_p))   # la cartera es privada: no vive en el repositorio público
    except Exception: cart = {'posiciones': []}
    px = lambda s: flt[s]['w'][-1] if s in flt and flt[s].get('w') else None
    res = {'fecha': datetime.now(timezone.utc).strftime('%Y-%m-%d'), 'fuente': 'Yahoo fundamentals-timeseries y precios semanales; fórmulas de astra-bloomberg-terminal (MIT) reescritas',
           'valor': {}, 'riesgo': {}, 'cartera': {}, 'estrategias': []}
    try:
        ts = tesoro()
    except Exception as ex:
        ts = None; print('AVISO tesoro', ex)
    if ts:
        res['tesoro'] = ts
        RF['USD'] = round(ts['curva']['10A'] / 100, 4)   # tasa libre de riesgo del día para el DCF
    res['rf'] = dict(RF)
    # 1) valor
    for s in NORMALES + FINANCIERAS:
        pcur = 'AUD' if s.endswith('.AX') else 'USD'
        w = (flt.get(s) or {}).get('w'); wb = (flt.get(BENCH[pcur]) or {}).get('w')
        price = px(s)
        D, cur = fundamentals(s); time.sleep(0.3)
        if not D or price is None:
            res['valor'][s] = {'nota': 'sin datos (Yahoo o precio)'}; continue
        b = beta(w, wb) if w and wb and len(w) > 60 else 1.0
        v = (valor_financiera if s in FINANCIERAS else valor_normal)(s, D, cur, pcur, price, b)
        v['precio'] = round(price, 2); v['moneda'] = pcur
        if v.get('valor'):
            v['margen'] = round(v['valor'] / price - 1, 4)
            v['entrada_7'] = round(v['valor'] / 1.07, 2)
        res['valor'][s] = v
    # 2) riesgo por posición y de la cartera
    pos = cart['posiciones']; tot = sum(p['aud'] for p in pos) or 1
    port = None
    for p in pos:
        w = (flt.get(p['serie']) or {}).get('w')
        if not w or len(w) < 60: continue
        rs = rets(w[-260:])
        res['riesgo'][p['nombre']] = dict(monte_carlo(rs), max_dd_10a=max_dd(w), peso=round(p['aud'] / tot, 4), aud=p['aud'])
        k = min(len(rs), 260)
        part = [x * p['aud'] / tot for x in rs[-k:]]
        port = part if port is None else [a + b for a, b in zip(port[-len(part):], part[-len(port):])]
    if port:
        mc = monte_carlo(port)
        res['cartera'] = dict(mc, total_aud=round(tot), perdida_mala_aud=round(mc['var95'] * tot), semanas=len(port))
    # 3) Sharpe deflactado de la regla de entrada (media de 50 semanas) contra variantes probadas
    for s in ['SPY', 'QQQ', 'GLD', 'SLV', 'BTC-USD', 'PMGOLD.AX', 'BHP.AX', 'LLY']:
        w = (flt.get(s) or {}).get('w')
        if not w or len(w) < 200: continue
        variantes = {n: regla_semanal(w, n) for n in (10, 20, 30, 40, 50, 60)}
        srs = []
        for r in variantes.values():
            m = sum(r) / len(r); sd = (sum((x - m) ** 2 for x in r) / (len(r) - 1)) ** 0.5
            srs.append(m / sd if sd else 0)
        mv = sum(srs) / len(srs); svar = sum((x - mv) ** 2 for x in srs) / (len(srs) - 1)
        d = deflated_sharpe(variantes[50], len(variantes), svar)
        if d: res['estrategias'].append(dict(d, activo=s, regla='media 50 semanas subiendo'))
    json.dump(res, open(out_p, 'w'), ensure_ascii=False, separators=(',', ':'))
    print('valor', sum(1 for v in res['valor'].values() if v.get('valor')), 'de', len(res['valor']), '| riesgo', len(res['riesgo']), '| estrategias', len(res['estrategias']))

if __name__ == '__main__':
    main(*sys.argv[1:4])
