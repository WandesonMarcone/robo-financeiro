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
  ON CONFLICT(ticker) DO NOTHING``. O CNPJ vem do cadastro oficial
  quando o ticker é conhecido (CVM para ações, cadastro de FIIs para
  FIIs) ou do ticker irmão com a mesma raiz (Plano A); quando não é
  conhecido, fica NULL e é resolvido depois pelos syncs semanais. Depois
  de inserir, o ticker é vinculado à empresa (``services.empresas``):
  pelo CNPJ quando conhecido, pela raiz de 4 letras quando não
  (Plano B, provisório) — assim um ticker novo já herda os dados da
  empresa de um irmão que esteja no sistema.
* A linha da planilha (BD_Acoes/BD_FIIs) NÃO é criada neste run: o workflow
  do mercado amplo não tem credenciais do Google Sheets. Ela é criada pela
  reconciliação do garimpo seguinte (``services/reconciliacao_planilha.py``
  + scrapers): órfão em ``ativos`` ausente da aba entra na fila de novatas
  com prioridade sobre a descoberta, INDEPENDENTE do filtro de
  oportunidade (``eh_oportunidade_*`` é filtro de valor; quem aprovou o
  ativo foi o Radar), respeitando o teto de linhas novas por rodada e
  exigindo fechamento recente em ``mercado_cotacoes_eod`` — sem cotação
  (suspenso, ex.: BSLI3/BSLI4), a linha não é criada até voltar a
  negociar, e o ticker é listado como ``sem_cotacao`` no log da rodada.
  Ação órfã também exige identidade FCA confirmada, como a descoberta.

Latências honestas (o ativo entra no universo hoje, os documentos não):

* Ações: os fundamentos (LPA/VPA/lucro) são enfileirados na entrada e
  o script do mercado amplo dispara a coleta na hora; se o disparo
  falhar, a rodada diária de segurança do workflow de fundamentos
  (03:10 BRT) coleta os inéditos.
* FIIs: a varredura FNET das 08:30 da manhã seguinte já enfileira os
  documentos dele como PENDENTE (janela de 30 dias).
* Ações: os documentos (IPE/CVM) só começam a fluir depois que o sync
  semanal da CVM resolver o CNPJ e a próxima varredura IPE rodar — até
  ~1 semana no pior caso. Com o vínculo pela raiz (Plano B), os
  documentos da empresa já aparecem para o ticker novo assim que um
  irmão estiver no sistema, sem esperar o CNPJ.

O que este módulo NÃO faz:

* Não captura documentos imediatamente (a captura imediata via
  ``ColetorFnet(ticker=...)`` fica como evolução futura).
* Não escreve na planilha nem grava descritivos (nome, setor, categoria,
  valor de mercado): a tabela ``ativos`` não tem colunas descritivas e
  esses dados são gravados uma vez pelo garimpo, quando a reconciliação
  cria a linha da planilha a partir do Fundamentus/Yahoo (identidade FCA
  para ação; Tipo/Setor do FII pela precedência de classificação
  existente, sem chute).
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

from services.empresas import (
    FONTE_VINCULO_RADAR,
    resolver_cnpj_ticker,
    vincular_ticker_a_empresa,
)

logger = logging.getLogger(__name__)

# Teto de segurança diário, COMPARTILHADO entre Radar (02:00) e
# Oportunidades (intradiário): os dois caminhos adicionam pelo mesmo
# módulo e contam na mesma tabela, então um dia anômalo não enche o
# universo de uma vez nem de madrugada nem no meio do pregão. Os demais
# ficam adiados para o próximo dia (``adiados_por_limite``).
LIMITE_ADICOES_POR_RUN = 10
LIMITE_ADICOES_POR_DIA = 10

