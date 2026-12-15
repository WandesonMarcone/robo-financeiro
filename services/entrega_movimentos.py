"""Persistência e entrega administrativa de movimentos calculados no fechamento."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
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


# Janela em que uma entrega reivindicada (ENVIANDO) é considerada em
# andamento. O envio em si tem timeout de 15s; 15 minutos cobre com folga
# uma execução concorrente ou recém-interrompida sem travar a revisão.
JANELA_REIVINDICACAO = timedelta(minutes=15)
STATUS_BLOQUEADOS = {"ENVIANDO", "INCERTA"}


def _garantir_coluna_reivindicacao(sessao):
    """Cria reivindicado_em se a migration 0041 ainda não foi aplicada.

    Sem isso, código novo sobre banco antigo quebraria a entrega inteira.
    DDL idempotente, no mesmo espírito das tabelas criadas no código.
    """
    bind = getattr(sessao, "bind", None)
    dialeto = bind.dialect.name if bind is not None else ""
    if dialeto == "postgresql":
        sessao.execute(text(
            "ALTER TABLE entregas_alertas_movimento "
            "ADD COLUMN IF NOT EXISTS reivindicado_em TIMESTAMPTZ"))
    elif dialeto == "sqlite":
        colunas = [linha[1] for linha in sessao.execute(
            text("PRAGMA table_info(entregas_alertas_movimento)"))]
        if colunas and "reivindicado_em" not in colunas:
            sessao.execute(text(
                "ALTER TABLE entregas_alertas_movimento "
                "ADD COLUMN reivindicado_em TIMESTAMP"))


def _como_datetime(valor):
    if valor is None or isinstance(valor, datetime):
        resultado = valor
    else:
        try:
            resultado = datetime.fromisoformat(str(valor))
        except ValueError:
            return None
    if resultado is not None and resultado.tzinfo is None:
        resultado = resultado.replace(tzinfo=timezone.utc)
    return resultado


def _status_normalizado(sessao, chave, destino, agora):
    """Status da entrega; ENVIANDO vencido vira INCERTA (nunca reenviado).

    ENVIANDO vencido significa: uma execução reivindicou a entrega e parou
    antes de confirmar o resultado. A mensagem pode ou não ter chegado ao
    Telegram — não há como saber (a Bot API não tem chave de idempotência),
    então o estado fica visível para revisão manual em vez de reenviar e
    duplicar, ou de fingir que enviou.
    """
    linha = sessao.execute(text("""
        SELECT status, reivindicado_em FROM entregas_alertas_movimento
        WHERE chave=:chave AND destinatario=:destino
    """), {"chave": chave, "destino": str(destino)}).first()
    if linha is None:
        return None
    status, reivindicado_em = linha[0], _como_datetime(linha[1])
    if status == "ENVIANDO" and (
            reivindicado_em is None
            or agora - reivindicado_em > JANELA_REIVINDICACAO):
        sessao.execute(text("""
            UPDATE entregas_alertas_movimento
            SET status='INCERTA',
                ultimo_erro='INCERTA: conferir no Telegram antes de reenfileirar'
            WHERE chave=:chave AND destinatario=:destino AND status='ENVIANDO'
        """), {"chave": chave, "destino": str(destino)})
        return "INCERTA"
    return status


def _avisar_bloqueadas(chaves):
    print("AVISO: entrega(s) em andamento ou incerta(s), NAO reenviada(s) "
          f"para nao duplicar: {', '.join(chaves)}. Confira no Telegram; se "
          "nao chegou, reenfileire com UPDATE entregas_alertas_movimento "
          "SET status='PENDENTE', reivindicado_em=NULL WHERE status IN "
          "('ENVIANDO','INCERTA') AND chave='<chave>'; se chegou, marque "
          "status='ENVIADA'.")


def entregar_movimentos_amplos(sessao, eventos, destino, periodo, referencia, enviar):
    """Envia todos os elegíveis em lotes curtos, sem repetir os já confirmados."""
    _garantir_coluna_reivindicacao(sessao)
    agora = datetime.now(timezone.utc)
    pendentes = []
    bloqueadas = []
    for evento in eventos:
        status = _status_normalizado(sessao, evento["chave"], destino, agora)
        if status in STATUS_BLOQUEADOS:
            bloqueadas.append(evento["chave"])
        elif status != "ENVIADA":
            pendentes.append(evento)
    if bloqueadas:
        sessao.commit()
        _avisar_bloqueadas(bloqueadas)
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


def entregar(sessao, chaves, destino, mensagem, enviar=enviar_telegram, agora=None):
    """Entrega reivindicando as chaves ANTES de enviar (status ENVIANDO).

    Ordem: grava ENVIANDO e faz commit -> envia ao Telegram -> grava
    ENVIADA. Se a execução parar entre o Telegram aceitar e a gravação de
    ENVIADA, a reexecução encontra ENVIANDO/INCERTA e NÃO reenvia (antes,
    encontrava PENDENTE e duplicava a mensagem). O preço é o inverso: se
    parar entre a reivindicação e o envio, a entrega fica INCERTA para
    revisão manual — visível no log e na tabela, nunca perda silenciosa
    nem "consta enviada sem ter enviado". A Bot API do Telegram não aceita
    chave de idempotência, então exatamente-uma-vez é impossível; aqui a
    escolha é nunca duplicar e expor a incerteza.
    """
    agora = agora or datetime.now(timezone.utc)
    _garantir_coluna_reivindicacao(sessao)
    estados = {}
    for chave in chaves:
        sessao.execute(text("""
          INSERT INTO entregas_alertas_movimento(chave,destinatario)
          VALUES (:chave,:destino) ON CONFLICT DO NOTHING
        """), {"chave":chave,"destino":str(destino)})
        estados[chave] = _status_normalizado(sessao, chave, destino, agora)
    bloqueadas = [c for c, s in estados.items() if s in STATUS_BLOQUEADOS]
    pendentes = [c for c, s in estados.items() if s in {"PENDENTE", "FALHOU"}]
    if bloqueadas or not pendentes:
        # A mensagem já vem montada com todas as chaves: enviar só parte
        # duplicaria o conteúdo das bloqueadas. O lote inteiro espera.
        sessao.commit()
        if bloqueadas:
            _avisar_bloqueadas(bloqueadas)
        return False
    reivindicadas = []
    for chave in pendentes:
        resultado = sessao.execute(text("""
          UPDATE entregas_alertas_movimento
          SET status='ENVIANDO',reivindicado_em=:agora
          WHERE chave=:chave AND destinatario=:destino
            AND status IN ('PENDENTE','FALHOU')
        """), {"chave":chave,"destino":str(destino),"agora":agora})
        if resultado.rowcount == 1:
            reivindicadas.append(chave)
        else:
            bloqueadas.append(chave)
    if bloqueadas:
        # Execução concorrente reivindicou parte do lote: solta o que
        # reivindicamos e não envia nada deste lote.
        for chave in reivindicadas:
            sessao.execute(text("""
              UPDATE entregas_alertas_movimento
              SET status='PENDENTE',reivindicado_em=NULL
              WHERE chave=:chave AND destinatario=:destino
                AND status='ENVIANDO' AND reivindicado_em=:agora
            """), {"chave":chave,"destino":str(destino),"agora":agora})
        sessao.commit()
        _avisar_bloqueadas(bloqueadas)
        return False
    sessao.commit()
    try:
        enviar(destino, mensagem)
    except Exception as exc:
        # Timeout/queda de conexão é ambíguo: o Telegram pode ter aceitado
        # antes de a resposta se perder. Isso é INCERTA, não FALHOU —
        # FALHOU seria reenviado na próxima rodada e poderia duplicar.
        # Erro HTTP (rejeição explícita) e demais erros são FALHOU.
        ambiguo = (isinstance(exc, (TimeoutError, ConnectionError,
                                    urllib.error.URLError))
                   and not isinstance(exc, urllib.error.HTTPError))
        for chave in reivindicadas:
            sessao.execute(text("""
              UPDATE entregas_alertas_movimento SET status=:status,
              tentativas=tentativas+1,ultimo_erro=:erro,
              reivindicado_em=CASE WHEN :status='INCERTA'
                                  THEN reivindicado_em ELSE NULL END
              WHERE chave=:chave AND destinatario=:destino
                AND status='ENVIANDO'
            """), {"chave":chave,"destino":str(destino),
                   "status":"INCERTA" if ambiguo else "FALHOU",
                   "erro":("INCERTA: conferir no Telegram antes de reenfileirar"
                           if ambiguo else type(exc).__name__)})
        sessao.commit()
        raise
    for chave in reivindicadas:
        sessao.execute(text("""
          UPDATE entregas_alertas_movimento SET status='ENVIADA',tentativas=tentativas+1,
          enviado_em=NOW(),ultimo_erro=NULL,reivindicado_em=NULL
          WHERE chave=:chave AND destinatario=:destino AND status='ENVIANDO'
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
