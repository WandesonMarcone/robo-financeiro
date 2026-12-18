"""Parser do COTAHIST diário oficial da B3 (arquivo de largura fixa).

Uso inicial (PR 1): recuperação manual de pregão perdido pelo Radar e
conferência contra a carga da brapi. O arquivo diário
``COTAHIST_D{DDMMAAAA}.ZIP`` traz o mercado inteiro; aqui só entra o
mercado à vista (TPMERC=010) das classes do Radar.

Classe do papel, sem chute:
- primeiro o cadastro existente (universo da carga anterior), que já
  sabe quem é ACAO/FII/ETF/BDR;
- papel novo só entra quando o CODBDI é inequívoco (02/07/08 ação,
  12 FII, 34/35/36 BDR). CODBDI 14 mistura ETF com outros fundos
  (FIDC, FIAGRO...), então ETF novo sem cadastro fica de fora e é
  reportado em ``ignorados`` — nunca classificado por palpite.
- direitos, bônus, recibos e o índice (ESPECI ``IBO/``) ficam fora.

Preço: o arquivo cota por lote quando FATCOT > 1 (ex.: RAIZ55 com
FATCOT=100 cota R$ 13,90 o lote de 100). Gravamos o preço **por
unidade** (bruto/100/FATCOT), que é a escala da carga atual da brapi
(RAIZ55 R$ 0,144 em 15/12/2026) — misturar escalas geraria variação
falsa de ~100x no ranking. O FATCOT vai junto na cotação para
auditoria. Volume financeiro e nº de negócios são os reais do pregão
(a lista pública da brapi estima o volume e não traz negócios).

Termos da B3: o arquivo é de consulta informativa, com vedação de
coleta automatizada/redistribuição. Esta PR não automatiza download
nenhum: o arquivo é baixado uma vez, manualmente, e passado ao
importar. Automatizar (PR 2) é decisão separada, com esse risco dito.
"""
from __future__ import annotations

import io
import zipfile
from collections import Counter
from datetime import date
from decimal import Decimal

CLASSES = ("ACAO", "FII", "ETF", "BDR")
# CODBDI inequívoco para papel ainda fora do cadastro. 07/08 são ações
# em recuperação extrajudicial/judicial: continuam ações.
CODBDI_CLASSE = {
    "02": "ACAO", "07": "ACAO", "08": "ACAO",
    "12": "FII",
    "34": "BDR", "35": "BDR", "36": "BDR",
}
TAMANHO_REGISTRO = 245
LIMITE_BYTES = 25_000_000


def _inteiro(texto, campo, ticker):
    try:
        return int(texto)
    except ValueError as exc:
        raise ValueError(f"{campo} inválido no COTAHIST: {ticker}") from exc


def _preco(texto, fatcot, campo, ticker):
    """Preço por unidade: centavos do lote / 100 / FATCOT, decimal exato."""
    bruto = _inteiro(texto, campo, ticker)
    if bruto < 0:
        raise ValueError(f"{campo} negativo no COTAHIST: {ticker}")
    return Decimal(bruto) / Decimal(100) / Decimal(fatcot)