DDL_AUTO_ADICOES = """
CREATE TABLE IF NOT EXISTS auto_adicoes_ativos (
    ticker VARCHAR(20) PRIMARY KEY,
    origem VARCHAR(30) NOT NULL,
    referencia DATE NOT NULL,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


def _adicoes_na_referencia(sessao, referencia):
    """Quantas auto-adições já houve na data (Radar + Oportunidades)."""
    try:
        sessao.execute(text(DDL_AUTO_ADICOES))
        total = sessao.execute(text(
            "SELECT COUNT(*) FROM auto_adicoes_ativos"
            " WHERE referencia=:referencia"),
            {"referencia": referencia}).scalar()
        return int(total or 0)
    except Exception:
        try:
            sessao.rollback()
        except Exception:
            pass
        return 0


def _registrar_auto_adicao(sessao, ticker, origem, referencia):
    try:
        sessao.execute(text(DDL_AUTO_ADICOES))
        sessao.execute(text("""
            INSERT INTO auto_adicoes_ativos(ticker, origem, referencia)
            VALUES (:ticker, :origem, :referencia)
            ON CONFLICT(ticker) DO NOTHING
        """), {"ticker": ticker, "origem": origem, "referencia": referencia})
        sessao.commit()
    except Exception:
        logger.warning("não foi possível registrar auto-adição de %s",
                       ticker, exc_info=True)
        try:
            sessao.rollback()
        except Exception:
            pass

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
                f"- Adiados pelo teto diário de {LIMITE_ADICOES_POR_DIA}:"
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
    """Devolve o CNPJ do ticker (Plano A), ou ``None``.

    Ordem (``services.empresas.resolver_cnpj_ticker``): (a) o cadastro
    oficial (CVM para ações, cadastro de FIIs para FIIs); (b) o ticker
    irmão com a mesma raiz de 4 letras que já esteja no sistema. O CNPJ
    pode se repetir entre tickers da mesma empresa (ON e PN): desde a
    migração 0039 ele é único por EMPRESA, não por ticker, e é justamente
    essa repetição que vincula os irmãos à mesma empresa. Devolve ``None``
    quando o ticker não está em nenhuma das fontes — nesse caso o ativo
    entra com CNPJ NULL e é vinculado pela raiz (Plano B). Nunca levanta
    exceção: no pior caso o ativo entra sem CNPJ e o sync semanal
    preenche depois. O rollback em caso de falha protege a transação do
    chamador (no Postgres, uma consulta com erro aborta a transação
    corrente).
    """
    return resolver_cnpj_ticker(sessao, ticker, classe)


def adicionar_ativos_aprovados(sessao, qualificados, referencia, *,
                               limite=LIMITE_ADICOES_POR_DIA,
                               origem="RADAR"):
    """Insere em ``ativos`` os eventos aprovados que ainda não são acompanhados.

    ``qualificados`` são os eventos aprovados devolvidos por
    ``filtrar_por_oportunidade`` (dicts com ``ticker`` e ``classe``) —
    ou, no Oportunidades intradiário, as ações aprovadas na triagem de
    fundamentos do garimpo. Mesmo caminho, mesmos critérios, mesmo teto:
    ``limite`` é o teto DIÁRIO compartilhado entre Radar e
    Oportunidades (contado em ``auto_adicoes_ativos`` na ``referencia``).
    Retorna um dict com ``adicionados``, ``ja_acompanhados``,
    ``adiados_por_limite``, ``ignorados`` e ``falhas`` — cada lista com
    dicts ``{"ticker": ..., "classe": ...}`` (falhas trazem ``erro`` no
    lugar de ``classe``). Nunca levanta exceção.
    """
    resultado = {"adicionados": [], "ja_acompanhados": [],
                 "adiados_por_limite": [], "ignorados": [], "falhas": []}
    try:
        ja_adicionados_hoje = _adicoes_na_referencia(sessao, referencia)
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
            if ja_adicionados_hoje + adicionados >= limite:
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
            # Modelo por empresa: vincula o ticker à empresa pelo CNPJ
            # (Plano A) ou, sem CNPJ, pela raiz de 4 letras (Plano B).
            # Nunca levanta exceção e nunca bloqueia a adição: se o
            # vínculo falhar, o sync semanal resolve depois.
            vincular_ticker_a_empresa(sessao, ticker, cnpj=cnpj,
                                      fonte=FONTE_VINCULO_RADAR)
            # Ação nova ganha fundamentos sem esperar o trimestre:
            # registra na fila agora; o disparo da coleta é do chamador
            # (script do mercado amplo) e a rodada diária de segurança
            # recolhe se o disparo falhar. FII não entra nesta fila.
            if classe == "ACAO":
                from services.fila_fundamentos_acoes import (
                    enfileirar_fundamentos,
                )
                enfileirar_fundamentos(sessao, [ticker])
                sessao.commit()
            _registrar_auto_adicao(sessao, ticker, origem, referencia)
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

