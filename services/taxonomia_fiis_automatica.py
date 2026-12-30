"""Recuperação auditável da taxonomia de FIIs que ficou sem segmento.

Não presume que todo FII seja de tijolo. A rotina usa o segmento publicado na
fonte estruturada, converte apenas quando a regra canônica tem evidência e
preserva classificações já existentes. Os casos sem evidência continuam
marcados para investigação; nunca são preenchidos com um palpite.
"""
from __future__ import annotations

import io
import time
from datetime import datetime

from modules.resiliencia_planilha import executar_com_retentativa
from modules.taxonomia_fiis import MACROS_FII, classificar_fii, segmento_fii_canonico
from services.taxonomia_controlada import melhor_evidencia_fii


VALORES_DESCONHECIDOS = {
    "", "N/D", "N/A", "NA", "-", "NAN", "NONE", "NULL", "PENDENTE DE IA",
}

# Catálogo verificado dos FIIs acompanhados: (Tipo, Segmento) conferidos
# contra a classificação oficial do fundo (mandato ANBIMA no informe/
# regulamento) e a composição declarada à CVM, em 11/12/2026. Ele existe
# porque nenhuma fonte gratuita estruturada entrega Papel/Tijolo direto:
# Fundamentus/Brapi/CVM devolvem segmento de atuação ambíguo
# ("Multicategoria" para KNSC11 papel e HGLG11 tijolo; "Logística" para
# MXRF11 papel e XPLG11 tijolo) e o Mandato do CSV da CVM vem vazio.
# Precedência em corrigir_taxonomia_fiis: bloqueio manual > documento
# oficial > este catálogo > composição CVM > segmento de contingência.
# O catálogo corrige legado divergente (ex.: Tijolo errado na planilha);
# descritivo válido fora do catálogo continua preservado (write-once).
CLASSIFICACOES_FII_VERIFICADAS = {
    "ALZR11": ("Híbrido", "Misto"),
    "BRCO11": ("Tijolo", "Logística"),
    "BTCI11": ("Papel", "CRI"),
    "BTLG11": ("Tijolo", "Logística"),
    "BTRU11": ("Tijolo", "Renda Urbana"),
    "CLIN11": ("Papel", "CRI"),
    "CPSH11": ("Tijolo", "Shoppings"),
    "CPTS11": ("Papel", "CRI"),
    "CVBI11": ("Papel", "CRI"),  # histórico
    "PCIP11": ("Papel", "CRI"),
    "GARE11": ("Tijolo", "Logística"),
    "GGRC11": ("Tijolo", "Logística"),
    "HGBS11": ("Tijolo", "Shoppings"),
    "HGLG11": ("Tijolo", "Logística"),
    "HGRU11": ("Tijolo", "Renda Urbana"),
    "HSRE11": ("Híbrido", "Misto"),
    "KNCR11": ("Papel", "CRI"),
    "KNHF11": ("Híbrido", "Misto"),
    "KNHY11": ("Papel", "CRI"),
    "KNIP11": ("Papel", "CRI"),
    "KNRI11": ("Híbrido", "Misto"),
    "KNSC11": ("Papel", "CRI"),
    "KNUQ11": ("Papel", "CRI"),
    "LVBI11": ("Tijolo", "Logística"),
    "MCCI11": ("Papel", "CRI"),
    "MXRF11": ("Papel", "CRI"),
    "PMLL11": ("Tijolo", "Shoppings"),
    "RBRY11": ("Papel", "CRI"),
    "RZTR11": ("Híbrido", "Misto"),
    "SNEL11": ("Tijolo", "Infraestrutura"),
    "TRXF11": ("Tijolo", "Multicategoria"),
    "VGIR11": ("Papel", "CRI"),
    "VILG11": ("Tijolo", "Logística"),
    "VISC11": ("Tijolo", "Shoppings"),
    "XPLG11": ("Tijolo", "Logística"),
    "XPML11": ("Tijolo", "Shoppings"),
}

