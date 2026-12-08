"""Persistência e entrega administrativa de movimentos calculados no fechamento."""
from __future__ import annotations

import os
import urllib.parse
import urllib.request
from collections import defaultdict
from sqlalchemy import text
from services.alertas_movimento import calcular_alertas
from services.configuracoes_alertas import obter_configuracao_alertas


def selecionar_resumo_semanal(eventos, por_direcao=2):
    grupos = defaultdict(list)
    for evento in eventos:
        grupos[(evento["classe"], evento["direcao"])].append(evento)
    selecionados = []
    for classe in ("ACAO", "FII", "ETF", "BDR"):
        for direcao in ("queda", "alta"):
            itens = sorted(grupos[(classe, direcao)], key=lambda e: abs(e["variacao"]), reverse=True)
            selecionados.extend(itens[:por_direcao])
    return selecionados


def _moeda(valor):
    return f"{float(valor):,.2f}".replace(",", "#").replace(".", ",").replace("#", ".")


def mensagem_diaria(evento):
    simbolo = "📉" if evento["direcao"] == "queda" else "📈"
    titulo = "Queda" if evento["direcao"] == "queda" else "Alta"
    return (f"{simbolo} {titulo} relevante — {evento['classe']}\n\n"
            f"{evento['ticker']}  {evento['variacao']:+.2f}%\n"
            f"Pregão: {evento['referencia']}\n"
            f"De R$ {_moeda(evento['preco_anterior'])} para R$ {_moeda(evento['preco_atual'])}\n\n"
            "Nem tudo que cai é ouro. Confira os dados e os fatos recentes antes de decidir.")


def mensagem_semanal(eventos):
    linhas = ["📊 Mercado em foco — resumo semanal", "", "Movimentos que passaram pelos limites configurados:"]
    for classe in ("ACAO", "FII", "ETF", "BDR"):
        itens = [e for e in eventos if e["classe"] == classe]
        if itens:
            linhas += ["", {"ACAO":"Ações", "FII":"Fundos imobiliários", "ETF":"ETFs", "BDR":"BDRs"}[classe]]
            linhas += [f"{'📉' if e['direcao']=='queda' else '📈'} {e['ticker']}  {e['variacao']:+.2f}%" for e in itens]
    linhas += ["", "Nem tudo que cai é ouro. Use este resumo para escolher o que estudar com calma."]
    return "\n".join(linhas)


def _indicador(valor, percentual=False):
    if valor is None or valor == "":
        return "—"
    try:
        numero = float(valor)
        return f"{numero:.2f}%" if percentual else f"{numero:,.2f}".replace(",", "#").replace(".", ",").replace("#", ".")
    except (TypeError, ValueError):
        return str(valor)


def mensagem_mercado_amplo(eventos, periodo, referencia):
    titulo = "resumo semanal" if periodo == "semanal" else "pregão"
    linhas = [f"📊 Mercado em foco — {titulo}", f"Referência: {referencia:%d/%m/%Y}",
              "", "Ativos aprovados na triagem e que atingiram os limites configurados:"]
    rotulos = {
        "pl": "P/L", "pvp": "P/VP", "dy": "DY", "roe": "ROE",
        "liquidez": "Liquidez", "vacancia": "Vacância", "inadimplencia": "Inadimplência",
        "imoveis": "Imóveis", "segmento": "Segmento",
    }
    for classe, nome in (("ACAO", "Ações"), ("FII", "Fundos imobiliários"),
                         ("ETF", "ETFs"), ("BDR", "BDRs")):
        itens = [e for e in eventos if e["classe"] == classe]
        if itens:
            linhas.extend(["", nome])
            for evento in itens:
                indicador = evento.get("indicadores") or {}
                aprovados = evento.get("criterios_aprovados") or []
                # BDR (e ETF quando conhecido) mostra o nome da empresa:
                # "AAPL34 — Apple Inc.  +5,23%". Sem nome, só o ticker.
                nome_empresa = (evento.get("nome") or "").strip()
                rotulo = (f"{evento['ticker']} — {nome_empresa}"
                          if nome_empresa and nome_empresa.upper() != evento["ticker"].upper()
                          else evento["ticker"])
                linhas.append(f"{'📉' if evento['direcao'] == 'queda' else '📈'} "
                              f"{rotulo}  {evento['variacao']:+.2f}%")
                linhas.append("Critérios aprovados: " + (", ".join(aprovados) if aprovados else "—"))
                if classe in {"ETF", "BDR"}:
                    # Sem fundamentos: a variação já está no título.
                    continue
                chaves = (("pl", "pvp", "dy", "roe", "liquidez") if classe == "ACAO" else
                          ("pvp", "dy", "liquidez", "vacancia", "inadimplencia", "imoveis", "segmento"))
                linhas.append("Indicadores: " + " · ".join(
                    f"{rotulos[k]} {_indicador(indicador.get(k), k in {'dy', 'roe', 'vacancia', 'inadimplencia'})}"
                    for k in chaves))
    linhas += ["", "Nem tudo que cai é ouro. Confira os fatos antes de decidir."]
    return "\n".join(linhas)


