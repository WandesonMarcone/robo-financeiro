"""Adiciona ao universo acompanhado os ativos aprovados pelo Radar de Movimentos.

O Radar aprova eventos de movimento (ver ``services/mercado_amplo.py`` e
``services/qualidade_mercado_amplo.py``), mas aprovar não é acompanhar: um
ativo novo só entra no universo quando existe uma linha para ele em
``ativos``. Este módulo faz essa ponte, somente no Neon e somente no
ranking diário (o hook em ``scripts/mercado_amplo_eod.py`` decide quando
chamar).

Caminho de cadastro reutilizado (nada de novo aqui):

* A inserção é a mesma de ``services/universo_acoes.py``:
  ``INSERT INTO ativos(ticker, cnpj, tipo) VALUES (:ticker, :cnpj, :tipo)
  ON CONFLICT(ticker) DO NOTHING``. O CNPJ já vem do cadastro oficial
  quando o ticker é conhecido (CVM para ações, cadastro de FIIs para
  FIIs); quando não é conhecido, fica NULL e é resolvido depois pelos
  syncs semanais; o coletor FNET associa documentos de FII por ticker,
  sem CNPJ.
* A linha da planilha (BD_Acoes/BD_Fiis) NÃO é criada neste run: o workflow
  do mercado amplo não tem credenciais do Google Sheets. Ela é criada pela
  noturna seguinte, pelos scrapers existentes, que adicionam sozinhos os
  tickers que passam em ``eh_oportunidade_acao`` / ``eh_oportunidade_fii``
  — um ativo aprovado pelo Radar passa por construção.

Latências honestas (o ativo entra no universo hoje, os documentos não):

* FIIs: a varredura FNET das 08:30 da manhã seguinte já enfileira os
  documentos dele como PENDENTE (janela de 30 dias).
* Ações: os documentos (IPE/CVM) só começam a fluir depois que o sync
  semanal da CVM resolver o CNPJ e a próxima varredura IPE rodar — até
  ~1 semana no pior caso.

O que este módulo NÃO faz:

* Não captura documentos imediatamente (a captura imediata via
  ``ColetorFnet(ticker=...)`` fica como evolução futura).
* Não escreve na planilha nem grava descritivos (nome, setor, categoria,
  valor de mercado): a tabela ``ativos`` não tem colunas descritivas e
  esses dados são gravados uma vez pela noturna, quando ela cria a linha
  da planilha a partir do Fundamentus/Yahoo.
* Não toca em ETF/BDR: na main o Radar só gera eventos ACAO/FII. Eventos
  de outras classes são ignorados defensivamente — a PR #142 (Radar
  unificado) os encaminhará via ``registrar_instrumento``.

Guardrails: teto de 10 adições por run (o restante fica adiado para o
próximo ranking diário), um commit por ativo (falha num ativo não impede
os demais), idempotência (ticker já em ``ativos`` não é duplicado) e
nunca levanta exceção para fora da função — o pior caso é o ativo não
entrar no universo neste run.
"""
from __future__ import annotations

import json
import logging
import os

from sqlalchemy import text

logger = logging.getLogger(__name__)

# Teto de segurança por run: o Radar aprova poucos ativos por dia, mas um
# dia anômalo não pode encher o universo de uma vez. Os demais ficam
# adiados para o próximo ranking diário (``adiados_por_limite``).
LIMITE_ADICOES_POR_RUN = 10

# Classes que este módulo sabe cadastrar em ``ativos``. Na main o Radar só
# gera eventos ACAO/FII; ETF/BDR são ignorados aqui e encaminhados pela
# PR #142 (Radar unificado) via ``registrar_instrumento``.
CLASSES_ACOMPANHADAS = ("ACAO", "FII")


def _resumo_github(resultado, referencia):
    """Anexa um bloco curto ao GITHUB_STEP_SUMMARY quando a variável existe.

    Mesmo padrão de ``registrar_divergencia`` em
    ``services/extracao_gerencial_fiis.py``: só há resumo em run de GitHub
    Actions, e falhar aqui nunca derruba o chamador.
    """
    resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if not resumo:
        return
    try:
        with open(resumo, "a", encoding="utf-8") as arquivo:
            arquivo.write("### Radar — ativos adicionados ao universo\n\n")
            arquivo.write(
                f"- Referência: `{referencia}`\n"
                f"- Adicionados: {len(resultado['adicionados'])}"
                f" ({', '.join(t['ticker'] for t in resultado['adicionados']) or '—'})\n"
                f"- Já acompanhados: {len(resultado['ja_acompanhados'])}\n"
                f"- Adiados pelo teto de {LIMITE_ADICOES_POR_RUN}/run:"
                f" {len(resultado['adiados_por_limite'])}\n"
                f"- Ignorados: {len(resultado['ignorados'])}\n"
                f"- Falhas: {len(resultado['falhas'])}\n"
            )
    except Exception:
        logger.warning(
            "Não foi possível escrever GITHUB_STEP_SUMMARY para o Radar",
            exc_info=True,
        )