def _texto_do_arquivo(conteudo):
    """Aceita o ZIP diário ou o TXT já extraído; devolve o texto Latin-1."""
    if len(conteudo) > LIMITE_BYTES:
        raise ValueError("arquivo COTAHIST acima do limite de 25 MB")
    if conteudo[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
            nomes = [n for n in pacote.namelist()
                     if n.upper().endswith(".TXT")]
            if len(nomes) != 1:
                raise ValueError(
                    f"ZIP COTAHIST com {len(nomes)} arquivos TXT; esperado 1")
            conteudo = pacote.read(nomes[0])
            if len(conteudo) > LIMITE_BYTES:
                raise ValueError("arquivo COTAHIST acima do limite de 25 MB")
    return conteudo.decode("latin-1")


def ler_cotahist(conteudo, referencia, cadastro=None):
    """Lê o COTAHIST de ``referencia`` e devolve (ativos, cotações, ignorados).

    ``cadastro``: dict ticker -> classe do universo já conhecido (carga
    anterior). Falha fechado: header/trailer, contagem de registros,
    tamanho de linha, data do pregão e duplicidade são conferidos
    antes de qualquer cotação ser aceita.
    """
    cadastro = cadastro or {}
    linhas = _texto_do_arquivo(conteudo).splitlines()
    if len(linhas) < 3:
        raise ValueError("COTAHIST truncado: sem header, cotações e trailer")
    for linha in linhas:
        if len(linha) != TAMANHO_REGISTRO:
            raise ValueError(
                f"registro COTAHIST com {len(linha)} bytes; "
                f"esperado {TAMANHO_REGISTRO}")
    header, trailer = linhas[0], linhas[-1]
    if header[:2] != "00" or trailer[:2] != "99":
        raise ValueError("COTAHIST sem header/trailer válidos")
    total_trailer = _inteiro(trailer[31:42], "total de registros", "-")
    # O layout diz que o total inclui header e trailer, mas o arquivo
    # real de 16/12/2026 traz só os registros 01 (15.343 de 15.345
    # linhas). Aceita as duas contagens; truncamento continua fatal.
    if total_trailer not in (len(linhas), len(linhas) - 2):
        raise ValueError(
            f"COTAHIST truncado: trailer diz {total_trailer} registros, "
            f"arquivo tem {len(linhas)} linhas")
    data_esperada = referencia.strftime("%Y%m%d")

    ativos, cotacoes, vistos = set(), [], set()
    ignorados = Counter()
    for linha in linhas[1:-1]:
        if linha[:2] != "01":
            raise ValueError("registro COTAHIST desconhecido no miolo")
        if linha[2:10] != data_esperada:
            raise ValueError(
                f"pregão do COTAHIST é {linha[2:10]}, não {data_esperada}")
        if linha[24:27] != "010":  # só mercado à vista
            ignorados["fora_do_mercado_a_vista"] += 1
            continue
        ticker = linha[12:24].strip().upper()
        codbdi = linha[10:12]
        especi = linha[39:49].strip()
        if not ticker or not ticker.isalnum() or len(ticker) > 20:
            raise ValueError(f"ticker inválido no COTAHIST: {ticker!r}")
        if especi.startswith("IBO"):
            ignorados["indice"] += 1
            continue
        classe = cadastro.get(ticker) or CODBDI_CLASSE.get(codbdi)
        if classe not in CLASSES:
            # CODBDI ambíguo (14 sem cadastro = ETF ou outro fundo) ou
            # fora do Radar (direitos, bônus, recibos): fora, reportado.
            ignorados[f"codbdi_{codbdi}_sem_cadastro"] += 1
            continue
        chave = (classe, ticker)
        if chave in vistos:
            raise ValueError(f"instrumento duplicado no COTAHIST: {classe}/{ticker}")
        vistos.add(chave)
        fatcot = _inteiro(linha[210:217], "FATCOT", ticker)
        if fatcot < 1:
            raise ValueError(f"FATCOT inválido no COTAHIST: {ticker}")
        fechamento = _preco(linha[108:121], fatcot, "PREULT", ticker)
        if fechamento <= 0:
            ignorados["sem_fechamento"] += 1
            continue
        negocios = _inteiro(linha[147:152], "TOTNEG", ticker)
        volume = Decimal(_inteiro(linha[170:188], "VOLTOT", ticker)) / Decimal(100)
        if negocios < 0 or volume < 0:
            raise ValueError(f"negócios/volume inválidos no COTAHIST: {ticker}")
        ativos.add(chave)
        cotacoes.append({
            "classe": classe, "ticker": ticker, "data": referencia,
            "preco": fechamento,
            "abertura": _preco(linha[56:69], fatcot, "PREABE", ticker),
            "maxima": _preco(linha[69:82], fatcot, "PREMAX", ticker),
            "minima": _preco(linha[82:95], fatcot, "PREMIN", ticker),
            "volume": volume, "negocios": negocios,
            "quantidade": _inteiro(linha[152:170], "QUATOT", ticker),
            "fatcot": fatcot, "codbdi": codbdi,
            "nome": linha[27:39].strip() or ticker,
            "especi": especi,
        })
    if not ativos:
        raise ValueError("COTAHIST sem instrumentos das classes do Radar")
    return ativos, cotacoes, dict(ignorados)
