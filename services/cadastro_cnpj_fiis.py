"""Sincroniza CNPJs de FIIs a partir do cadastro oficial da CVM."""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import urllib.request
import zipfile

from sqlalchemy import text

from services.empresas import confirmar_empresa_por_cnpj
from modules.identidade_fiis import identidade_fii_verificada

URL_CADASTRO = "https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip"


def _normalizar(valor):
    texto = unicodedata.normalize("NFD", str(valor or "")).upper()
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return re.sub(r"[^A-Z0-9]+", " ", texto).strip()


def _cnpj(valor):
    digitos = re.sub(r"[^0-9]", "", str(valor or ""))
    return digitos if len(digitos) == 14 else None


def _ler_cadastro(conteudo):
    linhas = []
    with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
        for nome in ("registro_classe.csv", "registro_fundo.csv"):
            if nome not in pacote.namelist():
                continue
            with pacote.open(nome) as arquivo:
                leitor = csv.DictReader(io.TextIOWrapper(arquivo, encoding="latin1"), delimiter=";")
                for linha in leitor:
                    nome_fundo = linha.get("Denominacao_Social")
                    cnpj = _cnpj(linha.get("CNPJ_Classe") or linha.get("CNPJ_Fundo"))
                    tipo = str(linha.get("Tipo_Classe") or linha.get("Tipo_Fundo") or "").upper()
                    situacao = str(linha.get("Situacao") or "").upper()
                    if cnpj and "FII" in tipo and "CANCEL" not in situacao and nome_fundo:
                        linhas.append({"cnpj": cnpj, "nome": nome_fundo})
    return linhas


def sincronizar(session_factory=None, conteudo=None):
    if conteudo is None:
        with urllib.request.urlopen(URL_CADASTRO, timeout=60) as resposta:
            conteudo = resposta.read()
    linhas = _ler_cadastro(conteudo)
    if session_factory is None:
        from pipeline_dados.conexao import obter_session_factory
        session_factory = obter_session_factory()
    with session_factory() as sessao:
        sessao.execute(text("""
            CREATE TABLE IF NOT EXISTS cadastro_cnpj_fiis (
                ticker VARCHAR(20) PRIMARY KEY,
                cnpj VARCHAR(14) NOT NULL,
                nome_oficial TEXT,
                fonte TEXT NOT NULL,
                referencia_fonte TEXT,
                validado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """))
        tickers = [str(t).upper() for t in sessao.execute(text(
            "SELECT ticker FROM ativos WHERE tipo::text='FII'"
        )).scalars()]
        from config import MAPA_ISCAS_MASTER
        gravados, pendentes, ambiguos = [], [], []
        for ticker in tickers:
            identidade = identidade_fii_verificada(ticker)
            if identidade:
                _novo, _inicio, cnpj, nome, referencia = identidade
                linha = {"cnpj": cnpj, "nome": nome}
                fonte = "FNET_B3"
            else:
                isca = _normalizar(MAPA_ISCAS_MASTER.get(ticker) or ticker)
                candidatos = [linha for linha in linhas if isca and isca in _normalizar(linha["nome"])]
                cnpjs = {linha["cnpj"] for linha in candidatos}
                if len(cnpjs) != 1:
                    (ambiguos if len(cnpjs) > 1 else pendentes).append(ticker)
                    continue
                linha = next(linha for linha in candidatos if linha["cnpj"] in cnpjs)
                fonte, referencia = "CVM_FI_CAD", URL_CADASTRO
            sessao.execute(text("""
                INSERT INTO cadastro_cnpj_fiis(ticker,cnpj,nome_oficial,fonte,referencia_fonte)
                VALUES (:ticker,:cnpj,:nome,:fonte,:referencia)
                ON CONFLICT(ticker) DO UPDATE SET cnpj=EXCLUDED.cnpj,
                  nome_oficial=EXCLUDED.nome_oficial,fonte=EXCLUDED.fonte,
                  referencia_fonte=EXCLUDED.referencia_fonte,validado_em=NOW()
            """), {"ticker": ticker, "cnpj": linha["cnpj"], "nome": linha["nome"], "fonte": fonte, "referencia": referencia})
            # Modelo por empresa (migração 0039): o CNPJ é único por
            # EMPRESA, não por ticker — preenche TODOS os tickers do fundo
            # com o mesmo CNPJ e confirma o vínculo à empresa. A regra
            # antiga ("um ticker por CNPJ") foi revertida.
            resultado = sessao.execute(text("""
                UPDATE ativos SET cnpj=:cnpj
                WHERE ticker=:ticker AND (cnpj IS NULL OR cnpj LIKE 'PENDENTE-%')
            """), {"ticker": ticker, "cnpj": linha["cnpj"]})
            if resultado.rowcount:
                try:
                    confirmar_empresa_por_cnpj(
                        sessao, ticker, linha["cnpj"], commit=False)
                except Exception:
                    pass
            gravados.append(ticker)
        sessao.commit()
    return {"gravados": sorted(gravados), "pendentes": sorted(pendentes), "ambiguos": sorted(ambiguos)}