# Compatibilidade: segmento verificado por ticker (sem o Tipo).
SEGMENTOS_FII_VERIFICADOS = {
    ticker: segmento
    for ticker, (_tipo, segmento) in CLASSIFICACOES_FII_VERIFICADAS.items()
}


def _desconhecido(valor: object) -> bool:
    return str(valor or "").strip().upper() in VALORES_DESCONHECIDOS


def resolver_classificacao(ticker: str, tipo_atual: object, segmento_atual: object,
                           segmento_fonte: object) -> tuple[str, str] | None:
    """Retorna classificação comprovada ou ``None`` se não houver evidência.

    Valores já válidos não são reescritos, o que protege correções manuais e
    evita que uma oscilação de fonte desfaça um setor confirmado.
    """
    tipo_existente = str(tipo_atual or "").strip()
    segmento_existente = str(segmento_atual or "").strip()
    if tipo_existente in MACROS_FII and not _desconhecido(segmento_existente):
        return None
    bruto = str(segmento_fonte or "").strip()
    if _desconhecido(bruto):
        return None
    tipo_fonte, _segmento_fonte, _ = classificar_fii(bruto, ticker)
    tipo = tipo_existente if tipo_existente in MACROS_FII else tipo_fonte
    segmento = segmento_fii_canonico(bruto, tipo, ticker)
    if tipo not in MACROS_FII or _desconhecido(segmento):
        return None
    if tipo == tipo_existente and segmento == segmento_existente:
        return None
    return tipo, segmento


def segmentos_fundamentus():
    """Lê somente a coluna de segmento do resultado público do Fundamentus."""
    import pandas as pd
    from modules.utils import get_request_with_retry

    resposta = get_request_with_retry(
        "https://fundamentus.com.br/fii_resultado.php",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    tabela = pd.read_html(io.StringIO(resposta.text), decimal=",", thousands=".")[0]
    if "Papel" not in tabela.columns or "Segmento" not in tabela.columns:
        raise RuntimeError("segmento_indisponivel_na_fonte")
    resultado = {}
    for _, linha in tabela.iterrows():
        ticker = str(linha.get("Papel") or "").strip().upper()
        segmento = str(linha.get("Segmento") or "").strip()
        if ticker and not _desconhecido(segmento):
            resultado[ticker] = segmento
    return resultado


def _documentos_por_ticker():
    """Lê somente documentos oficiais que já foram persistidos pelo robô."""
    from atualizador_documentos import SessionDB
    from pipeline_dados.banco_dados import Ativo, DocumentosQualitativos, TipoAtivo
    sessao = SessionDB()
    try:
        linhas = sessao.query(Ativo.ticker, DocumentosQualitativos).join(
            DocumentosQualitativos, DocumentosQualitativos.ativo_id == Ativo.id
        ).filter(
            Ativo.tipo == TipoAtivo.FII,
            DocumentosQualitativos.status_processamento == "SALVO_DRIVE",
        ).order_by(DocumentosQualitativos.data_publicacao.desc()).all()
        resultado = {}
        for ticker, documento in linhas:
            resultado.setdefault(str(ticker).upper(), []).append(documento)
        return resultado
    finally:
        sessao.close()


def _tickers_manualmente_bloqueados():
    """Retorna ajustes do administrador, sem exigir que a migração exista."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT upper(a.ticker) AS ticker
            FROM sobreposicoes_manuais_ativos s
            JOIN ativos a ON a.id = s.ativo_id
            WHERE s.bloqueado IS TRUE
        """)).mappings().all()
        return {linha["ticker"] for linha in linhas}
    except Exception:
        sessao.rollback()
        return set()
    finally:
        sessao.close()


def _registrar_evidencias(evidencias):
    """Persiste auditoria se a migração já estiver instalada; não bloqueia coleta."""
    if not evidencias:
        return
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        for item in evidencias:
            sessao.execute(text("""
                INSERT INTO evidencias_taxonomia_ativos
                (ativo_id, classe, segmento, fonte, documento_id, trecho, confianca, aplicado)
                VALUES (:ativo_id, :classe, :segmento, :fonte, :documento_id, :trecho, :confianca, :aplicado)
            """), item)
        sessao.commit()
    except Exception:
        sessao.rollback()
    finally:
        sessao.close()


