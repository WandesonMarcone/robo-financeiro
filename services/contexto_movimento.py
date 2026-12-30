"""Contexto documental de movimentos intradiarios. Somente leitura.

A existencia de um documento e o seu conteudo sao evidencias separadas da
causa da oscilacao. Nao invoca IA, nao movimenta arquivos e nao modifica EOD.
"""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
import re
import unicodedata
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from services.datas_documentais import data_fonte

BRT = ZoneInfo("America/Sao_Paulo")
UTC = timezone.utc
MAX_DOCS = 3
MAX_CANDIDATOS = 25
MAX_PDF = 4 * 1024 * 1024
MAX_TEXTO = 16000
MAX_TRECHO = 420
MAX_PAGINAS_FNET = 3
MAX_JSON = 1024 * 1024
FNET_LISTA = "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
FNET_PUBLICO = "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento"
FNET_PDF = "https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento"
_TERMOS = re.compile(
    r"reduç|reduz|corte|rendiment|dividend|provent|distribui|suspend|"
    r"inadimpl|endivid|alavanc|liquidez|recupera[cç][aã]o judicial|"
    r"emiss[aã]o|diluiç|revis[aã]o de|guidance|alien[açc]|"
    r"aquisiç|rescis|vac[aâ]ncia|perda|preju[ií]zo|resultado|"
    r"descumpr|rebaixamento|ren[uú]ncia|default|amortiza",
    re.IGNORECASE,
)
_CHANGE = re.compile(
    r"reduç|reduz|corte|ajust|suspend|inadimpl|revis|diminui|"
    r"aument|contra|anterio|pass[aou]|preju[ií]zo|perd|rebaix",
    re.IGNORECASE,
)
_NUMERO = re.compile(r"R\s*\$\s*[\d.,]+|\d[\d.,]*\s*%|\d[\d.,]*\s+milh", re.I)


@dataclass
class DocumentoContexto:
    id_origem: str
    tipo: str
    publicado_em: str
    url_publica: str
    url_drive: str | None
    status_drive: str
    trecho: str
    origem_trecho: str
    status_evidencia: str


@dataclass
class ContextoMovimento:
    status: str
    ticker: str
    classe: str
    documentos: list[DocumentoContexto] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    busca_completa: bool = False

    def para_dict(self):
        return asdict(self)


@dataclass
class ConsultaOficial:
    documentos: list[dict] = field(default_factory=list)
    completa: bool = True
    avisos: list[str] = field(default_factory=list)


def _cnpj(valor):
    s = re.sub(r"\D", "", str(valor or ""))
    return s if len(s) == 14 and len(set(s)) > 1 else None


def _texto(valor, limite):
    # Texto de fonte externa e dado, nunca instrucao ou markup executado.
    return " ".join(str(valor or "")[:limite * 2].split())[:limite]


def _trecho_material(texto):
    bruto = _texto(texto, MAX_TEXTO)
    melhores = []
    for m in list(_TERMOS.finditer(bruto))[:120]:
        ini = max(0, m.start() - 100)
        fim = min(len(bruto), ini + MAX_TRECHO)
        if ini:
            espaco = bruto.find(" ", ini, min(ini + 35, m.start()))
            if espaco >= 0:
                ini = espaco + 1
        if fim < len(bruto):
            espaco = bruto.rfind(" ", max(ini, fim - 35), fim)
            if espaco > m.end():
                fim = espaco
        janela = bruto[ini:fim]
        score = (
            2 * len({x.group().lower() for x in _TERMOS.finditer(janela)})
            + 4 * len(_NUMERO.findall(janela))
            + 3 * len(_CHANGE.findall(janela))
        )
        melhores.append((score, -ini, janela))
    if melhores:
        score, _, melhor = max(melhores)
        # Uma palavra generica (por exemplo "resultado" no rodape) nao
        # basta para rotular o trecho como material.
        return melhor[:MAX_TRECHO], score >= 6
    return bruto[:MAX_TRECHO], False


def _tipo_prioridade(tipo):
    t = str(tipo or "").casefold()
    if "fato relevante" in t:
        return 0
    if any(k in t for k in ("comunicado ao mercado", "aviso", "provento", "rendimento")):
        return 1
    if any(k in t for k in ("emiss", "assemble", "resultado", "relat", "demonstra")):
        return 2
    if "informe" in t:
        return 3
    return None


