import io
import requests
import pandas as pd
import yfinance as yf
from datetime import datetime
import time
import config
from modules.utils import (
    converter_numero,
    eh_valido,
    formatar_pct,
    precisa_atualizar,
    get_request_with_retry,
)
from modules.relatorio_mercado import (
    agrupar_linhas_por_empresa,
    eh_oportunidade_acao,
    hidratar_nomes_planilha,
    montar_digest,
    nome_empresa,
    obter_carteira_popular,
    precisa_buscar_nome,
    registrar_nome_capturado,
    tickers_do_digest,
)
from config import MAPA_SETORES_B3
from modules.resiliencia_planilha import executar_com_retentativa
from modules.indicadores_endividamento import divida_liquida_ebit_fundamentus
from pipeline_dados.identidade_visual import raiz_ticker
from pipeline_dados.taxonomia_catalogo import classificar_textos_b3
from services.unidade_cotacao import (
    buscar_referencia_unitaria,
    fator_cotacao,
    validar_unidade,
)

SETOR_PADRAO = ("Outros", "Não Classificado")


def classificar_setor_por_mapa(ticker, yf_info=None):
    """Macro e subsetor canonicos: mapa B3, irmaos da mesma raiz, Yahoo.

    Tickers novos (fora do mapa) herdam o setor da raiz (PETR3←PETR4) ou
    casam ``sector``/``industry`` do Yahoo na taxonomia. Sem fonte, devolve
    ``Outros`` / ``Não Classificado``.
    """
    ticker_limpo = str(ticker or "").strip().upper()
    if not ticker_limpo:
        return SETOR_PADRAO

    for macro, subsetores in MAPA_SETORES_B3.items():
        for sub, lista_tickers in subsetores.items():
            if ticker_limpo in lista_tickers:
                return macro, sub

    raiz = raiz_ticker(ticker_limpo)
    if raiz:
        for macro, subsetores in MAPA_SETORES_B3.items():
            for sub, lista_tickers in subsetores.items():
                if any(raiz_ticker(outro) == raiz for outro in lista_tickers):
                    return macro, sub

    info = yf_info or {}
    macro, sub = classificar_textos_b3(
        info.get("sector"),
        info.get("industry"),
        info.get("industryDisp"),
        info.get("sectorDisp"),
    )
    if macro and sub:
        return macro, sub
    return SETOR_PADRAO



