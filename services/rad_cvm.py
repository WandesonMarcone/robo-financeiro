"""Consulta suplementar RAD. O IPE anual continua sendo a reconciliação."""
from datetime import timedelta
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, urlsplit

from services.datas_documentais import data_fonte

PORTAL = "https://www.rad.cvm.gov.br/ENETWeb/frmConsultaExternaCVM.aspx"
DOWNLOAD = "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx"


class Categorias(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lista = False
        self.valor = None
        self.todas = None
        self.interativo = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("id") == "hdnHabilitaCaptcha":
            self.interativo = attrs.get("value")
        if tag == "select":
            self.lista = attrs.get("id") == "cboCategorias"
        if self.lista and tag == "option":
            self.valor = attrs.get("value")

    def handle_data(self, texto):
        if self.lista and texto.strip().upper() == "TODAS":
            self.todas = self.valor

    def handle_endtag(self, tag):
        if tag == "select":
            self.lista = False
        if tag == "option":
            self.valor = None


def chave_ipe(url):
    partes = urlsplit(url)
    if partes.hostname != "www.rad.cvm.gov.br" or partes.path.lower() != "/enet/frmdownloaddocumento.aspx":
        return None
    q = {k.lower(): v[0] for k, v in parse_qs(partes.query).items()}
    if q.get('desctipo','').upper() != 'IPE':
        return None
    valores = [q.get(k, '') for k in ('numprotocolo', 'numsequencia', 'numversao')]
    if all(v.isdigit() for v in valores):
        return tuple(map(int, valores))
    return None


def _texto(raw):
    return unescape(re.sub(r"<[^>]*>", "", raw)).strip()


def _data(raw):
    return re.sub(r"<spanOrder>.*?</spanOrder>", "", raw, flags=re.I).strip()


def ler_rad(raw, emissores, tipos):
    if not isinstance(raw, str):
        raise ValueError("RAD sem campo dados")
    linhas = []
    for registro in raw.split("$&&*"):
        if not registro.strip():
            continue
        c = [v.strip() for v in registro.split("$&")]
        if len(c) < 12:
            raise ValueError("Layout RAD inesperado")
        codigo = re.sub(r"\D", "", _texto(c[0])).lstrip("0")
        categoria = _texto(c[2])
        if not codigo or codigo not in emissores or categoria not in tipos:
            continue
        if _texto(c[7]).casefold() not in ("ativo", "ativa"):
            continue
        entrega = _data(c[6])
        if data_fonte(entrega)[0] is None:
            raise ValueError("Entrega RAD inválida")
        match = re.search(r"OpenDownloadDocumentos\(([^)]*)\)", unescape(c[10]))
        if not match:
            raise ValueError("RAD não forneceu link IPE conhecido")
        params = [v.strip(" '") for v in match[1].split(",")]
        if len(params) != 4 or params[3].upper() != 'IPE':
            continue
        seq, _, protocolo, _ = params
        versao = _texto(c[8])
        if not all(v.isdigit() for v in (seq, protocolo, versao)):
            raise ValueError("Identificador RAD inválido")
        url = (f"{DOWNLOAD}?Tela=ext&descTipo=IPE&CodigoInstituicao=1"
               f"&numProtocolo={protocolo}&numSequencia={seq}&numVersao={versao}")
        linhas.append(dict(cnpj=emissores[codigo], link=url, data=entrega,
                           entrega=entrega, referencia=_data(c[5]), categoria=categoria,
                           assunto=_texto(c[4])))
    return linhas


def consultar(http, emissores, tipos, inicio, fim):
    if not emissores:
        raise ValueError("Cadastro CVM sem códigos válidos")
    pagina = http.get(PORTAL, timeout=15)
    pagina.raise_for_status()
    parser = Categorias()
    parser.feed(pagina.text)
    if parser.interativo != "N":
        raise ValueError("Consulta automática não disponível")
    valor = parser.todas
    if not valor or not re.fullmatch(r"-?\d+", valor):
        raise ValueError("RAD indisponível ou com layout novo")
    categoria = f"EST_{int(valor[4:])}" if valor.startswith("9000") else f"IPE_{int(valor)}_-1_-1"
    linhas = []
    dia = fim
    while dia >= max(inicio, fim - timedelta(days=3)):
        data = dia.strftime("%d/%m/%Y")
        corpo = dict(dataDe=data, dataAte=data, empresa="", setorAtividade="-1",
                     categoriaEmissor="-1", situacaoEmissor="-1", tipoParticipante="-1",
                     dataReferencia="", categoria=categoria, periodo="2", horaIni="00:00",
                     horaFim="23:59", palavraChave="", ultimaDtRef="false", tipoEmpresa="0",
                     token="", versaoCaptcha="")
        res = http.post(PORTAL + "/ListarDocumentos", json=corpo, timeout=25)
        res.raise_for_status()
        resposta = res.json()["d"]
        if (resposta.get("msgErro") or resposta.get("SolicitarCaptcha") == "S"
                or resposta.get("temErro") in (True, "S") or resposta.get("expirouSessao") in (True, "S")):
            raise ValueError("Consulta RAD não concluída")
        linhas.extend(ler_rad(resposta["dados"], emissores, tipos))
        dia -= timedelta(days=1)
    return linhas