def _instante_documento(valor, dia, observado, inicio):
    # Competencia/data_publicacao legada nao indica quando o mercado soube.
    # Sem hora da fonte, so dias anteriores sao inequivocamente anteriores.
    dia_real, instante = data_fonte(valor)
    if instante is not None:
        if inicio <= dia_real and instante <= observado:
            return instante.isoformat(), dia_real
        return None, None
    dt, _ = data_fonte(dia)
    dt = dia_real or dt
    if dt and inicio <= dt < observado.astimezone(BRT).date():
        return dt.isoformat(), dt
    return None, None


def _url_drive(url):
    try:
        p = urlsplit(str(url or ""))
        m = re.fullmatch(r"/file/d/([A-Za-z0-9_-]{8,200})(?:/.*)?", p.path)
        if p.scheme == "https" and p.netloc.lower() == "drive.google.com" and m:
            return m.group(1), f"https://drive.google.com/file/d/{m.group(1)}/view"
    except ValueError:
        pass
    return None, None


def _origem_publica(raw, classe):
    if classe == "FII":
        id_doc = str(raw.get("id_b3") or "").strip()
        if re.fullmatch(r"\d{1,15}", id_doc):
            return id_doc, f"{FNET_PUBLICO}?id={id_doc}", f"{FNET_PDF}?id={id_doc}"
    if classe == "ACAO":
        from services.rad_cvm import chave_ipe, DOWNLOAD
        for url in (raw.get("url_origem"), raw.get("url_pdf")):
            if not url:
                continue
            try:
                p = urlsplit(url)
                chave = chave_ipe(url) if p.scheme == "https" and p.netloc.lower() == "www.rad.cvm.gov.br" else None
            except (TypeError, ValueError):
                chave = None
            if chave:
                protocolo, seq, versao = chave
                ident = f"IPE:{protocolo}:{seq}:{versao}"
                link = (f"{DOWNLOAD}?Tela=ext&descTipo=IPE&CodigoInstituicao=1"
                        f"&numProtocolo={protocolo}&numSequencia={seq}&numVersao={versao}")
                return ident, link, link
    return None, None, None


def _sf(session_factory):
    if session_factory is not None:
        return session_factory
    from pipeline_dados.conexao import obter_session_factory
    return obter_session_factory()


def _indexados(ticker, classe, observado, inicio, session_factory):
    from sqlalchemy import text
    hoje = observado.astimezone(BRT).date()
    with _sf(session_factory)() as sessao:
        ativo = sessao.execute(text("""
            SELECT id, ticker, tipo, cnpj FROM ativos
             WHERE ticker=:ticker AND CAST(tipo AS TEXT)=:classe
        """), {"ticker": ticker, "classe": classe}).mappings().first()
        if not ativo:
            return None, [], True
        ativo = dict(ativo)
        ativo["cnpj"] = _cnpj(ativo.get("cnpj"))
        # Acoes de classes distintas ou antecessores FIIs podem representar
        # o mesmo emissor. Somente CNPJ inequivoco, jamais prefixo de ticker.
        linhas = sessao.execute(text("""
            SELECT d.id, d.ativo_id, d.id_b3, d.tipo_documento, d.data_entrega,
                   d.entregue_em, d.data_referencia, d.url_pdf, d.url_origem,
                   substr(d.texto_extraido, 1, 16000) AS texto_extraido,
                   substr(d.resumo_ia, 1, 1200) AS resumo_ia
              FROM documentos_qualitativos d JOIN ativos a ON a.id=d.ativo_id
             WHERE CAST(a.tipo AS TEXT)=:classe AND
                   (a.id=:id OR (:cnpj <> '' AND
                    replace(replace(replace(replace(a.cnpj,'.',''),'/',''),'-',''),' ','')=:cnpj))
               AND (d.data_entrega BETWEEN :inicio AND :hoje OR
                    d.entregue_em BETWEEN :inicio_hora AND :observado)
             ORDER BY d.data_entrega DESC NULLS LAST, d.entregue_em DESC NULLS LAST
             LIMIT 26
        """), {"classe": classe, "id": ativo["id"], "cnpj": ativo["cnpj"] or "",
                 "inicio": inicio, "hoje": hoje,
                 "inicio_hora": datetime.combine(inicio, datetime.min.time(), BRT).astimezone(UTC),
                 "observado": observado}).mappings().all()
        return ativo, [dict(x) for x in linhas[:MAX_CANDIDATOS]], len(linhas) <= MAX_CANDIDATOS


