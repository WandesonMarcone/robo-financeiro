"""Atualiza o cadastro CVM no Neon e espelha o registro de fundos na planilha."""
from __future__ import annotations

import csv
import io
import re
import urllib.request
import zipfile

from sqlalchemy import text

URL = "https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip"


def _coluna(numero):
    resultado = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        resultado = chr(65 + resto) + resultado
    return resultado


def _baixar_zip(conteudo=None):
    if conteudo is None:
        with urllib.request.urlopen(URL, timeout=90) as resposta:
            conteudo = resposta.read()
    return conteudo


def _baixar_registro_fundo(conteudo=None):
    conteudo = _baixar_zip(conteudo)
    with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
        with pacote.open("registro_fundo.csv") as arquivo:
            leitor = csv.reader(io.TextIOWrapper(arquivo, encoding="latin1"), delimiter=";")
            return [linha for linha in leitor]


def _abrir_planilha():
    import config
    from modules.utils import conectar_gspread
    return conectar_gspread().open_by_url(config.SPREADSHEET_URL)


def _espelhar_aba_cvm(planilha, linhas):
    try:
        aba = planilha.worksheet("CVM_Registro_Fundo")
    except Exception as exc:
        if exc.__class__.__name__ != "WorksheetNotFound":
            raise
        aba = planilha.add_worksheet(title="CVM_Registro_Fundo", rows=max(1000, len(linhas) + 10), cols=len(linhas[0]))
    if aba.row_count < len(linhas):
        aba.resize(rows=len(linhas))
    if aba.col_count < len(linhas[0]):
        aba.resize(cols=len(linhas[0]))
    aba.clear()
    aba.update(linhas, f"A1:{_coluna(len(linhas[0]))}{len(linhas)}", value_input_option="RAW")
    try:
        aba.freeze(rows=1)
    except Exception:
        pass
    return len(linhas) - 1


def _cnpjs_neon(session_factory):
    with session_factory() as sessao:
        return dict(sessao.execute(text("SELECT ticker,cnpj FROM cadastro_cnpj_fiis")).all())


def _atualizar_cnpj_bd_fiis(planilha, cnpjs):
    aba = planilha.worksheet("BD_FIIs")
    matriz = aba.get_all_values()
    if not matriz:
        return 0
    cabecalho = list(matriz[0])
    indice = next((i for i, valor in enumerate(cabecalho) if str(valor).strip().upper() == "CNPJ"), None)
    if indice is None:
        indice = len(cabecalho)
        cabecalho.append("CNPJ")
    valores = [cabecalho]
    atualizados = 0
    for linha in matriz[1:]:
        linha = list(linha)
        if len(linha) <= indice:
            linha.extend([""] * (indice + 1 - len(linha)))
        ticker = str(linha[0] if linha else "").strip().upper()
        cnpj = cnpjs.get(ticker)
        if cnpj:
            linha[indice] = cnpj
            atualizados += 1
        valores.append(linha)
    if aba.row_count < len(valores):
        aba.resize(rows=len(valores))
    if aba.col_count < len(cabecalho):
        aba.resize(cols=len(cabecalho))
    aba.update(valores, f"A1:{_coluna(len(cabecalho))}{len(valores)}", value_input_option="RAW")
    return atualizados


def executar(session_factory=None, planilha=None, conteudo=None):
    if session_factory is None:
        from pipeline_dados.conexao import obter_session_factory
        session_factory = obter_session_factory()
    if planilha is None:
        planilha = _abrir_planilha()
    conteudo = _baixar_zip(conteudo)
    from services.cadastro_cnpj_fiis import sincronizar as sincronizar_cnpjs
    sincronizar_cnpjs(session_factory=session_factory, conteudo=conteudo)
    linhas = _baixar_registro_fundo(conteudo)
    espelhadas = _espelhar_aba_cvm(planilha, linhas)
    cnpjs = _cnpjs_neon(session_factory)
    bd_fiis = _atualizar_cnpj_bd_fiis(planilha, cnpjs)
    return {"registro_fundo_linhas": espelhadas, "bd_fiis_atualizados": bd_fiis}


if __name__ == "__main__":
    print(executar())