def entregar_movimentos_amplos(sessao, eventos, destino, periodo, referencia, enviar):
    """Envia todos os elegíveis em lotes curtos, sem repetir os já confirmados."""
    pendentes = []
    for evento in eventos:
        status = sessao.execute(text("""SELECT status FROM entregas_alertas_movimento
            WHERE chave=:chave AND destinatario=:destino"""),
            {"chave": evento["chave"], "destino": str(destino)}).scalar()
        if status != "ENVIADA":
            pendentes.append(evento)
    enviados = 0
    lote = []
    for evento in pendentes:
        candidato = [*lote, evento]
        if lote and len(mensagem_mercado_amplo(candidato, periodo, referencia)) > 3500:
            if entregar(sessao, [e["chave"] for e in lote], destino,
                       mensagem_mercado_amplo(lote, periodo, referencia), enviar):
                enviados += len(lote)
            lote = [evento]
        else:
            lote = candidato
    if lote:
        mensagem = mensagem_mercado_amplo(lote, periodo, referencia)
        if len(mensagem) > 3500:
            raise ValueError("um alerta excede o limite de mensagem")
        if entregar(sessao, [e["chave"] for e in lote], destino, mensagem, enviar):
            enviados += len(lote)
    return enviados


def enviar_telegram(destino, mensagem):
    import config
    token = (
        os.environ.get("TELEGRAM_BOT_TOKEN")
        or getattr(config, "TELEGRAM_BOT_TOKEN", "")
        or ""
    ).strip()
    if not token or not destino:
        raise RuntimeError("Telegram administrativo não configurado")
    dados = urllib.parse.urlencode({"chat_id": destino, "text": mensagem}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=dados, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            if response.status != 200:
                raise RuntimeError(f"Telegram HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        descricao = ""
        try:
            corpo = exc.read().decode("utf-8", errors="ignore")
            descricao = str(json.loads(corpo).get("description") or "")
        except Exception:
            descricao = ""
        raise RuntimeError(
            f"Telegram HTTP {exc.code}{f': {descricao}' if descricao else ''}"
        ) from None


def registrar_eventos(sessao, eventos):
    for e in eventos:
        sessao.execute(text("""
          INSERT INTO alertas_movimento_mercado
          (chave,ticker,classe,periodo,direcao,data_referencia,data_anterior,
           preco_anterior,preco_atual,variacao_percentual,extraordinario,fonte)
          VALUES (:chave,:ticker,:classe,:periodo,:direcao,:referencia,:data_anterior,
                  :preco_anterior,:preco_atual,:variacao,:extraordinario,:fonte)
          ON CONFLICT (chave) DO NOTHING
        """), {**e, "fonte": e.get("fonte") or ("YAHOO_FINANCE" if e["classe"] in {"ETF","BDR"} else "EOD_SHEETS")})
    sessao.commit()


def entregar(sessao, chaves, destino, mensagem, enviar=enviar_telegram):
    """Marca entrega por chave e destino; reexecutar não envia eventos confirmados."""
    pendentes = []
    for chave in chaves:
        sessao.execute(text("""
          INSERT INTO entregas_alertas_movimento(chave,destinatario)
          VALUES (:chave,:destino) ON CONFLICT DO NOTHING
        """), {"chave":chave,"destino":str(destino)})
        status = sessao.execute(text("""
          SELECT status FROM entregas_alertas_movimento
          WHERE chave=:chave AND destinatario=:destino
        """), {"chave":chave,"destino":str(destino)}).scalar_one()
        if status != "ENVIADA":
            pendentes.append(chave)
    sessao.commit()
    if not pendentes:
        return False
    try:
        enviar(destino, mensagem)
    except Exception as exc:
        for chave in pendentes:
            sessao.execute(text("""
              UPDATE entregas_alertas_movimento SET status='FALHOU',tentativas=tentativas+1,
              ultimo_erro=:erro WHERE chave=:chave AND destinatario=:destino
            """), {"chave":chave,"destino":str(destino),"erro":type(exc).__name__})
        sessao.commit()
        raise
    for chave in pendentes:
        sessao.execute(text("""
          UPDATE entregas_alertas_movimento SET status='ENVIADA',tentativas=tentativas+1,
          enviado_em=NOW(),ultimo_erro=NULL WHERE chave=:chave AND destinatario=:destino
        """), {"chave":chave,"destino":str(destino)})
    sessao.commit()
    return True


def executar(periodo="diario", sessao=None, destino=None, enviar=enviar_telegram, classes=None):
    """Usa apenas o administrador até haver vínculo comprovado Supabase/Telegram."""
    if periodo not in {"diario", "semanal"}:
        raise ValueError("período inválido")
    propria = sessao is None
    if propria:
        from atualizador_documentos import SessionDB
        sessao = SessionDB()
    try:
        config = obter_configuracao_alertas(sessao)
        eventos = calcular_alertas(sessao, config, periodo, classes=classes)
        if periodo == "semanal":
            eventos = selecionar_resumo_semanal(eventos, config["global"]["weekly_top_n"])
        registrar_eventos(sessao, eventos)
        if not destino:
            from config import TELEGRAM_ADMIN_ID
            destino = os.environ.get("TELEGRAM_ADMIN_ID", "").strip() or TELEGRAM_ADMIN_ID
        if not destino or not config["global"]["admin_all_market"]:
            return {"eventos":len(eventos),"enviados":0}
        if periodo == "semanal":
            enviados = int(bool(eventos) and entregar(sessao,[e["chave"] for e in eventos],destino,mensagem_semanal(eventos),enviar))
        else:
            enviados = sum(bool(entregar(sessao,[e["chave"]],destino,mensagem_diaria(e),enviar)) for e in eventos)
        return {"eventos":len(eventos),"enviados":enviados}
    finally:
        if propria:
            sessao.close()