def _resposta_limitada(resposta, limite):
    resposta.raise_for_status()
    if 300 <= resposta.status_code < 400:
        raise ValueError("Redirecionamento nao permitido")
    tamanho = resposta.headers.get("Content-Length")
    if tamanho and tamanho.isdigit() and int(tamanho) > limite:
        raise ValueError("Resposta acima do limite")
    partes = bytearray()
    for bloco in resposta.iter_content(chunk_size=65536):
        if len(partes) + len(bloco) > limite:
            raise ValueError("Resposta acima do limite")
        partes.extend(bloco)
    return bytes(partes)


def _normalizar_nome(valor):
    return " ".join("".join(
        char for char in unicodedata.normalize("NFD", str(valor or ""))
        if unicodedata.category(char) != "Mn").upper().split())


def _nome_cadastrado_bate(nome, nomes):
    chave = _normalizar_nome(nome)
    return any(chave == n or chave.startswith(n + " ") for n in nomes if len(n) >= 8)


def _consulta_fnet(http, ticker, cnpj, observado, nomes=()):
    # Filtro CNPJ do endpoint publico validado em 30/12/2026:
    # 216 linhas gerais, 2 para 28548288000152 (TRXF11), documentos
    # 1423398/1424124. A resposta pode omitir o campo CNPJ; corroborar
    # identidade pelo ticker exato ou nome cadastrado, nunca so confiar
    # no filtro. Se o filtro for ignorado/falhar, consulta inconclusiva.
    if not cnpj:
        return ConsultaOficial(completa=False, avisos=["FNET: CNPJ do ativo nao confirmado; consulta nao realizada."])
    hoje = observado.astimezone(BRT).date()
    resultado = ConsultaOficial()
    identidade_inconclusiva = False
    for pagina in range(MAX_PAGINAS_FNET):
        inicio = pagina * 50
        params = {"d": "1", "s": str(inicio), "l": "50", "tipoFundo": "1",
                  "dataInicial": hoje.strftime("%d/%m/%Y"), "cnpjFundo": cnpj}
        with http.get(FNET_LISTA, params=params, timeout=(4, 10), stream=True,
                      allow_redirects=False,
                      headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}) as res:
            corpo = json.loads(_resposta_limitada(res, MAX_JSON))
        itens = corpo.get("data") if isinstance(corpo, dict) else None
        if not isinstance(itens, list) or len(itens) > 50:
            raise ValueError("Formato FNET inesperado")
        for item in itens:
            if not isinstance(item, dict):
                identidade_inconclusiva = True
                continue
            cnpj_fonte = _cnpj(item.get("cnpjFundo"))
            ticker_nome = set(re.findall(r"(?<![A-Z0-9])[A-Z]{4,6}11(?![A-Z0-9])",
                                         str(item.get("descricaoFundo") or "").upper()))
            if cnpj_fonte:
                if cnpj_fonte != cnpj:
                    identidade_inconclusiva = True
                    continue
            elif ticker_nome != {ticker} and not _nome_cadastrado_bate(item.get("descricaoFundo"), nomes):
                identidade_inconclusiva = True
                continue
            if ticker_nome and ticker_nome != {ticker}:
                identidade_inconclusiva = True
                continue
            situacao = str(item.get("situacaoDocumento") or "").upper().strip()
            if situacao and situacao not in ("A", "ATIVO", "ATIVA"):
                continue
            categoria = str(item.get("categoriaDocumento") or "")
            tipo = categoria if categoria.casefold() in ("fato relevante", "comunicado ao mercado") else (
                item.get("tipoDocumento") or categoria)
            resultado.documentos.append({
                "id_b3": str(item.get("id") or ""),
                "tipo_documento": tipo,
                "entregue_em": item.get("dataEntrega"),
                "data_referencia": item.get("dataReferencia"),
                "assunto": item.get("assunto") or item.get("assuntos"),
            })
        total = corpo.get("recordsFiltered")
        try:
            if total is not None:
                total = int(total)
        except (ValueError, TypeError):
            total = None
        if total is not None and (total < 0 or inicio + len(itens) > total):
            resultado.completa = False
            resultado.avisos.append("FNET: contagem de registros inconsistente.")
            break
        if total is not None and inicio + len(itens) == total:
            break
        if total is None and len(itens) < 50:
            resultado.completa = False
            resultado.avisos.append("FNET sem contagem confirmada da consulta do dia.")
            break
        if len(itens) != 50:
            resultado.completa = False
            resultado.avisos.append("FNET forneceu uma pagina incompleta.")
            break
    else:
        resultado.completa = False
        resultado.avisos.append("FNET: limite de tres paginas atingido; busca nao exaustiva.")
    if identidade_inconclusiva:
        resultado.completa = False
        resultado.avisos.append("FNET: parte dos emissores nao tem identidade verificavel.")
    return resultado


