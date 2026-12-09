#!/usr/bin/env python3
"""Lê o quadro LMA LOCAÇÕES no Trello e gera painel.html (e dados.json).

Variáveis de ambiente (nunca coloque a chave/token dentro do código):
  TRELLO_KEY, TRELLO_TOKEN   obrigatórias
  TRELLO_BOARD_ID            opcional; se faltar, procura o quadro pelo nome
  TRELLO_BOARD_NAME          opcional, padrão "LMA LOCAÇÕES"

Uso:  python3 atualizar_painel.py
Depois abra painel.html no navegador. Para atualização contínua, agende este
script (cron no Linux/Mac, Agendador de Tarefas no Windows) a cada 10-15 min.
"""
import io, json, os, re, sys, unicodedata, urllib.error, urllib.parse, urllib.request, zipfile
from datetime import datetime, timezone
from pathlib import Path

AQUI = Path(__file__).parent
CATEGORIAS = {'Gerador', 'Plataforma', 'Empilhadeira'}


def api(caminho, **params):
    params.update(key=os.environ['TRELLO_KEY'], token=os.environ['TRELLO_TOKEN'])
    url = f"https://api.trello.com/1{caminho}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            k, t = os.environ['TRELLO_KEY'], os.environ['TRELLO_TOKEN']
            sys.exit(f'O Trello recusou a chave/token (HTTP 401). Confira os segredos TRELLO_KEY '
                     f'({len(k)} caracteres, deveria ter 32) e TRELLO_TOKEN ({len(t)} caracteres, '
                     f'normalmente 64 a 76) e se não estão trocados.')
        raise


def linha(desc, chave):
    m = re.search(r'(?:^|\n)[^\n]*?' + chave + r'[^\n]*', desc, re.I)
    if not m:
        return ''
    s = re.sub(r'[*_]', '', m.group(0))
    s = re.sub(r'^[\s\-\']*', '', s)
    s = re.sub(r'^[^:]*:', '', s, count=1) if ':' in s else re.sub(r'^\w+', '', s)
    return s.strip()


def data_do_nome(nome, hoje):
    m = re.search(r'(\d{1,2})/(\d{1,2})', nome)
    if not m:
        return None
    dia, mes = int(m.group(1)), int(m.group(2))
    ano = hoje.year
    if mes < hoje.month - 6:      # virada de ano (ex.: em dez, cartão de 05/01)
        ano += 1
    try:
        return datetime(ano, mes, dia).strftime('%Y-%m-%d')
    except ValueError:
        return None


def historico(bid, listas):
    """Movimentações dos cartões entre listas: {id_cartao: [[etapa, data_iso], ...]}.
    Usado pelo painel para lead time, eficiência no prazo e tempo em cada etapa."""
    acoes, antes = [], None
    for _ in range(20):                      # até 20 mil movimentações
        p = dict(filter='createCard,updateCard:idList,copyCard,moveCardToBoard,convertToCardFromCheckItem',
                 limit=1000, memberCreator='false')
        if antes:
            p['before'] = antes
        lote = api(f'/boards/{bid}/actions', **p)
        acoes += lote
        if len(lote) < 1000:
            break
        antes = lote[-1]['id']
    hist = {}
    for a in acoes:
        d = a.get('data') or {}
        cid = (d.get('card') or {}).get('id')
        lst = (d.get('listAfter') or d.get('list') or {}).get('id')
        if cid and lst in listas:
            etapa = listas[lst][0].replace('Concluida', 'Concluída')
            hist.setdefault(cid, []).append([etapa, a['date']])
    for cid, h in hist.items():
        h.sort(key=lambda x: x[1])
        hist[cid] = [x for i, x in enumerate(h) if i == 0 or x[0] != h[i - 1][0]]
    return hist


def sem_acento(t):
    return unicodedata.normalize('NFD', t or '').encode('ascii', 'ignore').decode().lower()