def _cnpj_do_cadastro(sessao, ticker, classe):
    """Devolve o CNPJ do cadastro oficial para o ticker, ou ``None``.

    O cadastro é a fonte oficial (CVM): ações em ``cadastro_cnpj_acoes``,
    FIIs em ``cadastro_cnpj_fiis``. Devolve ``None`` quando o ticker não
    está no cadastro, quando o CNPJ já está em outro ativo (a coluna é
    única no legado e ON/PN compartilham o CNPJ) ou quando o cadastro
    ainda não existe (instalação nova, testes sem o cadastro). Nunca
    levanta exceção: no pior caso o ativo entra com CNPJ NULL e o sync
    semanal preenche depois. O rollback em caso de falha protege a
    transação do chamador (no Postgres, uma consulta com erro aborta
    a transação corrente).
    """
    tabela = ("cadastro_cnpj_fiis" if classe == "FII"
              else "cadastro_cnpj_acoes")
    try:
        linha = sessao.execute(
            text(f"SELECT cnpj FROM {tabela} WHERE ticker=:ticker"),
            {"ticker": ticker}).first()
    except Exception:
        try:
            sessao.rollback()
        except Exception:
            pass
        return None
    if not linha:
        return None
    cnpj = "".join(c for c in str(linha[0] or "") if c.isdigit())
    if len(cnpj) != 14:
        return None
    try:
        ocupado = sessao.execute(
            text("SELECT 1 FROM ativos WHERE cnpj=:cnpj AND ticker<>:ticker"),
            {"cnpj": cnpj, "ticker": ticker}).scalar()
    except Exception:
        try:
            sessao.rollback()
        except Exception:
            pass
        return None
    return None if ocupado else cnpj


def adicionar_ativos_aprovados(sessao, qualificados, referencia, *,
                               limite=LIMITE_ADICOES_POR_RUN):
    """Insere em ``ativos`` os eventos aprovados que ainda não são acompanhados.

    ``qualificados`` são os eventos aprovados devolvidos por
    ``filtrar_por_oportunidade`` (dicts com ``ticker`` e ``classe``).
    Retorna um dict com ``adicionados``, ``ja_acompanhados``,
    ``adiados_por_limite``, ``ignorados`` e ``falhas`` — cada lista com
    dicts ``{"ticker": ..., "classe": ...}`` (falhas trazem ``erro`` no
    lugar de ``classe``). Nunca levanta exceção.
    """
    resultado = {"adicionados": [], "ja_acompanhados": [],
                 "adiados_por_limite": [], "ignorados": [], "falhas": []}
    try:
        adicionados = 0
        for evento in qualificados or []:
            ticker = str(evento.get("ticker") or "").strip().upper()
            classe = str(evento.get("classe") or "").strip().upper()
            if classe not in CLASSES_ACOMPANHADAS or not ticker:
                # ETF/BDR (e qualquer classe futura) não têm cadastro neste
                # módulo: a PR #142 os encaminha via registrar_instrumento.
                resultado["ignorados"].append({"ticker": ticker or None,
                                              "classe": classe or None})
                continue
            try:
                existe = sessao.execute(
                    text("SELECT 1 FROM ativos WHERE ticker=:ticker"),
                    {"ticker": ticker}).scalar()
            except Exception as exc:
                sessao.rollback()
                resultado["falhas"].append({"ticker": ticker, "erro": str(exc)})
                continue
            if existe:
                resultado["ja_acompanhados"].append({"ticker": ticker,
                                                     "classe": classe})
                continue
            if adicionados >= limite:
                resultado["adiados_por_limite"].append({"ticker": ticker,
                                                        "classe": classe})
                continue
            cnpj = _cnpj_do_cadastro(sessao, ticker, classe)
            try:
                sessao.execute(
                    text("INSERT INTO ativos(ticker,cnpj,tipo)"
                         " VALUES (:ticker, :cnpj, :tipo)"
                         " ON CONFLICT(ticker) DO NOTHING"),
                    {"ticker": ticker, "cnpj": cnpj, "tipo": classe})
                sessao.commit()
            except Exception as exc:
                sessao.rollback()
                resultado["falhas"].append({"ticker": ticker, "erro": str(exc)})
                continue
            adicionados += 1
            resultado["adicionados"].append({"ticker": ticker, "classe": classe})
    except Exception as exc:  # pragma: no cover - defesa final
        logger.warning("adicionar_ativos_aprovados interrompido: %s", exc,
                       exc_info=True)
    referencia_texto = (referencia.isoformat() if hasattr(referencia, "isoformat")
                        else str(referencia))
    resumo = {"radar_adicionar_ativos": {
        "referencia": referencia_texto,
        "adicionados": [t["ticker"] for t in resultado["adicionados"]],
        "ja_acompanhados": len(resultado["ja_acompanhados"]),
        "adiados_por_limite": [t["ticker"] for t in resultado["adiados_por_limite"]],
        "ignorados": len(resultado["ignorados"]),
        "falhas": resultado["falhas"]}}
    try:
        print(json.dumps(resumo, ensure_ascii=False))
        _resumo_github(resultado, referencia_texto)
    except Exception:
        logger.warning("Não foi possível registrar o resumo da adição",
                       exc_info=True)
    return resultado