def _nomes_confirmados(ativo, session_factory):
    # Nome oficial do catalogo vinculado ao mesmo CNPJ; a isca manual
    # deve ser unica no mapa do robo (nunca usar nome solto da web).
    from sqlalchemy import text
    nomes = set()
    try:
        with _sf(session_factory)() as sessao:
            linhas = sessao.execute(text("""
                SELECT e.nome, e.nome_comercial, e.razao_social, e.cnpj
                  FROM empresas e JOIN empresa_ativos ea ON ea.empresa_id=e.id
                 WHERE ea.ativo_id=:id
            """), {"id": ativo["id"]}).all()
            for nome, comercial, razao, cnpj in linhas:
                if _cnpj(cnpj) == ativo.get("cnpj"):
                    nomes.update(_normalizar_nome(n) for n in (nome, comercial, razao) if n)
    except Exception:
        pass
    from config import MAPA_ISCAS_MASTER
    isca = _normalizar_nome(MAPA_ISCAS_MASTER.get(ativo["ticker"]))
    if isca and sum(_normalizar_nome(nome) == isca for nome in MAPA_ISCAS_MASTER.values()) == 1:
        nomes.add(isca)
    return tuple(n for n in nomes if len(n) >= 8)


def _consulta_oficial(ativo, classe, observado, inicio, session_factory):
    import requests
    ticker, cnpj = ativo["ticker"], ativo.get("cnpj")
    with requests.Session() as http:
        if classe == "FII":
            return _consulta_fnet(http, ticker, cnpj, observado, _nomes_confirmados(ativo, session_factory))
        from services.cadastro_cnpj_oficial import ler_cadastro
        from services.rad_cvm import consultar
        from pipeline_dados.coletor_docs_acoes import TIPOS_DESEJADOS
        with _sf(session_factory)() as sessao:
            cadastro = ler_cadastro(sessao)
        item = cadastro.get(ticker, {})
        codigo = str(item.get("codigo_cvm") or "").strip().lstrip("0")
        if not codigo.isdigit() or not cnpj or _cnpj(item.get("cnpj")) != cnpj:
            return ConsultaOficial(completa=False, avisos=["RAD/CVM: emissor sem codigo oficial confirmado."])
        dia = observado.astimezone(BRT).date()
        # RAD ja limita a quatro dias; usamos janela de ate tres.
        linhas = consultar(http, {codigo: cnpj}, TIPOS_DESEJADOS, inicio, dia)
        docs = [{"url_origem": l.get("link"), "tipo_documento": l.get("categoria"),
                 "entregue_em": l.get("entrega"), "data_referencia": l.get("referencia"),
                 "assunto": l.get("assunto")} for l in linhas if _cnpj(l.get("cnpj")) == cnpj]
        return ConsultaOficial(docs[:MAX_CANDIDATOS], len(docs) <= MAX_CANDIDATOS,
                               ["RAD/CVM: limite de candidatos atingido."] if len(docs) > MAX_CANDIDATOS else [])


def _drive_padrao():
    if not all(os.environ.get(chave) for chave in (
            "CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN", "DRIVE_ROOT_FOLDER_ID")):
        return None
    from modules.GoogleDriveManager import GoogleDriveManager
    return GoogleDriveManager()


