"""Backfill manual: inclui TODOS os órfãos reconciliáveis de uma vez.

Uso normal (rodadas do garimpo) reconcilia 2 ações + 3 FIIs por rodada.
Este script é a execução manual única para fechar a fila inteira
(20 ações + RZTR11 em 16/12/2026) sem esperar ~10 rodadas — pelo MESMO
caminho do robô, não por escrita direta de linhas mínimas:

* chama ``rodar_garimpo_acoes``/``rodar_garimpo_fiis`` com
  ``somente_reconciliacao=True`` e teto elevado SÓ nesta execução
  (``--limite``, padrão 100/classe): identidade FCA nas ações,
  Tipo/Setor do FII pela precedência de classificação existente,
  indicadores só com dado válido, nenhuma linha existente tocada;
* NÃO envia Telegram (o digest é só lido para o relatório);
* reconciliada não conta no teto diário Radar+Oportunidades nem
  redispara fundamentos/informes (já está em ``ativos``).

Segurança operacional:

* sem ``--executar`` é dry-run: lê planilha + Neon e imprime o plano,
  sem escrever nada;
* com ``--executar``, o PRIMEIRO passo é o backup das abas BD_Acoes e
  BD_FIIs (valores E fórmulas, JSON fora da planilha). Se o backup
  falhar, nada é escrito;
* depois de escrever, relê as abas e valida contagens/presença;
  o resultado (linhas criadas, pendentes, sem_cotacao, sem_identidade)
  é gravado no próprio arquivo de backup;
* idempotente: órfão é definido por ausência na aba, então rodar de
  novo não duplica linha;
* rollback: ``--rollback <backup.json> --confirmar`` limpa somente as
  linhas registradas como criadas, conferindo o ticker de cada linha
  antes de limpar (linha que não bate não é tocada). Alternativa
  manual equivalente: apagar as linhas listadas no resultado — são
  linhas novas no fim das abas. O Neon não é tocado em nenhum sentido.

Execução em produção: workflow manual ``reconciliar-planilha.yml``
(workflow_dispatch, dry-run por padrão), que sobe backup+resultado
como artifact. Ver ``docs/reconciliacao_planilha.md``.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

import pytz

ABAS = {"ACAO": "BD_Acoes", "FII": "BD_FIIs"}
# Última coluna escrita por cada scraper (ações: AJ=CNPJ; FIIs: R=carimbo).
ULTIMA_COLUNA = {"BD_Acoes": "AJ", "BD_FIIs": "R"}
FUSO = pytz.timezone("America/Sao_Paulo")


def _tickers_da_aba(aba):
    tickers = []
    for row in aba.get_all_values()[1:]:
        if row and str(row[0]).strip():
            ticker = str(row[0]).strip().upper()
            if not ticker.replace(",", "").replace(".", "").isnumeric():
                tickers.append(ticker)
    return tickers


def exportar_backup(planilha, caminho):
    """Exporta valores+fórmulas das duas abas para JSON. Devolve o dict."""
    backup = {
        "gerado_em": datetime.now(FUSO).isoformat(),
        "abas": {},
    }
    for nome in ABAS.values():
        aba = planilha.worksheet(nome)
        valores = aba.get_all_values()
        formulas = aba.get_all_values(value_render_option="FORMULA")
        backup["abas"][nome] = {
            "valores": valores,
            "formulas": formulas,
            "linhas": len(valores),
            "tickers": _tickers_da_aba(aba),
        }
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(
        json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
    return backup


def plano_reconciliacao(planilha, buscar=None):
    """Plano somente-leitura: órfãos, sem_cotacao e contagens atuais."""
    if buscar is None:
        from services.reconciliacao_planilha import buscar_orfaos
        buscar = buscar_orfaos
    plano = {}
    for classe, nome_aba in ABAS.items():
        tickers = _tickers_da_aba(planilha.worksheet(nome_aba))
        consulta = buscar(classe, tickers)
        plano[classe] = {
            "aba": nome_aba,
            "presentes": len(tickers),
            "orfaos": consulta.get("orfaos") or [],
            "sem_cotacao": consulta.get("sem_cotacao") or [],
            "erro": consulta.get("erro"),
        }
    return plano


def _linhas_criadas(batch_updates):
    """Linhas novas a partir dos updates da coluna A (ticker criado).

    Aceita o range como o scraper gera (``A98``) e como o gspread o
    reescreve ao escrever (``'BD_Acoes'!A98``): na execução real de
    16/12/2026 o relatório saiu com ``criadas: []`` apesar das 19
    linhas criadas, porque ``batch_update`` mutou os ranges antes da
    leitura — e o rollback depende desta lista.
    """
    criadas = []
    for update in batch_updates or []:
        faixa = str(update.get("range") or "")
        casamento = re.fullmatch(r"(?:'[^']+'!|[^!]+!)?A(\d+)(?::[A-Z]+\d+)?",
                                 faixa)
        if casamento:
            valor = (update.get("values") or [[None]])[0][0]
            criadas.append({"ticker": str(valor).strip().upper(),
                            "linha": int(casamento.group(1))})
    return criadas


def executar_backfill(planilha, caminho_backup, limite=100, agora_dt=None,
                      rodar_acoes=None, rodar_fiis=None, buscar=None):
    """Backup → garimpo só-reconciliação → escrita → validação.

    Devolve o resultado (também gravado no arquivo de backup). Se o
    backup falhar, levanta antes de qualquer escrita.
    """
    if rodar_acoes is None:
        from modules.scraper_acoes import rodar_garimpo_acoes
        rodar_acoes = rodar_garimpo_acoes
    if rodar_fiis is None:
        from modules.scraper_fiis import rodar_garimpo_fiis
        rodar_fiis = rodar_garimpo_fiis
    agora_dt = agora_dt or datetime.now(FUSO)
    agora_sp = agora_dt.strftime("%d/%m %H:%M")

    plano = plano_reconciliacao(planilha, buscar=buscar)
    # Backup ANTES de qualquer escrita: sem backup, sem inclusão.
    backup = exportar_backup(planilha, caminho_backup)

    updates_fiis, digest_fiis, aba_fiis = rodar_fiis(
        planilha, agora_dt, agora_sp, FUSO,
        limite_novatos=limite, somente_reconciliacao=True)
    updates_acoes, digest_acoes, aba_acoes = rodar_acoes(
        planilha, agora_dt, agora_sp, FUSO,
        limite_novatas=limite, somente_reconciliacao=True)
    # Linhas criadas ANTES de escrever: o batch_update do gspread
    # reescreve os ranges dos updates (prefixo da aba), então ler
    # depois pode devolver lista vazia — foi o defeito de 16/12/2026.
    criadas_por_classe = {"ACAO": _linhas_criadas(updates_acoes),
                          "FII": _linhas_criadas(updates_fiis)}
    if updates_fiis:
        aba_fiis.batch_update(updates_fiis)
    if updates_acoes:
        aba_acoes.batch_update(updates_acoes)

    resultado = {"executado_em": datetime.now(FUSO).isoformat(),
                 "limite_por_classe": limite, "classes": {}}
    for classe, updates, digest in (
            ("ACAO", updates_acoes, digest_acoes),
            ("FII", updates_fiis, digest_fiis)):
        nome_aba = ABAS[classe]
        depois = _tickers_da_aba(planilha.worksheet(nome_aba))
        criadas = criadas_por_classe[classe]
        reconciliacao = (digest or {}).get("reconciliacao") or {}
        pendentes = [
            t for t in plano[classe]["orfaos"] if t not in depois
        ]
        resultado["classes"][classe] = {
            "aba": nome_aba,
            "antes": plano[classe]["presentes"],
            "depois": len(depois),
            "orfaos_antes": plano[classe]["orfaos"],
            "criadas": criadas,
            "pendentes": pendentes,
            "sem_cotacao": plano[classe]["sem_cotacao"],
            "sem_identidade": reconciliacao.get("sem_identidade") or [],
            "falhas": (digest or {}).get("falhas") or [],
            "erro_consulta": plano[classe]["erro"],
        }
    backup["resultado"] = resultado
    Path(caminho_backup).write_text(
        json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
    return resultado


def rollback(planilha, caminho_backup):
    """Limpa só as linhas criadas registradas no backup.

    Confere o ticker atual de cada linha antes de limpar: se a linha
    não contém mais o ticker criado (planilha mudou desde o backfill),
    ela é listada em ``ignoradas`` e NÃO é tocada.
    """
    backup = json.loads(Path(caminho_backup).read_text(encoding="utf-8"))
    resultado = backup.get("resultado") or {}
    relatorio = {"limpas": {}, "ignoradas": {}}
    for classe, dados in (resultado.get("classes") or {}).items():
        nome_aba = dados.get("aba") or ABAS.get(classe)
        aba = planilha.worksheet(nome_aba)
        valores = aba.get_all_values()
        faixas, limpas, ignoradas = [], [], []
        for criada in dados.get("criadas") or []:
            linha, ticker = criada["linha"], criada["ticker"]
            atual = ""
            if 1 <= linha <= len(valores) and valores[linha - 1]:
                atual = str(valores[linha - 1][0]).strip().upper()
            if atual == ticker:
                faixas.append(f"A{linha}:{ULTIMA_COLUNA[nome_aba]}{linha}")
                limpas.append(criada)
            else:
                ignoradas.append({**criada, "ticker_atual": atual or None})
        if faixas:
            aba.batch_clear(faixas)
        relatorio["limpas"][nome_aba] = limpas
        relatorio["ignoradas"][nome_aba] = ignoradas
    return relatorio


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executar", action="store_true",
                        help="escreve na planilha (sem isto, dry-run)")
    parser.add_argument("--limite", type=int, default=100,
                        help="teto de linhas novas por classe nesta execução")
    parser.add_argument("--backup", default=None,
                        help="caminho do JSON de backup/resultado")
    parser.add_argument("--rollback", default=None,
                        help="arquivo de backup para desfazer a inclusão")
    parser.add_argument("--confirmar", action="store_true",
                        help="confirma o rollback (obrigatório com --rollback)")
    args = parser.parse_args(argv)

    import config
    from modules.utils import conectar_gspread
    planilha = conectar_gspread().open_by_url(config.SPREADSHEET_URL)

    if args.rollback:
        if not args.confirmar:
            parser.error("--rollback exige --confirmar")
        print(json.dumps(rollback(planilha, args.rollback),
                         ensure_ascii=False, indent=2))
        return 0
    if not args.executar:
        print("DRY-RUN (nada será escrito). Plano de reconciliação:")
        print(json.dumps(plano_reconciliacao(planilha),
                         ensure_ascii=False, indent=2))
        return 0
    caminho = args.backup or (
        "backups/reconciliacao-"
        + datetime.now(FUSO).strftime("%Y%m%d-%H%M%S") + ".json")
    resultado = executar_backfill(planilha, caminho, limite=args.limite)
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    print(f"backup+resultado: {caminho}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