def categoria(card):
    """Tipo de equipamento pela etiqueta do cartão (aceita maiúsculas, acentos, emoji e texto extra)."""
    for n in (l.get('name', '') for l in card.get('labels', [])):
        b = sem_acento(n)
        for cat in ('Gerador', 'Plataforma', 'Empilhadeira'):
            if cat.lower() in b:
                return cat
    return None


def normalizar(card, listas, campos, hoje, hist=None, membros=None):
    """Converte um cartão do Trello no formato usado pelo painel (ou None)."""
    if card.get('isTemplate') or sem_acento(card.get('name', '')).startswith('modelo'):
        return None                # cartões modelo ficam de fora
    cat = categoria(card)
    if not cat:                    # sem etiqueta de equipamento fica de fora
        return None
    nome = card['name'].replace('\n', ' ')
    etapa, pos = listas.get(card['idList'], ('', 99))
    desc = card.get('desc', '')

    turno = None
    for item in card.get('customFieldItems', []):
        c = campos.get(item['idCustomField'])
        if c and c['name'] == 'Prioridade':
            v = (item.get('value') or {}).get('text') or c['opcoes'].get(item.get('idValue'))
            turno = (v or '').replace('Período ', '') or None

    cli = re.sub(r'\bURGENTE\b', '', nome, flags=re.I).split(':')[0]
    cli = re.sub(r'\(?\b\d{1,2}/\d{1,2}(/\d{2,4})?\)?', '', cli)
    cli = re.sub(r'\b(CLIENTE RETIRA|URGENTE|ENTREGA PELA LMA|MOVIMENTAÇÃO)\b.*', '', cli)
    cli = re.sub(r'\s*-\s*(-\s*)?[\wÁ-Ú ]+/SP.*$', '', cli)
    cli = re.sub(r'[\s\-/(]+$', '', cli).strip()

    eq = linha(desc, 'Equipamento')
    kva = None
    if cat == 'Gerador':
        m = re.search(r'(\d{2,3})\s*KVA', eq, re.I)
        kva = int(m.group(1)) if m else None
    per = linha(desc, 'Período Loca')
    m = re.search(r'(\d+)\s*(dia|mes|mês)', per, re.I)
    dias = int(m.group(1)) * (30 if m.group(2).lower().startswith('m') else 1) if m else None
    tens = next((v for v in ('220', '380', '440') if v in linha(desc, 'Tensão')), None)

    return dict(
        cli=cli or nome[:30], cat=cat, etapa=etapa.replace('Concluida', 'Concluída'),
        fluxo='desmob' if 'desmobiliz' in etapa.lower() else 'remessa', pos=pos,
        done=bool(card.get('dueComplete')), turno=turno,
        ativ=card['dateLastActivity'][:10],
        criado=datetime.fromtimestamp(int(card['id'][:8], 16), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        com=card.get('badges', {}).get('comments', 0),
        data=data_do_nome(nome, hoje), eq=eq[:70], kva=kva, dias=dias, tens=tens,
        urg='URGENTE' in nome.upper(),
        hist=(hist or {}).get(card['id'], []),
        url=card.get('shortUrl'),
        resp=next((membros[m] for m in card.get('idMembers', []) if m in (membros or {})), None))


def achar_board():
    bid = os.environ.get('TRELLO_BOARD_ID')
    if bid:
        return bid
    nome = os.environ.get('TRELLO_BOARD_NAME', 'LMA LOCAÇÕES').lower()
    for b in api('/members/me/boards', fields='name,closed'):
        if not b.get('closed') and b['name'].lower() == nome:
            return b['id']
    sys.exit(f'Quadro "{nome}" não encontrado. Defina TRELLO_BOARD_ID.')


def montar_zip(html):
    """Zip com o painel como index.html (formato aceito pelo deploy do Netlify)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('index.html', html.encode('utf-8'))
        # força o navegador a tratar a página como HTML (e não como texto)
        z.writestr('_headers', '/\n  Content-Type: text/html; charset=utf-8\n/index.html\n  Content-Type: text/html; charset=utf-8\n')
    return buf.getvalue()


def publicar(html):
    """Envia o painel ao Netlify, se NETLIFY_TOKEN e NETLIFY_SITE_ID estiverem definidos."""
    token, site = os.environ.get('NETLIFY_TOKEN'), os.environ.get('NETLIFY_SITE_ID')
    if not (token and site):
        return
    req = urllib.request.Request(
        f'https://api.netlify.com/api/v1/sites/{site}/deploys', data=montar_zip(html), method='POST',
        headers={'Content-Type': 'application/zip', 'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            info = json.load(r)
        url = info.get('ssl_url') or info.get('url')
        print('Publicado em', url)
        (AQUI / 'url_publicada.txt').write_text(url or '', encoding='utf-8')
    except urllib.error.HTTPError as e:
        (AQUI / 'url_publicada.txt').unlink(missing_ok=True)
        dica = {401: 'token inválido ou expirado: gere um novo e rode configurar_netlify.bat',
                403: 'o token não tem acesso a este site (token de outra conta?): rode configurar_netlify.bat com o token da conta onde está o site',
                404: 'site não encontrado: confira o NETLIFY_SITE_ID (Project ID)'}.get(e.code, 'confira NETLIFY_TOKEN e NETLIFY_SITE_ID')
        print(f'AVISO: painel gerado, mas o envio ao Netlify falhou (HTTP {e.code}): {dica}.')
    except Exception as e:
        (AQUI / 'url_publicada.txt').unlink(missing_ok=True)
        print('AVISO: painel gerado, mas o envio ao Netlify falhou:', e)



# ---------------------------------------------------------------------------
#  Relatório de O.M. (ordens de manutenção) exportado do sistema
#  Fonte: variável OM_URL (link de download do OneDrive/Google Drive, guardado
#  nos Secrets) ou, se não houver, o arquivo mais novo da pasta "planilhas/".
# ---------------------------------------------------------------------------
import xml.etree.ElementTree as ET
from datetime import timedelta

_NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
_DATAS = {'Dt. abertura': 'ab', 'Dt. previsão entrega': 'pe', 'Dt. entrega': 'en', 'Dt. fechamento': 'fe'}
_TEXTOS = {'Número': 'n', 'Cliente': 'cli', 'Equipamento': 'eq', 'Patr./Núm. série': 'pat', 'Status patrimônio': 'st',
           'O': 'of', 'C': 'co', 'Tipo O.M.': 'tipo', 'Tipo': 'io', 'Res. execução': 'resp', 'Atendente': 'at', 'Cidade': 'cid'}


def _col(ref):
    n = 0
    for ch in re.match(r'[A-Z]+', ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _xlsx_linhas(conteudo):
    z = zipfile.ZipFile(io.BytesIO(conteudo))
    ss = []
    if 'xl/sharedStrings.xml' in z.namelist():
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', _NS):
            ss.append(''.join(t.text or '' for t in si.iter(f"{{{_NS['m']}}}t")))
    folha = sorted(n for n in z.namelist() if re.match(r'xl/worksheets/sheet\d+\.xml$', n))[0]
    linhas = []
    for row in ET.fromstring(z.read(folha)).iter(f"{{{_NS['m']}}}row"):
        lin = {}
        for c in row.findall('m:c', _NS):
            t, v = c.get('t'), c.find('m:v', _NS)
            if t == 's' and v is not None:
                val = ss[int(v.text)]
            elif t == 'inlineStr':
                val = ''.join(x.text or '' for x in c.iter(f"{{{_NS['m']}}}t"))
            else:
                val = v.text if v is not None else None
            lin[_col(c.get('r'))] = val
        if lin:
            linhas.append([lin.get(i) for i in range(max(lin) + 1)])
    return linhas


def _csv_linhas(conteudo):
    import csv
    txt = conteudo.decode('utf-8-sig', errors='replace')
    sep = ';' if txt.split('\n', 1)[0].count(';') >= txt.split('\n', 1)[0].count(',') else ','
    return list(csv.reader(io.StringIO(txt), delimiter=sep))


def _data(v):
    if v in (None, ''):
        return None
    try:
        return (datetime(1899, 12, 30) + timedelta(days=float(v))).strftime('%Y-%m-%dT%H:%M')
    except ValueError:
        for f in ('%d/%m/%Y %H:%M:%S', '%d/%m/%Y %H:%M', '%d/%m/%Y', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
            try:
                return datetime.strptime(str(v).strip(), f).strftime('%Y-%m-%dT%H:%M')
            except ValueError:
                pass
    return None


def _cat_om(eq, pat):
    p = (pat or '').upper()
    e = sem_acento(eq or '').upper()
    if p.startswith('GG') or 'GERADOR' in e:
        return 'Gerador'
    if p.startswith('PTA') or 'PLATAFORMA' in e:
        return 'Plataforma'
    if 'SOLDA' in e:
        return 'Máquina de solda'
    if p.startswith('EM') or re.search(r'EMPILHADEIRA|TRANSPALETEIRA|REBOCADOR|CARREGADOR|BATERIA', e):
        return 'Empilhadeira'
    return 'Outros'


def _baixar(url):
    m = re.search(r'drive\.google\.com/(?:file/d/|open\?id=)([\w-]+)', url)
    if m:
        url = f'https://drive.google.com/uc?export=download&id={m.group(1)}'
    elif ('1drv.ms' in url or 'sharepoint.com' in url or 'onedrive' in url) and 'download=1' not in url:
        url += ('&' if '?' in url else '?') + 'download=1'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


FILIAL_PADRAO = 'Matriz'   # nome usado quando a planilha não tem a coluna "Filial"


def _parse_om(conteudo, nome):
    """Converte o conteúdo de uma planilha em lista de O.M. (vazia se o formato não bater)."""
    linhas = _xlsx_linhas(conteudo) if conteudo[:2] == b'PK' else _csv_linhas(conteudo)
    if not linhas:
        return []
    cab = [str(c or '').strip() for c in linhas[0]]
    idx = {c: i for i, c in enumerate(cab)}
    falta = [c for c in ('Número', 'Dt. abertura', 'Cliente', 'Equipamento', 'O') if c not in idx]
    if falta:
        print(f'  ! {nome} ignorada: faltam as colunas {falta}')
        return []
    col_tec = next((c for c in cab if 'TECNICO' in sem_acento(c).upper() and 'MECANICO' in sem_acento(c).upper()), None)
    col_fil = next((c for c in cab if sem_acento(c).strip().lower() in ('filial', 'unidade', 'filial/unidade')), None)
    padrao = os.environ.get('OM_FILIAL_PADRAO', '').strip() or FILIAL_PADRAO
    oms = []
    for lin in linhas[1:]:
        g = lambda c: lin[idx[c]] if c in idx and idx[c] < len(lin) else None
        if not g('Número'):
            continue
        o = {k: (str(g(c)).strip() if g(c) not in (None, '') else '') for c, k in _TEXTOS.items()}
        o['n'] = re.sub(r'\.0$', '', o['n'])
        o.update({k: _data(g(c)) for c, k in _DATAS.items()})
        o['pat'] = re.sub(r'\s+SN:.*$', '', o['pat'])
        o['cat'] = _cat_om(o['eq'], o['pat'])
        o['tec'] = ' '.join(str(g(col_tec) or '').split()) if col_tec else ''
        fil = str(g(col_fil) or '').strip() if col_fil else ''
        o['fil'] = ' '.join(fil.split()).title() if fil else padrao
        oms.append(o)
    return oms


def _versoes_planilhas(pasta):
    """Todas as versões das planilhas, da mais antiga para a mais nova.

    Usa o histórico do Git: cada upload (mesmo com o mesmo nome de arquivo) é uma versão.
    Sem Git (rodando no computador), usa os arquivos da pasta.
    """
    import subprocess
    raiz = pasta.parent
    versoes = []
    try:
        log = subprocess.run(['git', '-C', str(raiz), 'log', '--reverse', '--format=@%H %ct',
                              '--name-only', '--diff-filter=AMR', '--', 'planilhas'],
                             capture_output=True, text=True, timeout=60, check=True).stdout
        commit = ct = None
        for ln in log.splitlines():
            if ln.startswith('@'):
                commit, ct = ln[1:].split()
            elif ln.strip() and Path(ln).suffix.lower() in ('.xlsx', '.csv'):
                r = subprocess.run(['git', '-C', str(raiz), 'show', f'{commit}:{ln.strip()}'],
                                   capture_output=True, timeout=60)
                if r.returncode == 0:
                    versoes.append((int(ct), Path(ln).name, r.stdout))
    except Exception as e:  # noqa: BLE001
        print(f'  (histórico do Git indisponível: {e})')
    # arquivos atuais da pasta (cobrem quem roda sem Git ou alterações ainda não enviadas)
    for p in sorted(pasta.glob('*')):
        if p.suffix.lower() in ('.xlsx', '.csv'):
            versoes.append((int(p.stat().st_mtime), p.name, p.read_bytes()))
    return versoes


def ler_om():
    """Junta todas as planilhas de O.M. enviadas, sem duplicar.

    Cada O.M. é identificada pelo Número. Se ela aparece em várias planilhas, vale a
    versão da planilha mais nova (andamento atualizado). O.M. que só existem em
    planilhas antigas continuam no painel. Nunca derruba o painel.
    """
    try:
        pasta = Path(__file__).with_name('planilhas')
        versoes = _versoes_planilhas(pasta) if pasta.exists() else []
        url = os.environ.get('OM_URL', '').strip().strip('"').strip("'")
        if url:
            versoes.append((int(datetime.now().timestamp()), 'link do Drive', _baixar(url)))
        if not versoes:
            return [], ''
        # ordena por data do envio; empate → a planilha que chega mais longe nas datas
        lidas = []
        for ct, nome, conteudo in versoes:
            if 'patrim' in sem_acento(nome).lower():
                continue   # planilha de patrimônio é lida por ler_frota()
            try:
                oms = _parse_om(conteudo, nome)
            except Exception as e:  # noqa: BLE001
                print(f'  ! Não consegui ler {nome}: {e}')
                continue
            if oms:
                ate = max((o[k] or '') for o in oms for k in ('ab', 'en', 'fe'))
                lidas.append((ct, ate, nome, oms))
        if not lidas:
            return [], ''
        lidas.sort(key=lambda x: (x[0], x[1]))
        todas = {}
        for _, _, _, oms in lidas:
            for o in oms:
                todas[(o['fil'].lower(), o['n'])] = o   # mesmo número em filiais diferentes não se mistura
        oms = sorted(todas.values(), key=lambda o: o['ab'] or '', reverse=True)
        nome = lidas[-1][2]
        fil = {}
        for o in oms:
            fil[o['fil']] = fil.get(o['fil'], 0) + 1
        print(f'  {len(lidas)} planilha(s) de O.M. lidas; {len(oms)} O.M. únicas (mais recente: {nome})')
        print('  por filial: ' + ', '.join(f'{k} {v}' for k, v in sorted(fil.items())))
        return oms, nome
    except Exception as e:  # noqa: BLE001
        print(f'  ! Não consegui ler o relatório de O.M.: {e}')
        return [], ''


# ---------------------------------------------------------------------------
#  Frota / locação: relatório de patrimônio (arquivo com "patrimonio" no nome,
#  na pasta planilhas/). É uma foto do momento: vale só o arquivo mais novo.
# ---------------------------------------------------------------------------
_UFS = set('AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO'.split())
_FORA_FROTA = ('vendido', 'transformado', 'sucata', 'devolvido')
_GRUPOS = {'MAQUINA DE SOLDA': 'Máquina de solda', 'EMPILHADEIRA': 'Empilhadeira', 'GERADORES DE ENERGIA': 'Gerador',
           'ATIVOS DIVERSOS': 'Ativos diversos', 'SUBLOCAÇÃO': 'Sublocação', 'SUBLOCACAO': 'Sublocação', 'USO E CONSUMO': 'Uso e consumo'}


def ler_frota():
    try:
        pasta = Path(__file__).with_name('planilhas')
        arqs = [a for a in pasta.glob('*') if a.suffix.lower() in ('.xlsx', '.csv') and 'patrim' in sem_acento(a.name).lower()] if pasta.exists() else []
        if not arqs:
            return [], ''
        def enviado_em(a):
            # no GitHub todos os arquivos chegam com a mesma data; vale a data do último envio (commit)
            import subprocess
            try:
                ct = subprocess.run(['git', '-C', str(pasta.parent), 'log', '-1', '--format=%ct', '--', f'planilhas/{a.name}'],
                                    capture_output=True, text=True, timeout=30).stdout.strip()
                return int(ct) if ct else int(a.stat().st_mtime)
            except Exception:  # noqa: BLE001
                return int(a.stat().st_mtime)
        arq = max(arqs, key=lambda a: (enviado_em(a), a.name))
        if len(arqs) > 1:
            print(f'  aviso: {len(arqs)} planilhas de patrimônio na pasta ({", ".join(x.name for x in arqs)}); usando a enviada por último: {arq.name}')
        conteudo = arq.read_bytes()
        linhas = _xlsx_linhas(conteudo) if conteudo[:2] == b'PK' else _csv_linhas(conteudo)
        cab = [str(c or '').strip() for c in linhas[0]]
        idx = {c: i for i, c in enumerate(cab)}
        falta = [c for c in ('Patrimônio', 'Status', 'Equipamento', 'Grupo') if c not in idx]
        if falta:
            print(f'  ! {arq.name} ignorada: faltam as colunas {falta}')
            return [], ''
        col_fil = next((c for c in cab if sem_acento(c).strip().lower() in ('matriz', 'filial', 'unidade')), None)
        frota = []
        for lin in linhas[1:]:
            g = lambda c: lin[idx[c]] if c in idx and idx[c] < len(lin) else None
            t = lambda c: ' '.join(str(g(c)).split()) if g(c) not in (None, '') else ''
            st = t('Status')
            if not t('Patrimônio') or not st or any(x in sem_acento(st).lower() for x in _FORA_FROTA):
                continue
            end = t('Endereço da obra')
            m = re.search(r'\b([A-Z]{2})\s*$', end)
            ref = t('Referência')
            pr = g('Previsão retorno')
            try:
                dias = int(float(g('Dias St. Atual') or 0))
            except ValueError:
                dias = 0
            grupo = t('Grupo').upper()
            # equipamentos de linha amarela cadastrados como "Ativos diversos" no sistema → Empilhadeira
            if grupo == 'ATIVOS DIVERSOS' and re.search(r'EMPILHADEIRA|TRANSPALETEIRA|EMPILHADOR|REBOCADOR', sem_acento(t('Equipamento')).upper()):
                grupo = 'EMPILHADEIRA'
            frota.append(dict(
                p=t('Patrimônio').strip('*').strip(), eq=t('Equipamento'), g=_GRUPOS.get(grupo, grupo.title() or 'Sem grupo'),
                st=st, cli=t('Localização / cliente / equipamento'), fan=t('Nome fantasia'), ob=t('Nome da obra'), end=end,
                uf=m.group(1) if m and m.group(1) in _UFS else '', um=_data(g('Última Mov.')), d=dias,
                pr=_data(pr) if pr not in (None, '') and not str(pr).lower().startswith('sem') else None,
                ref=ref if re.match(r'^[A-Z]{2,3}\.\d', ref) else '', mc=t('Marca'),
                fil=(t(col_fil).title() if col_fil and t(col_fil) else FILIAL_PADRAO)))
            frota[-1] = {k: v for k, v in frota[-1].items() if v not in ('', None, 0)}   # arquivo menor
        fil = {}
        for x in frota:
            fil[x.get('fil', FILIAL_PADRAO)] = fil.get(x.get('fil', FILIAL_PADRAO), 0) + 1
        print(f'  {len(frota)} patrimônios da frota lidos ({arq.name}) · por filial: ' + ', '.join(f'{k} {v}' for k, v in sorted(fil.items())))
        return frota, arq.name
    except Exception as e:  # noqa: BLE001
        print(f'  ! Não consegui ler o relatório de patrimônio: {e}')
        return [], ''


def main():
    # limpa espaços/quebras de linha que às vezes vêm junto ao copiar as chaves
    for v in ('TRELLO_KEY', 'TRELLO_TOKEN', 'TRELLO_BOARD_ID', 'NETLIFY_TOKEN', 'NETLIFY_SITE_ID'):
        if v in os.environ:
            os.environ[v] = os.environ[v].strip().strip('"').strip("'").strip()
    for v in ('TRELLO_KEY', 'TRELLO_TOKEN'):
        if not os.environ.get(v):
            sys.exit(f'Falta a variável de ambiente {v}.')
    hoje = datetime.now()
    bid = achar_board()
    todas = api(f'/boards/{bid}/lists', filter='all', fields='name,pos,closed')
    etapas = [l['name'].replace('Concluida', 'Concluída') for l in sorted((x for x in todas if not x['closed']), key=lambda x: x['pos'])
              if not re.search(r'modelo|template', l['name'], re.I)]
    listas = {l['id']: (l['name'], l.get('pos', 0)) for l in todas}
    campos = {c['id']: dict(name=c['name'],
                            opcoes={o['id']: o['value'].get('text', '') for o in c.get('options', [])})
              for c in api(f'/boards/{bid}/customFields')}
    cards = api(f'/boards/{bid}/cards', customFieldItems='true',
                fields='name,desc,idList,labels,dateLastActivity,dueComplete,badges,shortUrl,idMembers,isTemplate')
    try:
        hist = historico(bid, listas)
    except Exception as e:                   # sem histórico o painel ainda funciona
        print('AVISO: não consegui ler o histórico de movimentações:', e)
        hist = {}
    try:
        membros = {m['id']: m.get('fullName') or m.get('username') for m in api(f'/boards/{bid}/members', fields='fullName,username')}
    except Exception:
        membros = {}
    dados = [r for r in (normalizar(c, listas, campos, hoje, hist, membros) for c in cards) if r]
    print(f'{len(cards)} cartões lidos no Trello; {len(dados)} com etiqueta de equipamento (Gerador/Plataforma/Empilhadeira).')
    if not dados:
        etiquetas = {}
        for c in cards:
            for l in c.get('labels', []):
                etiquetas[l.get('name') or '(sem nome)'] = etiquetas.get(l.get('name') or '(sem nome)', 0) + 1
        sys.exit('ERRO: nenhum cartão com etiqueta Gerador/Plataforma/Empilhadeira. O painel anterior foi mantido no ar. '
                 f'Etiquetas encontradas nos cartões: {etiquetas or "nenhuma"}')
    (AQUI / 'dados.json').write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding='utf-8')
    html = (AQUI / 'modelo.html').read_text(encoding='utf-8')
    html = html.replace('/*DATA*/[]', json.dumps(dados, ensure_ascii=False))
    html = html.replace('/*ETAPAS*/[]', json.dumps(etapas, ensure_ascii=False))
    oms, fonte_om = ler_om()
    html = html.replace('/*OM*/[]', json.dumps(oms, ensure_ascii=False))
    html = html.replace("/*OMFONTE*/''", json.dumps(fonte_om))
    frota, fonte_frota = ler_frota()
    html = html.replace('/*FROTA*/[]', json.dumps(frota, ensure_ascii=False, separators=(',', ':')))
    html = html.replace("/*FROTAFONTE*/''", json.dumps(fonte_frota))
    html = html.replace("/*QUANDO*/''", json.dumps(hoje.strftime('%d/%m/%Y %H:%M')))
    (AQUI / 'painel.html').write_text(html, encoding='utf-8')
    print(f'{len(dados)} clientes gravados em painel.html ({hoje:%d/%m/%Y %H:%M})')
    publicar(html)


if __name__ == '__main__':
    main()