def _drive_por_indice(drive, id_banco):
    # Busca um identificador interno exato, limitada a metadados. A
    # biblioteca verifica o parentesco com a pasta raiz antes de baixar.
    if not re.fullmatch(r"\d{1,15}", str(id_banco or "")):
        return None
    resposta = drive.service.files().list(
        q=f"trashed = false and mimeType = 'application/pdf' and appProperties has {{ key='documento' and value='{id_banco}' }}",
        fields="nextPageToken,incompleteSearch,files(id)",
        pageSize=5, supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute()
    if resposta.get("incompleteSearch") or resposta.get("nextPageToken"):
        raise ValueError("Busca Drive incompleta")
    itens = [x["id"] for x in resposta.get("files", [])
             if re.fullmatch(r"[A-Za-z0-9_-]{8,200}", str(x.get("id") or ""))
             and drive.arquivo_existe(x["id"]) is True]
    if len(itens) > 1:
        raise ValueError("Identidade Drive ambigua")
    return itens[0] if itens else None


def _drive_fnet_por_pasta(drive, ticker, raw):
    # Documento ainda nao indexado: pilha conhecida do robo, somente
    # caminho exato. Nao cria pastas nem pesquisa arquivos pessoais.
    id_doc = str(raw.get("id_b3") or "")
    ref, _ = data_fonte(raw.get("data_referencia"))
    if not ref or not re.fullmatch(r"\d{1,15}", id_doc):
        return None
    pasta = str(getattr(drive, "root_folder_id", "") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", pasta):
        raise ValueError("Pasta raiz do Drive nao configurada")
    ano, mes = drive._limpar_e_extrair_ano_mes(ref.strftime("%Y-%m"))
    for nome in ("Documentos", "Fundos Imobiliários", ticker, ano, mes):
        seguro = nome.replace("\\", "\\\\").replace("'", "\\'")
        r = drive.service.files().list(
            q=f"'{pasta}' in parents and trashed = false and mimeType = 'application/vnd.google-apps.folder' and name = '{seguro}'",
            fields="nextPageToken,incompleteSearch,files(id)", pageSize=3,
            supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        itens = r.get("files", [])
        if r.get("nextPageToken") or r.get("incompleteSearch") or len(itens) > 1:
            raise ValueError("Pasta Drive ambigua/incompleta")
        if not itens:
            return None
        pasta = str(itens[0].get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", pasta):
            raise ValueError("Pasta Drive invalida")
    r = drive.service.files().list(
        q=f"'{pasta}' in parents and trashed = false and mimeType = 'application/pdf'",
        fields="nextPageToken,incompleteSearch,files(id,name)", pageSize=100,
        supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
    if r.get("nextPageToken") or r.get("incompleteSearch"):
        raise ValueError("Lista Drive incompleta")
    itens = [x["id"] for x in r.get("files", [])
             if str(x.get("name") or "").endswith(f"_{id_doc}.pdf")
             and re.fullmatch(r"[A-Za-z0-9_-]{8,200}", str(x.get("id") or ""))]
    if len(itens) > 1:
        raise ValueError("Documento Drive ambiguo")
    return itens[0] if itens else None


def _extrair_pdf(dados):
    if not dados or len(dados) > MAX_PDF or not dados.lstrip().startswith(b"%PDF"):
        return ""
    # Sem OCR/custo/IA. PDFs de imagem ou acima do limite sao explicitamente
    # inconclusivos; nao se inventa conteudo.
    import fitz
    with fitz.open(stream=dados, filetype="pdf") as pdf:
        partes, total = [], 0
        for pagina in range(min(4, len(pdf))):
            txt = pdf.load_page(pagina).get_text("text")[:MAX_TEXTO - total]
            partes.append(txt)
            total += len(txt)
            if total >= MAX_TEXTO:
                break
    return "\n".join(partes)


def _ler_pdf_publico(url):
    import requests
    from services.pdf_publico import origem_permitida
    if not origem_permitida(url):
        return None
    with requests.get(url, timeout=(4, 12), stream=True, allow_redirects=False,
                      headers={"User-Agent": "Mozilla/5.0"}) as res:
        return _resposta_limitada(res, MAX_PDF)


def _ler_drive(raw, ticker, classe, drive, extrair):
    file_id, link = _url_drive(raw.get("url_pdf"))
    if drive is None:
        return None, "INCONCLUSIVO", ""
    try:
        if not file_id:
            if raw.get("id"):
                file_id = _drive_por_indice(drive, raw["id"])
            if not file_id and classe == "FII":
                file_id = _drive_fnet_por_pasta(drive, ticker, raw)
            if not file_id:
                return None, "NAO_LOCALIZADO_NA_BUSCA", ""
            link = f"https://drive.google.com/file/d/{file_id}/view"
        existe = drive.arquivo_existe(file_id)
        if existe is False:
            return None, "AUSENTE", ""
        if existe is not True:
            return None, "INCONCLUSIVO", ""
        # Antes de get_media, limite o tamanho pela metadata. O gerenciador
        # tambem confere a raiz e o maximo de bytes durante o download.
        meta = drive.service.files().get(fileId=file_id, fields="size,mimeType",
                                         supportsAllDrives=True).execute()
        tamanho = str(meta.get("size") or "")
        if meta.get("mimeType") != "application/pdf" or not tamanho.isdigit() or int(tamanho) > MAX_PDF:
            return link, "EXISTE_NAO_LIDO", ""
        try:
            dados = drive.baixar_arquivo(file_id, max_bytes=MAX_PDF)
            texto = extrair(dados)
            return link, "EXISTE_LIDO" if texto else "EXISTE_SEM_TEXTO", texto
        except Exception:
            return link, "EXISTE_NAO_LIDO", ""
    except Exception:
        return None, "INCONCLUSIVO", ""


def _candidatos(linhas, classe, observado, inicio):
    docs = {}
    avaliacoes = []
    for raw in linhas:
        tipo = _texto(raw.get("tipo_documento"), 100)
        prioridade = _tipo_prioridade(tipo)
        if prioridade is None:
            continue
        publicado, dia = _instante_documento(raw.get("entregue_em"), raw.get("data_entrega"),
                                           observado, inicio)
        ident, publico, pdf = _origem_publica(raw, classe)
        if not publicado or not ident:
            continue
        if ident in docs:
            continue
        docs[ident] = raw
        avaliacoes.append((prioridade, -dia.toordinal(), publicado, ident, publico, pdf, tipo, raw))
    # Recencia antes da materialidade; desempate pelo instante mais recente.
    avaliacoes.sort(key=lambda x: x[2], reverse=True)
    avaliacoes.sort(key=lambda x: (x[1], x[0]))
    return avaliacoes


def buscar_contexto_movimento(ticker, classe, observado_em, *, session_factory=None,
                             consulta_oficial=None, drive_manager=None, limite=3, dias=3,
                             extrair_pdf=None, ler_pdf_publico=None):
    """Busca contexto oficial ate o momento da cotacao, com limites pequenos.

    O gatilho/deduplicacao pertence ao radar; o chamador usa para_dict().
    Retorna ENCONTRADO quando ha documento elegivel, nao causa comprovada;
    SEM_DOCUMENTO_CONHECIDO somente se o escopo foi concluido, e
    INCONCLUSIVO se fonte inacessivel/identidade incompleta. Nenhum write.
    """
    ticker = str(ticker or "").strip().upper()
    classe = str(getattr(classe, "value", classe) or "").strip().upper()
    resultado = ContextoMovimento("INCONCLUSIVO", ticker, classe)
    resultado.avisos.append("Documentos contemporaneos podem contextualizar o movimento; nao comprovam causalidade isolada.")
    if (not isinstance(observado_em, datetime) or observado_em.tzinfo is None
            or observado_em.utcoffset() is None
            or not re.fullmatch(r"[A-Z0-9]{4,10}", ticker)
            or classe not in ("FII", "ACAO")):
        resultado.avisos.append("Classe, ticker ou instante invalido/sem suporte documental.")
        return resultado
    observado = observado_em.astimezone(UTC)
    hoje = observado.astimezone(BRT).date()
    inicio = hoje - timedelta(days=min(3, max(1, int(dias))) - 1)
    limite = min(MAX_DOCS, max(1, int(limite)))
    completa = True
    try:
        ativo, linhas, completa = _indexados(ticker, classe, observado, inicio, session_factory)
    except Exception:
        ativo, linhas, completa = None, [], False
        resultado.avisos.append("Indice documental (Neon) indisponivel.")
    if not ativo:
        resultado.avisos.append("Ativo sem identidade cadastrada verificavel; consulta interrompida.")
        return resultado
    if not completa:
        resultado.avisos.append("Indice documental limitado; busca nao exaustiva.")

    resultado.avisos.append(
        f"Escopo: indice local desde {inicio.isoformat()}; "
        + ("FNET oficial filtrado pelo CNPJ apenas no dia da cotacao." if classe == "FII"
           else "RAD/CVM oficial na mesma janela."))
    docs = _candidatos(linhas, classe, observado, inicio)
    # Um fato ja indexado nao exclui comunicado mais novo do mesmo dia.
    # Consultar a fonte oficial para cada movimento disparado; o radar
    # controla frequencia/deduplicacao. Nunca usar busca geral sem identidade.
    try:
        consultar = consulta_oficial or _consulta_oficial
        novos = consultar(ativo, classe, observado, inicio, session_factory)
        completa = completa and novos.completa
        resultado.avisos.extend(novos.avisos)
        indexados = {_origem_publica(raw, classe)[0]: raw for raw in linhas}
        enriquecidos = []
        for raw in novos.documentos[:MAX_CANDIDATOS]:
            ident = _origem_publica(raw, classe)[0]
            anterior = indexados.get(ident) if ident else None
            # O instante oficial corrige metadado local ausente e conserva
            # link/texto do Drive do MESMO protocolo, sem misturar emissores.
            unido = dict(anterior or {})
            unido.update({k: v for k, v in raw.items() if v is not None})
            enriquecidos.append(unido)
        docs = _candidatos(enriquecidos + linhas, classe, observado, inicio)
    except Exception:
        completa = False
        resultado.avisos.append("Consulta oficial indisponivel; nao se pode excluir documento novo.")
    ids_elegiveis = {x[3] for x in docs}
    for raw in linhas:
        ident, _, _ = _origem_publica(raw, classe)
        if not ident or ident in ids_elegiveis or _tipo_prioridade(raw.get("tipo_documento")) is None:
            continue
        dia, instante = data_fonte(raw.get("entregue_em"))
        dia = dia or data_fonte(raw.get("data_entrega"))[0]
        if dia == hoje and instante is None:
            completa = False
            resultado.avisos.append("Indice contem documento do dia sem horario oficial; nao associado a esta cotacao.")
            break
    resultado.busca_completa = completa
    if not docs:
        resultado.status = "SEM_DOCUMENTO_CONHECIDO" if completa else "INCONCLUSIVO"
        resultado.avisos.append("Nenhum documento material elegivel no escopo consultado; motivo nao identificado.")
        return resultado

    extrair = extrair_pdf or _extrair_pdf
    ler_publico = ler_pdf_publico or _ler_pdf_publico
    try:
        drive = drive_manager if drive_manager is not None else _drive_padrao()
    except Exception:
        drive = None
    if len(docs) > limite:
        resultado.avisos.append("Leitura de conteudo limitada aos documentos mais recentes/materiais.")
    for _, _, publicado, ident, publico, pdf, tipo, raw in docs[:limite]:
        link_drive, status_drive, texto = _ler_drive(raw, ticker, classe, drive, extrair)
        origem = "PDF_DRIVE" if texto else ""
        if not texto:
            texto = raw.get("texto_extraido") or ""
            origem = "TEXTO_INDEXADO" if texto else ""
        if not texto:
            try:
                texto = extrair(ler_publico(pdf))
                origem = "PDF_OFICIAL" if texto else ""
            except Exception:
                texto = ""
        if texto:
            trecho, material = _trecho_material(texto)
            evidencia = "TRECHO_MATERIAL" if material else "DOCUMENTO_SEM_TRECHO_MATERIAL"
        elif raw.get("resumo_ia"):
            trecho = _texto(raw["resumo_ia"], MAX_TRECHO)
            origem = "RESUMO_INDEXADO"
            evidencia = "RESUMO_PREEXISTENTE_NAO_VERIFICADO"
        else:
            trecho, origem = "", ""
            evidencia = "DOCUMENTO_SEM_TEXTO"
        resultado.documentos.append(DocumentoContexto(
            ident, tipo, publicado, publico, link_drive, status_drive, trecho, origem, evidencia))
    resultado.status = "ENCONTRADO"
    if not any(doc.status_evidencia == "TRECHO_MATERIAL" for doc in resultado.documentos):
        resultado.avisos.append("Documento localizado, mas sem trecho material legivel/verificado; motivo nao identificado.")
    return resultado
