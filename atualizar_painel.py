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
    html = html.replace("/*QUANDO*/''", json.dumps(hoje.strftime('%d/%m/%Y %H:%M')))
    (AQUI / 'painel.html').write_text(html, encoding='utf-8')
    print(f'{len(dados)} clientes gravados em painel.html ({hoje:%d/%m/%Y %H:%M})')
    publicar(html)


if __name__ == '__main__':
    main()
