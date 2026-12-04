"""Cálculo puro de movimentos, independente da origem das cotações."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation


def variacao_percentual(preco_atual, preco_referencia):
    try:
        atual, anterior = Decimal(str(preco_atual)), Decimal(str(preco_referencia))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if atual <= 0 or anterior <= 0:
        return None
    return (atual / anterior - 1) * 100


def classificar_movimento(classe, periodo, preco_atual, preco_referencia, configuracao):
    """Retorna evento apenas para movimento que atingiu o limite configurado."""
    classe = str(classe).upper()
    if classe not in ("ACAO", "FII", "ETF", "BDR") or periodo not in ("diario", "semanal"):
        raise ValueError("classe ou período inválido")
    regra = configuracao[classe]
    if not regra["enabled"]:
        return None
    variacao = variacao_percentual(preco_atual, preco_referencia)
    if variacao is None:
        return None
    limite = Decimal(str(regra["weekly"] if periodo == "semanal" else
                         regra["daily_up"] if variacao >= 0 else regra["daily_down"]))
    if abs(variacao) < limite:
        return None
    extraordinario = abs(variacao) >= limite * Decimal(str(configuracao["global"]["extraordinary_multiplier"]))
    return {"classe": classe, "periodo": periodo, "direcao": "alta" if variacao > 0 else "queda",
            "variacao": float(round(variacao, 2)), "limite": float(limite),
            "extraordinario": extraordinario}


def chave_evento(ticker, classe, periodo, referencia, direcao):
    """Identidade estável para deduplicar nova execução do mesmo período."""
    if not isinstance(referencia, date):
        raise ValueError("referência deve ser uma data")
    inicio = referencia.toordinal() - referencia.weekday() if periodo == "semanal" else referencia.isoformat()
    return f"{str(ticker).upper()}:{str(classe).upper()}:{periodo}:{inicio}:{direcao}"


def destinatarios(evento, usuarios, admin_id, configuracao):
    """Seleciona destinatários, sem enviar dados a usuário sem carteira/favorito."""
    global_regra = configuracao["global"]
    ids = {str(admin_id)} if admin_id and global_regra["admin_all_market"] else set()
    ticker = str(evento["ticker"]).upper()
    for usuario in usuarios:
        if not usuario.get("alertas_ativos") or not usuario.get("chat_id"):
            continue
        possui = ticker in {str(t).upper() for t in usuario.get("tickers", [])}
        if possui or (evento.get("extraordinario") and global_regra["users_extraordinary"]):
            ids.add(str(usuario["chat_id"]))
    return sorted(ids)