def _selecionar_novas_acoes(candidatos, existentes, limite, agora_dt):
    """Faz rodízio das ações qualificadas ainda ausentes da lista oficial."""
    existentes = set(existentes)
    novas = [str(t).strip().upper() for t in candidatos if str(t).strip().upper() not in existentes]
    if not novas or limite <= 0:
        return []
    bloco = max(1, agora_dt.hour * 2 + agora_dt.minute // 30)
    inicio = (bloco * limite) % len(novas)
    return [novas[(inicio + i) % len(novas)] for i in range(min(limite, len(novas)))]

def _registrar_novatas_no_universo(novatas, agora_dt, session_factory=None,
                                   disparar=None):
    """Oportunidades também adiciona ação nova aprovada, como o Radar.

    ``novatas`` já passou na triagem de fundamentos do garimpo
    (``eh_oportunidade_acao``) e tem identidade oficial FCA confirmada.
    A inserção usa o MESMO caminho do Radar
    (``adicionar_ativos_aprovados``): vínculo empresa↔ticker automático,
    teto diário compartilhado Radar+Oportunidades e enfileiramento de
    fundamentos na entrada. Depois dispara a coleta de fundamentos na
    hora; se o disparo falhar, a rodada diária de segurança recolhe.
    Nunca levanta exceção: falhar aqui não derruba o garimpo — a ação
    continua entrando pela planilha e pelo sync seguinte.
    """
    if not novatas:
        return {}
    try:
        if session_factory is None:
            from atualizador_documentos import SessionDB
            session_factory = SessionDB
        eventos = [{"ticker": ticker, "classe": "ACAO"} for ticker in novatas]
        with session_factory() as sessao:
            from services.radar_adicionar_ativos import (
                adicionar_ativos_aprovados,
            )
            resultado = adicionar_ativos_aprovados(
                sessao, eventos, agora_dt.date(), origem="OPORTUNIDADES")
        adicionadas = [t["ticker"] for t in resultado.get("adicionados", [])]
        if adicionadas:
            if disparar is None:
                from services.github_actions import disparar_fundamentos_novos
                disparar = disparar_fundamentos_novos
            ok, mensagem = disparar()
            print(f"oportunidades_novatas={adicionadas} "
                  f"fundamentos_disparo={'ok' if ok else 'pendente'}: {mensagem}")
        return resultado
    except Exception as exc:
        print(f"⚠️ Não foi possível registrar novatas no universo: {exc}")
        return {}


def rodar_garimpo_acoes(planilha, agora_dt, agora_sp, sp_tz, tickers_lote=None, pausa_entre_ativos=0, prazo_monotonic=None, clock=time.monotonic, sleep=time.sleep, limite_novatas=2, somente_reconciliacao=False):
    """Garimpo de ações + reconciliação planilha×``ativos``.

    ``limite_novatas`` é o teto de linhas novas por rodada, COMPARTILHADO
    entre reconciliação (órfãs já em ``ativos``, prioridade) e descoberta
    por oportunidade. O padrão (2) é o da rodada normal; o backfill
    manual (``scripts/reconciliar_planilha.py``) eleva só naquela
    execução. ``somente_reconciliacao`` restringe a fila às órfãs
    reconciliadas (sem populares/oportunidades/descoberta) — é o modo
    do backfill, para não escrever nada além das linhas que faltam.
    """
    print("📈 [1/5] Iniciando auditoria completa de Ações...")
    # Leitura crítica da noturna com retentativa: na rodada de
    # 17/12/2026 22:29 o ciclo 2/8 caiu inteiro num
    # ConnectionError/RemoteDisconnected do gspread sem nova tentativa.
    aba_base = executar_com_retentativa(
        lambda: planilha.worksheet("BD_Acoes"),
        "Abertura da aba BD_Acoes",
        sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
    )

    # Falha rápida: com o prazo já estourado, não vale gastar minutos com o
    # Fundamentus e a auditoria no Neon antes de desistir — esse tempo
    # pertence ao próximo ciclo, não a uma preparação que não será usada.
    if prazo_monotonic is not None and clock() >= prazo_monotonic:
        print("⏱️ Prazo do lote de ações atingido antes de iniciar; mantendo para o próximo ciclo.")
        return [], montar_digest("", [], "acao"), aba_base

    fundamentus_indisponivel = False
    try:
        # Sem "www": o certificado TLS do Fundamentus só cobre o domínio raiz
        # (fundamentus.com.br); "www" causa SSLCertVerificationError (hostname
        # mismatch). Correção segura, mantendo a validação SSL ativa.
        url = "https://fundamentus.com.br/resultado.php"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8'
        }
        response = get_request_with_retry(url, headers=headers)
        
        # 🟢 ALTERAÇÃO 1: Adicionado decimal e thousands para ler formato BR
        df = pd.read_html(io.StringIO(response.text), decimal=',', thousands='.')[0]
        
        df['Papel'] = df['Papel'].str.strip().str.upper()
        df = df.set_index('Papel')

        colunas_numericas = [
            'Cotação', 'P/L', 'P/VP', 'Div.Yield', 'ROE', 'Liq.2meses',
            'P/Ativo', 'Mrg Bruta', 'Mrg Ebit', 'Mrg. Líq.', 'P/EBIT',
            'EV/EBIT', 'Dív.Líq/ Patrim.', 'PSR', 'P/Cap.Giro',
            'P/Ativ Circ.Liq', 'Liq. Corr.', 'ROIC', 'Cresc. Rec.5a',
        ]
        for col in colunas_numericas:
            if col in df.columns:
                df[col] = df[col].map(converter_numero)
            
    except Exception as e:
        print(f"⚠️ Fundamentus indisponível: {e}. Alternando para Yahoo.")
        fundamentus_indisponivel = True
        df = pd.DataFrame()

    dados_planilha = executar_com_retentativa(
        aba_base.get_all_values,
        "Leitura da aba BD_Acoes",
        sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
    )
    # Linha duplicada no original removida (dados_planilha = aba_base.get_all_values())
    todas_originais, mapa_atualizacao, precos_antigos = [], {}, {}
    indicadores_antigos = {}
    nomes_planilha = {}
    idx_nome = int(getattr(config, "COLUNA_NOME_EMPRESA_ACAO", 33))

    for row in dados_planilha[1:]:
        if row and row[0].strip() and not row[0].replace(',', '').replace('.', '').isnumeric():
            t = row[0].strip().upper()
            todas_originais.append(t)

            # Lógica de limpeza para o preço na Coluna C (índice 2)
            preco_planilha = converter_numero(row[2] if len(row) > 2 else None)
            if eh_valido(preco_planilha):
                precos_antigos[t] = preco_planilha

            # Mapeamento da Coluna AG (índice 32)
            mapa_atualizacao[t] = row[32] if len(row) > 32 else ""
            indicadores_antigos[t] = {
                "pl": converter_numero(row[5] if len(row) > 5 else None),
                "pvp": converter_numero(row[6] if len(row) > 6 else None),
                "dy": converter_numero(row[3] if len(row) > 3 else None),
                "roe": converter_numero(row[19] if len(row) > 19 else None),
                "liquidez": converter_numero(row[27] if len(row) > 27 else None),
            }
            if idx_nome < len(row) and str(row[idx_nome]).strip():
                nomes_planilha[t] = str(row[idx_nome]).strip()

    hidratar_nomes_planilha(dados_planilha, idx_nome)

    todas = list(todas_originais)
    carteira_popular = obter_carteira_popular("acao")
    cat_populares = [
        f for f in carteira_popular
        if f in todas and precisa_atualizar(f, mapa_atualizacao, agora_dt, sp_tz)
    ]
    filtro_acao = (getattr(config, "FILTROS_FIXOS", {}) or {}).get("acao") or {}
    limite_opp = getattr(config, "OPORTUNIDADES_LIMITE", 8)

    opps_brutas, cat_novatas = [], []
    cat_opps = []
    cat_descoberta = []
    identidades_novas = {}

    # Reconciliação planilha×ativos: órfã já aprovada (em `ativos`, fora
    # da BD_Acoes) entra na fila de novatas SEM passar pelo filtro de
    # valor — quem aprovou foi Radar/Oportunidades/catálogo, a planilha
    # não re-julga. Roda mesmo sem Fundamentus (preço via Yahoo,
    # indicadores omitidos quando inválidos), senão a órfã volta a
    # depender da fonte. Identidade FCA continua exigida, como na
    # descoberta: sem vínculo oficial confirmado não entra linha, e a
    # órfã fica logada em sem_identidade para tentar na próxima rodada.
    reconciliacao = {"orfaos": [], "sem_cotacao": [], "selecionadas": [],
                     "sem_identidade": [], "erro": None}
    cat_reconciliadas = []
    if tickers_lote is None:
        from services.reconciliacao_planilha import buscar_orfaos
        consulta = buscar_orfaos("ACAO", todas_originais)
        reconciliacao["orfaos"] = consulta.get("orfaos") or []
        reconciliacao["sem_cotacao"] = consulta.get("sem_cotacao") or []
        reconciliacao["erro"] = consulta.get("erro")
        cnpjs_orfas = consulta.get("cnpjs") or {}
        if reconciliacao["orfaos"] and limite_novatas > 0:
            from services.identidade_fundamentos_acoes import IdentidadeFCA
            resolver = IdentidadeFCA()
            for candidata in reconciliacao["orfaos"]:
                if len(cat_reconciliadas) >= limite_novatas:
                    break
                identidade = resolver(candidata)
                if not identidade:
                    # Fallback: vínculo FCA por ticker falhou
                    # (CSNA3/RAIZ55), mas `ativos` já tem o CNPJ.
                    # Só entra com CNPJ válido (dígitos verificadores)
                    # e nome do emissor confirmado no FCA pelo CNPJ;
                    # sem isso segue sem_identidade, como hoje.
                    por_cnpj = getattr(resolver, "por_cnpj", None)
                    if por_cnpj is not None:
                        identidade = por_cnpj(
                            candidata, cnpjs_orfas.get(candidata))
                if identidade:
                    identidades_novas[candidata] = identidade
                    cat_reconciliadas.append(candidata)
                else:
                    reconciliacao["sem_identidade"].append(candidata)
        reconciliacao["selecionadas"] = list(cat_reconciliadas)
        print(f"reconciliacao_acoes=selecionadas:{cat_reconciliadas} "
              f"orfaos:{len(reconciliacao['orfaos'])} "
              f"sem_cotacao:{reconciliacao['sem_cotacao']} "
              f"sem_identidade:{reconciliacao['sem_identidade']} "
              f"erro:{reconciliacao['erro']}")

    if not df.empty:
        # Auditoria não interfere na descoberta: em caso de indisponibilidade
        # do Neon, a fila de atualização continua normalmente.
        try:
            from services.oportunidades_auditaveis import registrar_acoes_dataframe
            registrar_acoes_dataframe(df, filtro_acao, agora_dt.date())
        except Exception:
            pass
        opps_filtradas = [
            papel for papel, linha in df.iterrows()
            if eh_oportunidade_acao(
                linha.get("P/L"),
                linha.get("P/VP"),
                linha.get("Div.Yield"),
                linha.get("ROE"),
                linha.get("Liq.2meses"),
                papel,
                filtro_acao,
            )
        ]
        if opps_filtradas and "Liq.2meses" in df.columns:
            opps_brutas = df.loc[opps_filtradas].sort_values(
                by="Liq.2meses", ascending=False
            ).index.tolist()
        else:
            opps_brutas = opps_filtradas
        cat_opps = [
            o for o in opps_brutas
            if o in todas_originais and o not in cat_populares
            and precisa_atualizar(o, mapa_atualizacao, agora_dt, sp_tz)
        ][:limite_opp]
        # Descoberta continua ativa, mas só preenche as vagas que a
        # reconciliação deixou do teto compartilhado de novatas/rodada.
        # A inclusão exige vínculo oficial atual, como sempre.
        vagas_descoberta = max(0, limite_novatas - len(cat_reconciliadas))
        candidatos = (
            _selecionar_novas_acoes(
                opps_brutas,
                todas_originais + cat_reconciliadas
                + reconciliacao["sem_identidade"],
                limite=8, agora_dt=agora_dt)
            if tickers_lote is None and vagas_descoberta > 0
            and not somente_reconciliacao else []
        )
        if candidatos:
            from services.identidade_fundamentos_acoes import IdentidadeFCA
            resolver = IdentidadeFCA()
            for candidato in candidatos:
                identidade = resolver(candidato)
                if identidade:
                    identidades_novas[candidato] = identidade
                    cat_descoberta.append(candidato)
                if len(cat_descoberta) >= vagas_descoberta:
                    break
        # Oportunidades adiciona a ação nova aprovada ao universo na
        # hora (mesmo caminho/teto do Radar) e dispara os fundamentos
        # dela — sem esperar a madrugada nem o trimestre. Só a
        # DESCOBERTA passa por aqui: reconciliada já está em `ativos`,
        # não conta no teto diário nem redispara fundamentos.
        _registrar_novatas_no_universo(cat_descoberta, agora_dt)

    cat_novatas = cat_reconciliadas + cat_descoberta
    todas.extend(cat_novatas)

    if tickers_lote is None:
        fila = (list(cat_novatas) if somente_reconciliacao
                else cat_populares + cat_opps + cat_novatas)
    else:
        solicitados = [str(t or "").strip().upper() for t in tickers_lote]
        fila = list(dict.fromkeys(t for t in solicitados if t in todas_originais))
    if not fila:
        # Fonte fora do ar não pode virar silêncio: sem a tabela do
        # Fundamentus não há garimpo, e o usuário precisa saber que a
        # varredura rodou parcial — não que "não havia oportunidade".
        if fundamentus_indisponivel:
            aviso = (
                "🤖 *AÇÕES — atualização de mercado*\n\n"
                "⚠️ *Fundamentus indisponível nesta rodada* — sem a tabela "
                "da fonte não há como garimpar oportunidades de ações. "
                "A próxima varredura tenta de novo."
            )
            digest = montar_digest(aviso, [], "acao")
            digest["fundamentus_indisponivel"] = True
            digest["reconciliacao"] = reconciliacao
            return [], digest, aba_base
        digest = montar_digest("", [], "acao")
        digest["reconciliacao"] = reconciliacao
        return [], digest, aba_base

    print(f"-> Fila de Ações: {fila}")

    batch_updates = []
    relatorio_fixas = []
    relatorio_opps = []
    relatorio_novatas = []
    relatorio_fixas_opps = []
    itens_individuais = []

    tentados = []
    falhas = []
    observacoes_capital = []
    for ticker in fila:
        if prazo_monotonic is not None and clock() >= prazo_monotonic:
            print("⏱️ Prazo do lote de ações atingido; mantendo o restante para o próximo ciclo.")
            break
        tentados.append(ticker)
        linha_idx = todas.index(ticker) + 2
        try:
            # 🟢 ALTERAÇÃO 3: Inserção do Sufixo da B3 para o Yahoo Finance (.SA)
            yf_info = yf.Ticker(f"{ticker}.SA").info or {}
            nome_novo = None
            if precisa_buscar_nome(ticker):
                nome_novo = registrar_nome_capturado(ticker, yf_info)
            macro_setor, sub_setor = classificar_setor_por_mapa(ticker, yf_info)
            setor = macro_setor

            fundamentus_ok = (not df.empty) and (ticker in df.index)
            f = {}
            if fundamentus_ok:
                f = df.loc[ticker]
                if isinstance(f, pd.DataFrame):
                    f = f.iloc[0]

            def _fund(col):
                return converter_numero(f.get(col)) if fundamentus_ok else float("nan")

            preco_yf = converter_numero(yf_info.get("currentPrice"))
            if not (eh_valido(preco_yf) and preco_yf > 0):
                preco_yf = converter_numero(yf_info.get("regularMarketPrice"))
            preco_fundamentus = _fund("Cotação")

            fator_especial = fator_cotacao(ticker) > 1
            dia = agora_dt.date()
            referencia = buscar_referencia_unitaria(ticker, dia) if fator_especial else None
            cotacao = validar_unidade(ticker, "YAHOO_FINANCE", preco_yf, dia, referencia)
            if cotacao.preco is None:
                alternativa = validar_unidade(
                    ticker, "FUNDAMENTUS", preco_fundamentus, dia, referencia
                )
                if alternativa.preco is not None or cotacao.bruto is None:
                    cotacao = alternativa
            preco = cotacao.preco
            if fator_especial:
                print(
                    f"unidade_cotacao ticker={ticker} coleta={dia} "
                    f"fonte={cotacao.fonte} bruto={cotacao.bruto} "
                    f"divisor={cotacao.divisor} unitario={preco} "
                    f"ref_data={referencia.data if referencia else None} "
                    f"ref_fonte={referencia.fonte if referencia else None} "
                    f"ref_preco={referencia.preco if referencia else None} "
                    f"status={cotacao.status}"
                )

            lpa_yf = converter_numero(yf_info.get("trailingEps"))
            vpa_yf = converter_numero(yf_info.get("bookValue"))
            if fator_especial:
                # O FATCOT prova a unidade da cotação, não a unidade
                # contábil do LPA/VPA retornado pelo Yahoo. Sem conciliar
                # os denominadores independentemente não calculamos nem
                # publicamos razões que podem ficar erradas em 100x.
                lpa_yf = vpa_yf = float("nan")
            pl = _fund("P/L")
            if not eh_valido(pl):
                pl = (
                    (preco / lpa_yf)
                    if (eh_valido(preco) and eh_valido(lpa_yf) and lpa_yf != 0)
                    else float("nan")
                )
            pvp = _fund("P/VP")
            if not eh_valido(pvp):
                pvp = (
                    (preco / vpa_yf)
                    if (eh_valido(preco) and eh_valido(vpa_yf) and vpa_yf != 0)
                    else float("nan")
                )
            roe = _fund("ROE")
            dy = _fund("Div.Yield")
            from services.capital_yahoo import observar
            obs_capital = observar(ticker, yf_info)
            if obs_capital:
                observacoes_capital.append(obs_capital)
            # AK:AL são espelhadas do Neon; E é legada.
            qtd_acoes = None
            p_ativo = _fund("P/Ativo")
            marg_bruta = _fund("Mrg Bruta")
            marg_ebit = _fund("Mrg Ebit")
            marg_liq = _fund("Mrg. Líq.")
            p_ebit = _fund("P/EBIT")
            ev_ebit = _fund("EV/EBIT")
            div_liq_patrimonio = _fund("Dív.Líq/ Patrim.")
            div_liq_ebit = divida_liquida_ebit_fundamentus(p_ebit, ev_ebit)
            psr = _fund("PSR")
            p_cap_giro = _fund("P/Cap.Giro")
            p_at_circ_liq = _fund("P/Ativ Circ.Liq")
            liq_corrente = _fund("Liq. Corr.")
            roa = converter_numero(yf_info.get("returnOnAssets"))
            roic = _fund("ROIC")
            cagr_rec_5a = _fund("Cresc. Rec.5a")
            liq_media = _fund("Liq.2meses")
            peg_ratio = converter_numero(yf_info.get("trailingPegRatio"))
            valor_mercado = converter_numero(yf_info.get("marketCap"))

            valores = {}
            if ticker in cat_novatas:
                valores["A"] = ticker
                valores["AJ"] = identidades_novas[ticker]["cnpj"]
                valores["AH"] = identidades_novas[ticker]["nome_emissor"]
            valores["B"] = setor
            if sub_setor and sub_setor != SETOR_PADRAO[1]:
                valores["AI"] = sub_setor
            if eh_valido(preco):
                valores["C"] = preco
            if eh_valido(dy):
                valores["D"] = dy
            if eh_valido(qtd_acoes):
                valores["E"] = qtd_acoes
            if eh_valido(pl):
                valores["F"] = pl
            if eh_valido(pvp):
                valores["G"] = pvp
            if fator_especial and eh_valido(preco):
                # A atualização validada não deixa razões antigas de
                # unidade incerta aparentarem estar atualizadas.
                if not eh_valido(pl):
                    valores["F"] = ""
                if not eh_valido(pvp):
                    valores["G"] = ""
            if eh_valido(p_ativo):
                valores["H"] = p_ativo
            if eh_valido(marg_bruta):
                valores["I"] = marg_bruta
            if eh_valido(marg_ebit):
                valores["J"] = marg_ebit
            if eh_valido(marg_liq):
                valores["K"] = marg_liq
            if eh_valido(p_ebit):
                valores["L"] = p_ebit
            if eh_valido(ev_ebit):
                valores["M"] = ev_ebit
            # N é dívida líquida/EBIT; O é dívida líquida/patrimônio.
            # Limpa N sem fonte válida: não carrega a cópia legada de O
            # nem grava zero sentinela. O preserva o comportamento atual.
            valores["N"] = div_liq_ebit if div_liq_ebit is not None else ""
            if eh_valido(div_liq_patrimonio):
                valores["O"] = div_liq_patrimonio
            if eh_valido(psr):
                valores["P"] = psr
            if eh_valido(p_cap_giro):
                valores["Q"] = p_cap_giro
            if eh_valido(p_at_circ_liq):
                valores["R"] = p_at_circ_liq
            if eh_valido(liq_corrente):
                valores["S"] = liq_corrente
            if eh_valido(roe):
                valores["T"] = roe
            if eh_valido(roa):
                valores["U"] = roa
            if eh_valido(roic):
                valores["V"] = roic
            if eh_valido(cagr_rec_5a):
                valores["Z"] = cagr_rec_5a
            if eh_valido(liq_media):
                valores["AB"] = liq_media
            if eh_valido(vpa_yf):
                valores["AC"] = vpa_yf
            if eh_valido(lpa_yf):
                valores["AD"] = lpa_yf
            if fator_especial and eh_valido(preco):
                valores["AC"] = ""
                valores["AD"] = ""
            if eh_valido(peg_ratio):
                valores["AE"] = peg_ratio
            if eh_valido(valor_mercado):
                valores["AF"] = valor_mercado
            # A coluna AG significa *última coleta de mercado*, não
            # "última resposta do Fundamentus" (mesma regra da coluna R
            # dos FIIs). Ação fora do Fundamentus (ex.: RAIZ55) com preço
            # válido do Yahoo atualizava o preço mas nunca carimbava, e a
            # auditoria da noturna a acusava ausente toda noite. Não
            # carimbamos ausência: sem preço válido de nenhuma das duas
            # fontes não há sucesso de coleta — mesmo com fundamentus_ok.
            if eh_valido(preco):
                valores["AG"] = f"OK {agora_sp}"
            # AH da novata é o nome do emissor da identidade FCA (acima);
            # o nome do Yahoo/cache só preenche quando não há identidade.
            if ticker not in nomes_planilha and "AH" not in valores:
                nome_gravar = nome_novo or nome_empresa(ticker, "acao")
                if nome_gravar:
                    valores["AH"] = nome_gravar

            for coluna, valor in valores.items():
                batch_updates.append(
                    {"range": f"{coluna}{linha_idx}", "values": [[valor]]}
                )

            # A escala da célula histórica não é comprovada. Evita
            # anunciar queda artificial de 99% na primeira correção.
            preco_velho = None if fator_especial else precos_antigos.get(ticker)
            preco_exib = preco if eh_valido(preco) else preco_velho
            p_v = None if fator_especial else (
                preco_velho if eh_valido(preco_velho) else preco_exib
            )
            pl_txt = f"{pl:.1f}" if eh_valido(pl) else "N/D"
            pvp_txt = f"{pvp:.2f}" if eh_valido(pvp) else "N/D"
            roe_txt = formatar_pct(roe)
            if eh_valido(preco_exib) and eh_valido(p_v):
                ico = "📈" if preco_exib > p_v else ("📉" if preco_exib < p_v else "➖")
                faixa_preco = f"R$ {p_v:.2f} ➔ R$ {preco_exib:.2f} {ico}"
            elif eh_valido(preco_exib):
                faixa_preco = f"R$ {preco_exib:.2f}"
            else:
                faixa_preco = "N/D"
            linha_ind = f"P/L: {pl_txt} | P/VP: {pvp_txt} | ROE: {roe_txt}"

            corpo = f"   {faixa_preco}\n   {linha_ind}"
            item = {"ticker": ticker, "corpo": corpo}
            itens_individuais.append(
                {
                    "ticker": ticker,
                    "texto": f"📌 *{ticker} — situação atual*\n{corpo}",
                }
            )
            if ticker in carteira_popular:
                ant = indicadores_antigos.get(ticker) or {}
                ja_estava_barato = eh_oportunidade_acao(
                    ant.get("pl"),
                    ant.get("pvp"),
                    ant.get("dy"),
                    ant.get("roe"),
                    ant.get("liquidez"),
                    ticker,
                    filtro_acao,
                )
                if ticker in opps_brutas and not ja_estava_barato:
                    relatorio_fixas_opps.append(item)
                else:
                    relatorio_fixas.append(item)
            elif ticker in opps_brutas:
                relatorio_opps.append(item)
            elif ticker in cat_novatas:
                relatorio_novatas.append(item)

            if fator_especial and not eh_valido(preco):
                falhas.append(ticker)
                print(f"   ⚠️ [PARCIAL] {ticker} sem cotação de unidade validada.")
            else:
                print(f"   ✅ [OK] {ticker} mapeado e processado.")
        except Exception as e:
            print(f"   ❌ [ERRO] Falha {ticker}: {e}")
            falhas.append(ticker)
            try:
                aba_logs = planilha.worksheet("BD_Logs")
                aba_logs.append_row([str(datetime.now(sp_tz)), f"Ações: {ticker}", str(e)])
            except Exception as log_error:
                print(f"   ⚠️ Não foi possível gravar o log: {log_error}")

            # --------------------------
        if pausa_entre_ativos:
            sleep(pausa_entre_ativos)

    if observacoes_capital:
        try:
            from services.capital_yahoo import persistir
            print(f"Capital Yahoo: {persistir(observacoes_capital)} tickers armazenados")
        except Exception as exc:
            print(f"⚠️ Capital Yahoo não persistido: {type(exc).__name__}")
    # --- MONTAGEM MODULAR COM SEPARADOR ---
    def _bloco(titulo, itens, alerta=False, tag=""):
        if not itens:
            return None
        agrupado = agrupar_linhas_por_empresa(itens, "acao")
        if alerta:
            agrupado = [f"🚨 *EM OPORTUNIDADE!* 🚨\n{bloco}" for bloco in agrupado]
        elif tag:
            agrupado = [f"🏭 {linha}" if not linha.startswith("🏭") else linha for linha in agrupado]
        return f"{titulo}\n" + "\n\n".join(agrupado)

    msg_blocos = ["🤖 *AÇÕES — atualização de mercado*"]
    if fundamentus_indisponivel:
        detalhe = (
            "a reconciliação de órfãs entrou mesmo assim, com preço do "
            "Yahoo; o garimpo de oportunidades ficou de fora."
            if cat_reconciliadas else
            "só a carteira popular com preço do Yahoo; o garimpo de "
            "oportunidades ficou de fora."
        )
        msg_blocos.append(
            "⚠️ *Fundamentus indisponível nesta rodada* — " + detalhe
            + " A próxima varredura tenta de novo."
        )
    vip = _bloco("🏆 *ALERTA VIP:*", relatorio_fixas_opps, alerta=True)
    if vip:
        msg_blocos.append(vip)
    pop = _bloco("📌 *CARTEIRA POPULAR:*", relatorio_fixas)
    if pop:
        msg_blocos.append(pop)
    opp = _bloco("🎯 *OPORTUNIDADES:*", relatorio_opps)
    if opp:
        msg_blocos.append(opp)
    nov = _bloco("🌟 *GARIMPADAS:*", relatorio_novatas)
    if nov:
        msg_blocos.append(nov)

    msg_out = "\n\n".join(msg_blocos) if (batch_updates or fundamentus_indisponivel) else ""
    tickers_digest = tickers_do_digest(fila)

    digest = montar_digest(msg_out, tickers_digest, "acao", itens_individuais)
    digest["tentados"] = tentados
    digest["falhas"] = falhas
    digest["fundamentus_indisponivel"] = fundamentus_indisponivel
    digest["reconciliacao"] = reconciliacao
    return batch_updates, digest, aba_base
