"""Configuração persistida dos alertas de mercado por classe de ativo."""
from __future__ import annotations

import json
from datetime import datetime

from pipeline_dados.banco_dados import ConfiguracaoSistema

CHAVE_ALERTAS_MERCADO = "alertas_mercado_config_v1"
CLASSES_ALERTAS = ("ACAO", "FII", "ETF", "BDR")

CONFIGURACAO_PADRAO = {
    "ACAO": {"daily_up": 4.0, "daily_down": 4.0, "weekly": 8.0, "enabled": True},
    "FII": {"daily_up": 3.0, "daily_down": 3.0, "weekly": 6.0, "enabled": True},
    "ETF": {"daily_up": 3.0, "daily_down": 3.0, "weekly": 7.0, "enabled": True},
    "BDR": {"daily_up": 4.0, "daily_down": 4.0, "weekly": 10.0, "enabled": True},
    "global": {
        "extraordinary_multiplier": 2.0,
        "weekly_top_n": 2,
        "min_price": 1.0,
        "min_volume": 100000.0,
        "min_trades": 10,
        "admin_all_market": True,
        "users_holdings_only": True,
        "users_extraordinary": True,
    },
}


def _numero(valor, nome, minimo=0.1, maximo=100.0):
    try:
        numero = float(valor)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{nome} deve ser numérico.") from exc
    if not minimo <= numero <= maximo:
        raise ValueError(f"{nome} deve ficar entre {minimo:g} e {maximo:g}.")
    return round(numero, 4)


def _inteiro(valor, nome, minimo=1, maximo=50):
    try:
        numero = int(valor)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{nome} deve ser inteiro.") from exc
    if not minimo <= numero <= maximo:
        raise ValueError(f"{nome} deve ficar entre {minimo} e {maximo}.")
    return numero


def normalizar_configuracao(configuracao):
    entrada = configuracao or {}
    resultado = {}
    for classe in CLASSES_ALERTAS:
        bruto = entrada.get(classe, CONFIGURACAO_PADRAO[classe]) or {}
        resultado[classe] = {
            "daily_up": _numero(bruto.get("daily_up", CONFIGURACAO_PADRAO[classe]["daily_up"]), f"{classe}.daily_up"),
            "daily_down": _numero(bruto.get("daily_down", CONFIGURACAO_PADRAO[classe]["daily_down"]), f"{classe}.daily_down"),
            "weekly": _numero(bruto.get("weekly", CONFIGURACAO_PADRAO[classe]["weekly"]), f"{classe}.weekly"),
            "enabled": bool(bruto.get("enabled", CONFIGURACAO_PADRAO[classe]["enabled"])),
        }
    global_bruto = entrada.get("global", {}) or {}
    resultado["global"] = {
        "extraordinary_multiplier": _numero(global_bruto.get("extraordinary_multiplier", 2.0), "global.extraordinary_multiplier", 1.0, 5.0),
        "weekly_top_n": _inteiro(global_bruto.get("weekly_top_n", 2), "global.weekly_top_n", 1, 20),
        "min_price": _numero(global_bruto.get("min_price", 1), "global.min_price", 0.01, 1000000),
        "min_volume": _numero(global_bruto.get("min_volume", 100000), "global.min_volume", 0, 1000000000),
        "min_trades": _inteiro(global_bruto.get("min_trades", 10), "global.min_trades", 0, 1000000),
        "admin_all_market": bool(global_bruto.get("admin_all_market", True)),
        "users_holdings_only": bool(global_bruto.get("users_holdings_only", True)),
        "users_extraordinary": bool(global_bruto.get("users_extraordinary", True)),
    }
    return resultado


def obter_configuracao_alertas(session=None):
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_ALERTAS_MERCADO)
        if item is None:
            return normalizar_configuracao(CONFIGURACAO_PADRAO)
        try:
            return normalizar_configuracao(json.loads(item.valor or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            return normalizar_configuracao(CONFIGURACAO_PADRAO)
    finally:
        if propria:
            session.close()


def definir_configuracao_alertas(configuracao, session=None):
    normalizada = normalizar_configuracao(configuracao)
    propria = session is None
    if propria:
        from atualizador_documentos import SessionDB
        session = SessionDB()
    try:
        item = session.get(ConfiguracaoSistema, CHAVE_ALERTAS_MERCADO)
        valor = json.dumps(normalizada, ensure_ascii=False)
        if item is None:
            session.add(ConfiguracaoSistema(
                chave=CHAVE_ALERTAS_MERCADO,
                valor=valor,
                descricao="Limites e destinatários dos alertas de mercado por classe.",
            ))
        else:
            item.valor = valor
            item.atualizado_em = datetime.now()
        session.commit()
        return normalizada
    except Exception:
        session.rollback()
        raise
    finally:
        if propria:
            session.close()