def _sincronizar_catalogo_fiis(classificacoes, confirmados_por_titulo=None):
    """Publica segmentos confirmados para a API da Carteira, sem sobrescrever ajustes válidos."""
    if not classificacoes:
        return 0
    confirmados_por_titulo = confirmados_por_titulo or set()
    from sqlalchemy import text
    from atualizador_documentos import SessionDB

    sessao = SessionDB()
    try:
        atualizados = 0
        for ticker, segmento in classificacoes.items():
            resultado = sessao.execute(text("""
                UPDATE ativos_catalogo
                   SET setor = :segmento, data_atualizacao = CURRENT_TIMESTAMP
                 WHERE ticker = :ticker AND tipo = 'FII'
                   AND (:confirmado = TRUE OR setor IS NULL OR upper(trim(setor)) IN
                        ('', 'N/D', 'N/A', 'NA', '-', 'NAN', 'NONE', 'NULL', 'PENDENTE DE IA'))
            """), {"ticker": ticker, "segmento": segmento,
                   "confirmado": ticker in confirmados_por_titulo})
            atualizados += resultado.rowcount
        sessao.commit()
        from services.portfolio_catalogo import limpar_cache
        limpar_cache()
        return atualizados
    except Exception:
        sessao.rollback()
        raise
    finally:
        sessao.close()


def resolver_classificacao_verificada(ticker, tipo_atual, segmento_atual):
    """Catálogo verificado: corrige legado divergente, preserva o igual."""
    verificada = CLASSIFICACOES_FII_VERIFICADAS.get(str(ticker or "").upper())
    if not verificada:
        return None
    if (str(tipo_atual or "").strip(), str(segmento_atual or "").strip()) == verificada:
        return None
    return verificada


def _ativos_fii_por_ticker():
    """Ticker -> (id, cnpj) dos FIIs do Neon; {} se indisponível."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT upper(ticker) AS ticker, id, cnpj FROM ativos
            WHERE tipo = 'FII'
        """)).mappings().all()
        return {linha["ticker"]: (linha["id"], linha["cnpj"]) for linha in linhas}
    except Exception:
        sessao.rollback()
        return {}
    finally:
        sessao.close()


def _detalhes_ativos_fii():
    """Ticker -> {nome, setor_catalogo} para contexto da pergunta."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT upper(a.ticker) AS ticker,
                   COALESCE(c.nome_emissor, ca.nome, e.nome_comercial, e.nome)
                       AS nome,
                   c.setor AS setor_catalogo
              FROM ativos a
              LEFT JOIN ativos_catalogo c
                ON upper(c.ticker) = upper(a.ticker) AND c.tipo = 'FII'
              LEFT JOIN catalogo_acoes_fiis ca
                ON upper(ca.ticker) = upper(a.ticker) AND ca.classe = 'FII'
              LEFT JOIN empresa_ativos ea ON ea.ativo_id = a.id
              LEFT JOIN empresas e ON e.id = ea.empresa_id
             WHERE a.tipo = 'FII'
        """)).mappings().all()
        return {
            linha["ticker"]: {
                "nome": linha["nome"],
                "setor_catalogo": linha["setor_catalogo"],
            }
            for linha in linhas
        }
    except Exception:
        sessao.rollback()
        return {}
    finally:
        sessao.close()


def _classificacoes_evidencia_aplicada():
    """Ticker -> (classe, segmento) da evidência aplicada mais recente."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT upper(a.ticker) AS ticker, e.classe, e.segmento
              FROM evidencias_taxonomia_ativos e
              JOIN ativos a ON a.id = e.ativo_id
             WHERE a.tipo = 'FII' AND e.aplicado IS TRUE
             ORDER BY e.criado_em DESC, e.id DESC
        """)).mappings().all()
        resultado = {}
        for linha in linhas:
            resultado.setdefault(
                linha["ticker"], (linha["classe"], linha["segmento"]))
        return resultado
    except Exception:
        sessao.rollback()
        return {}
    finally:
        sessao.close()


