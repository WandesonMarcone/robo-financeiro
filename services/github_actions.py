"""Disparo seguro de workflows do GitHub para operações administrativas."""

import os

import requests


def _disparar_workflow(nome, inputs, timeout=20):
    token = (os.environ.get("GITHUB_ACTIONS_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    repositorio = (os.environ.get("GITHUB_REPOSITORY") or "WandesonMarcone/robo-financeiro").strip()
    if not token:
        return False, "GITHUB_ACTIONS_TOKEN não configurado no Render."
    url = f"https://api.github.com/repos/{repositorio}/actions/workflows/{nome}/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resposta = requests.post(
            url, headers=headers, json={"ref": "main", "inputs": inputs}, timeout=timeout,
        )
    except requests.RequestException as exc:
        return False, f"Falha de rede ao enfileirar: {exc.__class__.__name__}."
    if resposta.status_code == 204:
        return True, "Workflow enfileirado no GitHub Actions."
    detalhe = (resposta.text or "").strip().replace("\n", " ")[:240]
    return False, f"GitHub recusou o disparo (HTTP {resposta.status_code}){': ' + detalhe if detalhe else '.'}"


def disparar_atualizacao_isolada(ticker, timeout=20):
    """Enfileira uma atualização de um único ativo no workflow cíclico.

    Retorna ``(True, mensagem)`` em sucesso. A credencial nunca é incluída em
    logs ou na mensagem devolvida ao usuário.
    """
    ticker = str(ticker or "").strip().upper()
    if not ticker:
        return False, "Ticker não informado."
    ok, mensagem = _disparar_workflow(
        "atualizacao-isolada.yml", {"ticker": ticker}, timeout=timeout,
    )
    return ok, "Busca isolada enfileirada no GitHub Actions." if ok else mensagem


def disparar_oportunidades_unificadas(timeout=20):
    """Enfileira a varredura completa de oportunidades em uma única operação.

    O workflow atualiza ações, FIIs, ETFs, BDRs, cripto, moedas, macro e
    Tesouro conforme as fontes disponíveis. A seleção de uma classe fica
    restrita ao cadastro de instrumentos e não ao disparo da varredura.
    """
    ok, mensagem = _disparar_workflow(
        "mercado-oportunidades.yml", {"modo": "oportunidades"}, timeout=timeout,
    )
    return ok, "Varredura completa de oportunidades enfileirada no GitHub Actions." if ok else mensagem


def disparar_fundamentos_valuation(ticker, anos=5, timeout=20):
    """Enfileira a coleta pesada, sem ocupar a instância web do Render."""
    ticker = str(ticker or "").strip().upper()
    if not ticker:
        return False, "Ticker não informado."
    try:
        anos = max(3, min(int(anos), 5))
    except (TypeError, ValueError):
        return False, "Período deve ser de 3, 4 ou 5 anos."
    ok, mensagem = _disparar_workflow(
        "fundamentos-valuation.yml", {"ticker": ticker, "anos": str(anos)}, timeout=timeout,
    )
    return ok, "Coleta de fundamentos enfileirada no GitHub Actions." if ok else mensagem


def disparar_fundamentos_novos(timeout=20):
    """Dispara a coleta de fundamentos só de inéditos e falhas vencidas.

    Usado quando uma ação nova entra no sistema (Radar, sincronização da
    planilha): a fila já registrou o ticker e esta rodada o coleta sem
    esperar o trimestre. Disparar duas vezes é inofensivo — o workflow
    tem concurrency próprio e a segunda rodada encontra a fila vazia e
    termina com sucesso. De dentro do próprio workflow de fundamentos
    não dispara: a rodada corrente já processa a fila.
    """
    if (os.environ.get("GITHUB_WORKFLOW") or "").strip() == "Fundamentos para valuation":
        return False, "Já dentro do workflow de fundamentos; sem novo disparo."
    ok, mensagem = _disparar_workflow(
        "fundamentos-valuation.yml", {"modo": "novos"}, timeout=timeout,
    )
    return ok, "Coleta de fundamentos (novos) enfileirada no GitHub Actions." if ok else mensagem


def disparar_informes_fiis(timeout=20):
    """Dispara a coleta de informes mensais de FIIs (dados financeiros).

    Usado quando um FII novo entra no sistema: sem isso, ele só ganharia
    dados financeiros na rodada mensal do dia 13. A coleta processa o
    arquivo inteiro da CVM com upsert idempotente, então disparar de
    novo é inofensivo.
    """
    ok, mensagem = _disparar_workflow(
        "coleta-informes-fiis.yml", {}, timeout=timeout,
    )
    return ok, "Coleta de informes de FIIs enfileirada no GitHub Actions." if ok else mensagem


def disparar_busca_documentos(classes, timeout=20):
    """Dispara a descoberta documental para as classes escolhidas no painel."""
    selecionadas = {str(item or "").strip().upper() for item in (classes or [])}
    if not selecionadas or not selecionadas.issubset({"ACAO", "FII"}):
        return False, "Selecione Ações, FIIs ou as duas classes."
    if selecionadas == {"ACAO", "FII"}:
        alvo = "ambos"
    elif selecionadas == {"ACAO"}:
        alvo = "acoes"
    else:
        alvo = "fiis"
    ok, mensagem = _disparar_workflow(
        "varredura-fnet-diaria.yml",
        {"modo": "descobrir", "classes": alvo},
        timeout=timeout,
    )
    return ok, "Busca de documentos enfileirada no GitHub Actions." if ok else mensagem