def _classificacoes_cvm(tickers, ativos_por_ticker, composicoes=None):
    """(derivadas, resumos, indisponivel) pela composição CVM.

    Só entra em ``derivadas`` quem a carteira declarada classifica sem
    ambiguidade (services/classificacao_fii_cvm.py). ``resumos`` traz os
    percentuais mesmo quando não derivam, para contexto da pergunta ao
    administrador. CNPJ ausente/errado ou carteira mista resultam em
    ausência — nunca em chute. ``indisponivel`` indica que havia CNPJ para
    consultar mas nenhuma composição voltou (rede/formato): nesse caso a
    pergunta é adiada, não feita às cegas.
    """
    from services.classificacao_fii_cvm import (
        baixar_composicoes_cvm, derivar_classificacao_composicao,
        resumir_composicao,
    )
    cnpj_por_ticker = {}
    for ticker in tickers:
        _id, cnpj = ativos_por_ticker.get(ticker, (None, None))
        digitos = "".join(ch for ch in str(cnpj or "") if ch.isdigit())
        if len(digitos) == 14:
            cnpj_por_ticker[ticker] = digitos
    if not cnpj_por_ticker:
        return {}, {}, False
    if composicoes is None:
        composicoes = baixar_composicoes_cvm(cnpj_por_ticker.values())
    indisponivel = not composicoes
    resultado, resumos = {}, {}
    for ticker, cnpj in cnpj_por_ticker.items():
        linha, segmento_atuacao = composicoes.get(cnpj, (None, ""))
        resumo = resumir_composicao(linha)
        if resumo:
            resumo = dict(resumo, segmento_atuacao=segmento_atuacao or "")
            resumos[ticker] = resumo
        derivada = derivar_classificacao_composicao(linha, segmento_atuacao)
        if derivada:
            resultado[ticker] = derivada
    return resultado, resumos, indisponivel


def _evidencias_ja_registradas():
    """(ativo_id, classe, segmento, fonte) já auditados; evita duplicar."""
    from sqlalchemy import text
    from atualizador_documentos import SessionDB
    sessao = SessionDB()
    try:
        linhas = sessao.execute(text("""
            SELECT ativo_id, classe, segmento, fonte
            FROM evidencias_taxonomia_ativos
            WHERE aplicado IS TRUE
              AND fonte IN ('CATALOGO_FII_VERIFICADO', 'CVM_COMPOSICAO_INFORME_MENSAL')
        """)).mappings().all()
        return {(l["ativo_id"], l["classe"], l["segmento"], l["fonte"]) for l in linhas}
    except Exception:
        sessao.rollback()
        return set()
    finally:
        sessao.close()


def corrigir_taxonomia_fiis(planilha=None, segmentos=None, usar_contingencia=False,
                            composicoes_cvm=None,
                            perguntar_sem_classificacao=False,
                            enviador_pergunta=None,
                            sincronizador_perguntas=None,
                            sleep=time.sleep) -> dict:
    """Corrige Tipo/Segmento com precedência auditável.

    bloqueio manual > documento oficial > catálogo verificado >
    composição CVM (contingência) > segmento Fundamentus (contingência,
    só rótulo de mandato classifica). O catálogo e o documento corrigem
    legado divergente; fora deles, valor válido existente é preservado
    (write-once) e ausência de evidência continua N/D.

    O universo é a BD_FIIs unida aos FIIs de ``ativos``: quem está no
    universo mas fora da planilha (ex.: RZTR11) também é alcançado — sem
    inserção manual; a linha só nasce se o administrador responder à
    pergunta. Com ``perguntar_sem_classificacao``, quem continuar N/D
    gera pergunta durável no Telegram (uma por ticker, sem lembrete).
    """
    if planilha is None:
        import config
        from modules.utils import conectar_gspread
        planilha = conectar_gspread().open_by_url(config.SPREADSHEET_URL)
    try:
        documentos = _documentos_por_ticker()
    except Exception:
        # Sem Neon disponível não há prova documental. A rotina não pode
        # "compensar" inventando uma classe.
        documentos = {}
    try:
        bloqueados_manuais = _tickers_manualmente_bloqueados()
    except Exception:
        bloqueados_manuais = set()
    try:
        ativos_por_ticker = _ativos_fii_por_ticker()
    except Exception:
        ativos_por_ticker = {}
    if usar_contingencia and segmentos is None:
        try:
            segmentos = segmentos_fundamentus()
        except Exception:
            segmentos = {}
    segmentos = segmentos or {}
    aba = executar_com_retentativa(
        lambda: planilha.worksheet("BD_FIIs"),
        "Abertura da aba BD_FIIs", sleep=sleep,
    )
    linhas = executar_com_retentativa(
        aba.get_all_values, "Leitura da aba BD_FIIs", sleep=sleep,
    )
    tickers_planilha = {
        str(linha[0] if linha else "").strip().upper()
        for linha in linhas[1:]
        if str(linha[0] if linha else "").strip()
    }
    # FIIs do universo (ativos) fora da BD_FIIs: sem linha na planilha não
    # há onde a rotina antiga escrevesse, e eles ficavam sem classificação
    # para sempre (RZTR11). Entram no mesmo fluxo de evidências/pergunta.
    tickers_fora_planilha = [
        ticker for ticker in sorted(ativos_por_ticker)
        if ticker not in tickers_planilha
    ]
    evidencias_aplicadas = {}
    if tickers_fora_planilha:
        try:
            evidencias_aplicadas = _classificacoes_evidencia_aplicada()
        except Exception:
            evidencias_aplicadas = {}
    detalhes_ativos = {}
    if perguntar_sem_classificacao:
        try:
            detalhes_ativos = _detalhes_ativos_fii()
        except Exception:
            detalhes_ativos = {}
    # Composição CVM só para quem catálogo/documento não resolvem (na
    # planilha) e para contexto/resolução de quem está fora dela; uma
    # única busca do ZIP por rodada, e só na contingência.
    classificacoes_cvm, resumos_cvm = {}, {}
    composicao_indisponivel = False
    if usar_contingencia:
        pendentes = []
        for linha in linhas[1:]:
            ticker = str(linha[0] if linha else "").strip().upper()
            if not ticker or ticker in bloqueados_manuais:
                continue
            if ticker in CLASSIFICACOES_FII_VERIFICADAS:
                continue
            if melhor_evidencia_fii(documentos.get(ticker, [])):
                continue
            pendentes.append(ticker)
        for ticker in tickers_fora_planilha:
            if ticker in bloqueados_manuais:
                continue
            classe_ev, segmento_ev = evidencias_aplicadas.get(
                ticker, (None, None))
            if classe_ev in MACROS_FII and not _desconhecido(segmento_ev):
                continue
            pendentes.append(ticker)
        if pendentes:
            try:
                (classificacoes_cvm, resumos_cvm,
                 composicao_indisponivel) = _classificacoes_cvm(
                    pendentes, ativos_por_ticker, composicoes_cvm)
            except Exception:
                classificacoes_cvm, resumos_cvm = {}, {}
                composicao_indisponivel = True
    atualizacoes, resolvidos, sem_evidencia, auditoria = [], [], [], []
    detalhes_sem_evidencia = []

    def _registrar_candidato(ticker, tipo_atual, segmento_atual,
                             fora_da_planilha=False):
        sugestao = None
        if fora_da_planilha and ticker in CLASSIFICACOES_FII_VERIFICADAS:
            tipo_cat, segmento_cat = CLASSIFICACOES_FII_VERIFICADAS[ticker]
            sugestao = {"tipo": tipo_cat, "segmento": segmento_cat}
        _id, cnpj = ativos_por_ticker.get(ticker, (None, None))
        tem_cnpj = len("".join(
            ch for ch in str(cnpj or "") if ch.isdigit())) == 14
        # Sem composição por falha de rede, perguntar agora seria às
        # cegas: adia para a próxima rodada. Com sugestão do catálogo ou
        # sem CNPJ para consultar, a pergunta já tem contexto suficiente.
        adiada = bool(
            not ativos_por_ticker.get(ticker, (None, None))[0]
            or (composicao_indisponivel and tem_cnpj and not sugestao))
        detalhe_ativo = detalhes_ativos.get(ticker) or {}
        segmento_fonte = (
            segmentos.get(ticker)
            or (resumos_cvm.get(ticker) or {}).get("segmento_atuacao")
            or detalhe_ativo.get("setor_catalogo")
        )
        sem_evidencia.append(ticker)
        detalhes_sem_evidencia.append({
            "ticker": ticker,
            "ativo_id": ativos_por_ticker.get(ticker, (None, None))[0],
            "nome": detalhe_ativo.get("nome"),
            "tipo_atual": str(tipo_atual or "").strip() or "N/D",
            "segmento_atual": (
                str(segmento_atual or "").strip()
                or detalhe_ativo.get("setor_catalogo") or "N/D"),
            "segmento_fonte": segmento_fonte,
            "segmento_conhecido": (
                segmento_fonte if not _desconhecido(segmento_fonte)
                else segmento_atual),
            "fora_da_planilha": fora_da_planilha,
            "sugestao_catalogo": sugestao,
            "composicao": resumos_cvm.get(ticker),
            "composicao_indisponivel": composicao_indisponivel,
            "adiada": adiada,
        })
    classificacoes_catalogo = {}
    confirmados = set()
    for indice, linha in enumerate(linhas[1:], start=2):
        ticker = str(linha[0] if linha else "").strip().upper()
        if not ticker:
            continue
        if ticker in bloqueados_manuais:
            continue
        tipo_atual = linha[1] if len(linha) > 1 else ""
        segmento_atual = linha[2] if len(linha) > 2 else ""
        evidencia_doc = melhor_evidencia_fii(documentos.get(ticker, []))
        fonte, documento_id, trecho, confianca = None, None, None, "ALTA"
        resolucao = None
        if evidencia_doc:
            evidencia, documento = evidencia_doc
            if evidencia.fonte == "TITULO_RELATORIO_GERENCIAL" and (
                tipo_atual != evidencia.classe or segmento_atual != evidencia.segmento
            ):
                resolucao = evidencia.classe, evidencia.segmento
            else:
                resolucao = resolver_classificacao(ticker, tipo_atual, segmento_atual, evidencia.segmento)
            fonte, documento_id, trecho = evidencia.fonte, documento.id, evidencia.trecho
            if evidencia.fonte == "TITULO_RELATORIO_GERENCIAL":
                confirmados.add(ticker)
        if resolucao is None:
            resolucao = resolver_classificacao_verificada(ticker, tipo_atual, segmento_atual)
            if resolucao:
                fonte = "CATALOGO_FII_VERIFICADO"
                trecho = "Classificação oficial conferida em 11/12/2026 (mandato ANBIMA/composição CVM)."
                confirmados.add(ticker)
            elif ticker in CLASSIFICACOES_FII_VERIFICADAS:
                # Já está igual ao catálogo: confirma segmento e evidência
                # para a carteira, sem reescrever a planilha.
                confirmados.add(ticker)
                tipo_cat, segmento_cat = CLASSIFICACOES_FII_VERIFICADAS[ticker]
                classificacoes_catalogo[ticker] = segmento_cat
                ativo_id = ativos_por_ticker.get(ticker, (None, None))[0]
                if ativo_id:
                    auditoria.append({
                        "ativo_id": ativo_id, "classe": tipo_cat,
                        "segmento": segmento_cat,
                        "fonte": "CATALOGO_FII_VERIFICADO",
                        "documento_id": None,
                        "trecho": "Classificação oficial conferida em 11/12/2026 (mandato ANBIMA/composição CVM).",
                        "confianca": "ALTA", "aplicado": True})
        if resolucao is None and ticker in classificacoes_cvm:
            tipo_cvm, segmento_cvm, evidencia_cvm = classificacoes_cvm[ticker]
            if (str(tipo_atual or "").strip(), str(segmento_atual or "").strip()) != (tipo_cvm, segmento_cvm):
                # Composição só preenche ausência: valor válido divergente
                # pode ser mandato que a carteira do mês não reflete
                # (ex.: fundo de tijolo investindo via cotas).
                if str(tipo_atual or "").strip() not in MACROS_FII or _desconhecido(segmento_atual):
                    resolucao = tipo_cvm, segmento_cvm
                    fonte = "CVM_COMPOSICAO_INFORME_MENSAL"
                    trecho = (
                        "Informe mensal CVM {referencia}: imóveis/SPE {imoveis:.0%}, "
                        "papel {papel:.0%}, cotas de FIIs {cotas:.0%} do total investido."
                    ).format(
                        referencia=evidencia_cvm.get("referencia") or "s/d",
                        imoveis=evidencia_cvm["percentuais"]["imoveis_spe"],
                        papel=evidencia_cvm["percentuais"]["papel"],
                        cotas=evidencia_cvm["percentuais"]["cotas_fii"],
                    )
                    confianca = "MEDIA"
                    confirmados.add(ticker)
        if resolucao is None and segmentos.get(ticker):
            resolucao = resolver_classificacao(ticker, tipo_atual, segmento_atual, segmentos.get(ticker))
            if resolucao:
                fonte = "FUNDAMENTUS_SEGMENTO_CONTINGENCIA"
        if resolucao is None:
            if tipo_atual in MACROS_FII and not _desconhecido(segmento_atual):
                classificacoes_catalogo.setdefault(ticker, str(segmento_atual).strip())
            if _desconhecido(tipo_atual) or _desconhecido(segmento_atual):
                _registrar_candidato(ticker, tipo_atual, segmento_atual)
            continue
        tipo, segmento = resolucao
        classificacoes_catalogo[ticker] = segmento
        atualizacoes.extend((
            {"range": f"B{indice}", "values": [[tipo]]},
            {"range": f"C{indice}", "values": [[segmento]]},
        ))
        resolvidos.append({"ticker": ticker, "tipo": tipo, "segmento": segmento, "fonte": fonte})
        ativo_id = ativos_por_ticker.get(ticker, (None, None))[0]
        if documento_id and not ativo_id:
            ativo_id = next((getattr(d, "ativo_id", None) for d in documentos.get(ticker, []) if d.id == documento_id), None)
        if ativo_id and fonte:
            auditoria.append({"ativo_id": ativo_id,
                              "classe": tipo, "segmento": segmento, "fonte": fonte,
                              "documento_id": documento_id, "trecho": trecho,
                              "confianca": confianca, "aplicado": True})
    # FIIs do universo fora da BD_FIIs: documento/composição resolvem e
    # viram evidência aplicada (sem criar linha na planilha por conta
    # própria). Catálogo verificado sozinho NÃO é aplicado aqui: ele vira
    # sugestão na pergunta, e a linha só nasce com a decisão do
    # administrador (ex.: RZTR11).
    for ticker in tickers_fora_planilha:
        if ticker in bloqueados_manuais:
            continue
        classe_ev, segmento_ev = evidencias_aplicadas.get(ticker, (None, None))
        if classe_ev in MACROS_FII and not _desconhecido(segmento_ev):
            classificacoes_catalogo.setdefault(ticker, segmento_ev)
            continue
        ativo_id = ativos_por_ticker.get(ticker, (None, None))[0]
        evidencia_doc = melhor_evidencia_fii(documentos.get(ticker, []))
        if evidencia_doc:
            evidencia, documento = evidencia_doc
            if (evidencia.classe in MACROS_FII
                    and not _desconhecido(evidencia.segmento)):
                classificacoes_catalogo[ticker] = evidencia.segmento
                confirmados.add(ticker)
                resolvidos.append({
                    "ticker": ticker, "tipo": evidencia.classe,
                    "segmento": evidencia.segmento, "fonte": evidencia.fonte,
                    "fora_da_planilha": True})
                if ativo_id:
                    auditoria.append({
                        "ativo_id": ativo_id, "classe": evidencia.classe,
                        "segmento": evidencia.segmento,
                        "fonte": evidencia.fonte,
                        "documento_id": documento.id,
                        "trecho": evidencia.trecho,
                        "confianca": "ALTA", "aplicado": True})
                continue
        if (ticker not in CLASSIFICACOES_FII_VERIFICADAS
                and ticker in classificacoes_cvm):
            tipo_cvm, segmento_cvm, evidencia_cvm = classificacoes_cvm[ticker]
            classificacoes_catalogo[ticker] = segmento_cvm
            confirmados.add(ticker)
            resolvidos.append({
                "ticker": ticker, "tipo": tipo_cvm,
                "segmento": segmento_cvm,
                "fonte": "CVM_COMPOSICAO_INFORME_MENSAL",
                "fora_da_planilha": True})
            if ativo_id:
                auditoria.append({
                    "ativo_id": ativo_id, "classe": tipo_cvm,
                    "segmento": segmento_cvm,
                    "fonte": "CVM_COMPOSICAO_INFORME_MENSAL",
                    "documento_id": None,
                    "trecho": (
                        "Informe mensal CVM {referencia}: imóveis/SPE "
                        "{imoveis:.0%}, papel {papel:.0%}, cotas de FIIs "
                        "{cotas:.0%} do total investido."
                    ).format(
                        referencia=evidencia_cvm.get("referencia") or "s/d",
                        imoveis=evidencia_cvm["percentuais"]["imoveis_spe"],
                        papel=evidencia_cvm["percentuais"]["papel"],
                        cotas=evidencia_cvm["percentuais"]["cotas_fii"],
                    ),
                    "confianca": "MEDIA", "aplicado": True})
            continue
        _registrar_candidato(ticker, "N/D", "N/D", fora_da_planilha=True)
    if atualizacoes:
        aba.batch_update(atualizacoes, value_input_option="USER_ENTERED")
    catalogo_atualizado = _sincronizar_catalogo_fiis(classificacoes_catalogo, confirmados)
    try:
        ja_registradas = _evidencias_ja_registradas()
    except Exception:
        ja_registradas = set()
    _registrar_evidencias([
        item for item in auditoria
        if (item["ativo_id"], item["classe"], item["segmento"], item["fonte"])
        not in ja_registradas
    ])
    perguntas = None
    if perguntar_sem_classificacao:
        # Pergunta é consequência, nunca pré-requisito: falha aqui (tabela
        # ainda não migrada, Telegram fora) não derruba a rotina nem o
        # processamento documental que a chamou.
        try:
            sincronizar = sincronizador_perguntas
            if sincronizar is None:
                from services.pergunta_classificacao_fii import (
                    sincronizar_perguntas_classificacao,
                )
                sincronizar = sincronizar_perguntas_classificacao
            perguntas = sincronizar(
                detalhes_sem_evidencia,
                enviar=enviador_pergunta,
                # Sem a lista de ativos não dá para saber quem saiu do
                # universo; não encerra pergunta pendente às cegas.
                fechar_ausentes=bool(ativos_por_ticker),
            )
        except Exception as exc:
            perguntas = {"erro": type(exc).__name__}
    return {
        "executado_em": datetime.now().isoformat(timespec="seconds"),
        "fonte": "DOCUMENTOS_OFICIAIS_FII",
        "corrigidos": resolvidos,
        "sem_evidencia": sem_evidencia,
        "detalhes_sem_evidencia": detalhes_sem_evidencia,
        "perguntas_classificacao": perguntas,
        "quantidade_corrigida": len(resolvidos),
        "quantidade_catalogo_atualizada": catalogo_atualizado,
        "quantidade_sem_evidencia": len(sem_evidencia),
    }
