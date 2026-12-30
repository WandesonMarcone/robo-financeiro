import io
import pandas as pd
import yfinance as yf
from datetime import datetime
import time
import pytz
import config
from modules.identidade_fiis import ticker_vigente_fii, tickers_fiis_vigentes, identidade_fii_verificada
from modules.utils import (
    precisa_atualizar,
    get_request_with_retry,
    converter_numero,
    eh_valido,
    formatar_pct,
)
from modules.relatorio_mercado import (
    eh_oportunidade_fii,
    montar_digest,
    obter_carteira_popular,
    rotulo_ticker,
    tickers_do_digest,
)
from modules.resiliencia_planilha import executar_com_retentativa
from modules.taxonomia_fiis import EMOJI_MACRO_FII, MACROS_FII, classificar_fii, dados_linha_fii



def _selecionar_novos_fiis(candidatos, existentes, limite, agora_dt):
    """Faz rodízio dos FIIs qualificados ainda ausentes da lista oficial.

    O horário desloca a janela para que as rodadas do pregão não repitam sempre
    os mesmos tickers. Quando não houver candidato qualificado, retorna vazio.
    """
    novos = [str(t).strip().upper() for t in candidatos if str(t).strip().upper() not in set(existentes)]
    if not novos or limite <= 0:
        return []
    bloco = max(1, agora_dt.hour * 2 + agora_dt.minute // 30)
    inicio = (bloco * limite) % len(novos)
    return [novos[(inicio + i) % len(novos)] for i in range(min(limite, len(novos)))]

def _registrar_novatos_fiis_no_universo(novatos, agora_dt, session_factory=None,
                                       disparar=None):
    """Oportunidades também adiciona FII novo aprovado, como o Radar.

    ``novatos`` já passou na triagem do garimpo (``eh_oportunidade_fii``).
    A inserção usa o MESMO caminho do Radar
    (``adicionar_ativos_aprovados``): vínculo empresa↔ticker automático
    e teto diário compartilhado Radar+Oportunidades. Depois dispara a
    coleta de informes mensais (dados financeiros) na hora, sem esperar
    o dia 13; documentos/gerenciais entram na descoberta FNET seguinte
    (08:30) porque ela lê ``ativos``, e o snapshot EOD da noturna já
    cobre todos em ``ativos``. Nunca levanta exceção: falhar aqui não
    derruba o garimpo — o FII continua entrando pela planilha.
    """
    if not novatos:
        return {}
    try:
        if session_factory is None:
            from atualizador_documentos import SessionDB
            session_factory = SessionDB
        eventos = [{"ticker": ticker, "classe": "FII"} for ticker in novatos]
        with session_factory() as sessao:
            from services.radar_adicionar_ativos import (
                adicionar_ativos_aprovados,
            )
            resultado = adicionar_ativos_aprovados(
                sessao, eventos, agora_dt.date(), origem="OPORTUNIDADES")
        adicionados = [t["ticker"] for t in resultado.get("adicionados", [])]
        if adicionados:
            if disparar is None:
                from services.github_actions import disparar_informes_fiis
                disparar = disparar_informes_fiis
            ok, mensagem = disparar()
            print(f"oportunidades_fiis_novatos={adicionados} "
                  f"informes_disparo={'ok' if ok else 'pendente'}: {mensagem}")
        return resultado
    except Exception as exc:
        print(f"⚠️ Não foi possível registrar FIIs novatos no universo: {exc}")
        return {}


def rodar_garimpo_fiis(planilha, agora_dt, agora_sp, sp_tz, tickers_lote=None, pausa_entre_ativos=0, prazo_monotonic=None, clock=time.monotonic, sleep=time.sleep, limite_novatos=3, somente_reconciliacao=False):
    """Garimpo de FIIs + reconciliação planilha×``ativos``.

    ``limite_novatos`` é o teto de linhas novas por rodada, COMPARTILHADO
    entre reconciliação (órfãos já em ``ativos``, prioridade) e descoberta
    por oportunidade. O padrão (3) é o da rodada normal; o backfill
    manual (``scripts/reconciliar_planilha.py``) eleva só naquela
    execução. ``somente_reconciliacao`` restringe a fila aos órfãos
    reconciliados (sem populares/oportunidades/descoberta) — é o modo
    do backfill, para não escrever nada além das linhas que faltam.
    """
    print("🏢 [1/5] Iniciando varredura com Yahoo Finance e Fundamentus...")
    # Mesmo caminho das ações: abertura/leitura da BD_FIIs com
    # retentativa curta em erro transitório de conexão (17/12/2026).
    aba_fiis = executar_com_retentativa(
        lambda: planilha.worksheet("BD_FIIs"),
        "Abertura da aba BD_FIIs",
        sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
    )

    # Falha rápida: com o prazo já estourado, não vale gastar minutos buscando
    # o Fundamentus antes de desistir — esse tempo pertence à próxima fase.
    if prazo_monotonic is not None and clock() >= prazo_monotonic:
        print("⏱️ Prazo do lote de FIIs atingido antes de iniciar; mantendo para o próximo ciclo.")
        return [], montar_digest("", [], "fii"), aba_fiis

    # 1. INICIALIZAÇÃO BLINDADA (Evita o UnboundLocalError)
    fila_total = []
    oportunidades_gerais = []
    novatos_garimpados = []
    cat_opps = []
    
    fundamentus_indisponivel = False
    try:
        # Sem "www": o certificado TLS do Fundamentus só cobre o domínio raiz
        # (fundamentus.com.br). Usar "www" causa SSLCertVerificationError por
        # hostname mismatch. Ver correção segura sem desativar a validação SSL.
        url = "https://fundamentus.com.br/fii_resultado.php"
        headers = {'User-Agent': 'Mozilla/5.0'}
        response = get_request_with_retry(url, headers=headers)
        df = pd.read_html(io.StringIO(response.text), decimal=',', thousands='.')[0]
        df['Papel'] = df['Papel'].str.strip().str.upper()
        df = df.set_index('Papel')
        # converter_numero preserva o zero legítimo e transforma sentinelas ("-")
        # em NaN, permitindo distinguir ausência de dado de um valor real.
        for col in ['Cotação', 'P/VP', 'Dividend Yield', 'Liquidez', 'Vacância Média', 'Valor de Mercado', 'Qtd de imóveis']:
            if col in df.columns: df[col] = df[col].map(converter_numero)
    except Exception as e:
        print(f"⚠️ Fundamentus indisponível para FIIs: {e}")
        fundamentus_indisponivel = True
        df = pd.DataFrame()

    dados_planilha = executar_com_retentativa(
        aba_fiis.get_all_values,
        "Leitura da aba BD_FIIs",
        sleep=sleep, prazo_monotonic=prazo_monotonic, clock=clock,
    )
    tickers_planilha = []
    tickers_cadastrados = []
    linhas_por_ticker = {}
    mapa_atualizacao = {}
    precos_antigos = {}
    indicadores_antigos = {}
    classificacao_atual = {}

    for numero_linha, row in enumerate(dados_planilha[1:], start=2):
        if row and row[0].strip():
            t = row[0].strip().upper()
            tickers_cadastrados.append(t)
            if ticker_vigente_fii(t, agora_dt.date()) != t:
                # A linha antiga permanece intacta como histórico.
                continue
            if t in linhas_por_ticker:
                continue
            linhas_por_ticker[t] = numero_linha
            tickers_planilha.append(t)
            try:
                if len(row) > 3 and str(row[3]).strip():
                    raw_val = str(row[3]).replace('R$', '').replace('.', '').replace(',', '.').strip()
                    precos_antigos[t] = float(raw_val) if raw_val else 0.0
                else: precos_antigos[t] = 0.0
            except: precos_antigos[t] = 0.0
            mapa_atualizacao[t] = row[17] if len(row) > 17 else ""
            classificacao_atual[t] = (
                str(row[1]).strip() if len(row) > 1 else "",
                str(row[2]).strip() if len(row) > 2 else "",
            )
            indicadores_antigos[t] = {
                "pvp": converter_numero(row[5] if len(row) > 5 else None),
                "dy": converter_numero(row[6] if len(row) > 6 else None),
                "vacancia": converter_numero(row[7] if len(row) > 7 else None),
                "liquidez": converter_numero(row[12] if len(row) > 12 else None),
            } 

    tickers_vigentes = tickers_fiis_vigentes(tickers_cadastrados, agora_dt.date())
    sucessores_pendentes = set(tickers_vigentes) - set(tickers_planilha)

    carteira_popular = obter_carteira_popular("fii")
    cat_populares = [
        f for f in carteira_popular
        if f in tickers_planilha and precisa_atualizar(f, mapa_atualizacao, agora_dt, sp_tz)
    ]
    filtro_fii = (getattr(config, "FILTROS_FIXOS", {}) or {}).get("fii") or {}
    oportunidades_gerais = []
    novatos_garimpados = []

    # Reconciliação planilha×ativos: órfão já aprovado (em `ativos`, fora
    # da BD_FIIs — ex.: RZTR11) entra na fila de novatos SEM passar pelo
    # filtro de oportunidade, e mesmo sem Fundamentus (preço via Yahoo;
    # Tipo/Setor pela precedência de classificação existente — catálogo
    # verificado > segmento da fonte — e, sem evidência, N/D honesto,
    # nunca chutado). Como hoje, FII novato não exige identidade oficial.
    reconciliacao = {"orfaos": [], "sem_cotacao": [], "selecionadas": [],
                     "sem_identidade": [], "erro": None}
    cat_reconciliados = []
    if tickers_lote is None:
        from services.reconciliacao_planilha import buscar_orfaos
        consulta = buscar_orfaos("FII", tickers_planilha)
        reconciliacao["orfaos"] = consulta.get("orfaos") or []
        reconciliacao["sem_cotacao"] = consulta.get("sem_cotacao") or []
        reconciliacao["erro"] = consulta.get("erro")
        cat_reconciliados = [t for t in reconciliacao["orfaos"]
                              if t not in sucessores_pendentes][:max(0, limite_novatos)]
        reconciliacao["selecionadas"] = list(cat_reconciliados)
        print(f"reconciliacao_fiis=selecionadas:{cat_reconciliados} "
              f"orfaos:{len(reconciliacao['orfaos'])} "
              f"sem_cotacao:{reconciliacao['sem_cotacao']} "
              f"erro:{reconciliacao['erro']}")

    if not df.empty:
        oportunidades_gerais = [
            papel for papel, linha in df.iterrows()
            if ticker_vigente_fii(papel, agora_dt.date()) == papel
            and eh_oportunidade_fii(
                linha.get("P/VP"),
                linha.get("Dividend Yield"),
                linha.get("Liquidez"),
                linha.get("Vacância Média"),
                filtro_fii,
            )
        ]
        oportunidades_gerais = df.loc[oportunidades_gerais].sort_values(
            by="Liquidez", ascending=False
        ).index.tolist() if oportunidades_gerais else []
        limite_opp = getattr(config, "OPORTUNIDADES_LIMITE", 8)
        cat_opps = [
            o for o in oportunidades_gerais
            if o in tickers_planilha and o not in cat_populares
            and precisa_atualizar(o, mapa_atualizacao, agora_dt, sp_tz)
        ][:limite_opp]
        # Descoberta só preenche as vagas que a reconciliação deixou do
        # teto compartilhado de novatos/rodada.
        vagas_descoberta = max(0, limite_novatos - len(cat_reconciliados))
        novatos_garimpados = (
            _selecionar_novos_fiis(
                oportunidades_gerais,
                tickers_vigentes + cat_reconciliados,
                limite=vagas_descoberta,
                agora_dt=agora_dt,
            )
            if vagas_descoberta > 0 and not somente_reconciliacao else []
        )
    else:
        cat_opps = []

    if tickers_lote is None:
        # Oportunidades adiciona o FII novo aprovado ao universo na
        # hora (mesmo caminho/teto do Radar) e dispara os informes dele.
        # Só a DESCOBERTA passa por aqui: reconciliado já está em
        # `ativos`, não conta no teto diário nem redispara informes.
        _registrar_novatos_fiis_no_universo(novatos_garimpados, agora_dt)
        # O sucessor é um fundo já acompanhado; incluir também nas
        # rodadas sem lote explícito, independentemente das oportunidades.
        candidatos = sorted(sucessores_pendentes) + (
            list(cat_reconciliados) if somente_reconciliacao
            else cat_populares + cat_opps + cat_reconciliados + novatos_garimpados
        )
        fila_total = list(dict.fromkeys(candidatos))
    else:
        solicitados = tickers_fiis_vigentes(tickers_lote, agora_dt.date())
        # Um sucessor comprovado é o mesmo fundo já acompanhado; não depende
        # de passar pelo filtro de oportunidade nem consome vaga de novato.
        fila_total = [t for t in solicitados if t in tickers_vigentes]
    print(f"DEBUG: Tamanho da fila para varredura: {len(fila_total)}")
    
    if not fila_total:
        # Fonte fora do ar não pode virar silêncio: o usuário precisa saber
        # que a varredura rodou parcial, não que "não havia oportunidade".
        if fundamentus_indisponivel:
            aviso = (
                "🏢 *FIIs — atualização de mercado*\n\n"
                "⚠️ *Fundamentus indisponível nesta rodada* — sem a tabela "
                "da fonte não há como garimpar oportunidades de FIIs. "
                "A próxima varredura tenta de novo."
            )
            digest = montar_digest(aviso, [], "fii")
            digest["fundamentus_indisponivel"] = True
            digest["reconciliacao"] = reconciliacao
            return [], digest, aba_fiis
        digest = montar_digest("", [], "fii")
        digest["reconciliacao"] = reconciliacao
        return [], digest, aba_fiis

    # Consulta automática de segmento somente quando a tabela principal não o fornece.
    # A fonte é carregada uma vez por lote e não por ticker.
    segmentos_automaticos = {}
    if not df.empty and "Segmento" not in getattr(df, "columns", []):
        try:
            from services.taxonomia_fiis_automatica import segmentos_fundamentus
            segmentos_automaticos = segmentos_fundamentus()
        except Exception:
            segmentos_automaticos = {}

    try:
        from services.taxonomia_fiis_automatica import (
            _tickers_manualmente_bloqueados,
        )
        bloqueados_manuais = _tickers_manualmente_bloqueados()
    except Exception:
        bloqueados_manuais = set()

    batch_updates = []
    relatorio_fixas = []
    relatorio_opps = []
    relatorio_fixas_opps = []
    itens_individuais = []
    proxima_linha_vazia = len(dados_planilha) + 1 

    tentados = []
    falhas = []
    for ticker in fila_total:
        if prazo_monotonic is not None and clock() >= prazo_monotonic:
            print("⏱️ Prazo do lote de FIIs atingido; mantendo o restante para o próximo ciclo.")
            break
        tentados.append(ticker)
        try:
            yf_info = yf.Ticker(f"{ticker}.SA").info or {}
            preco_yf = converter_numero(yf_info.get('currentPrice'))
            if not eh_valido(preco_yf):
                preco_yf = converter_numero(yf_info.get('regularMarketPrice'))
            # Preço zero não é cota válida: trata como ausência.
            if not (eh_valido(preco_yf) and preco_yf > 0):
                preco_yf = None

            fundamentus_ok = (not df.empty) and (ticker in df.index)
            f = {}
            if fundamentus_ok:
                f = df.loc[ticker]
                if isinstance(f, pd.DataFrame): f = f.iloc[0]

            def _fund(col):
                # Só confia no Fundamentus quando a linha do ticker existe; caso
                # contrário devolve NaN para que o valor anterior seja preservado.
                return converter_numero(f.get(col)) if fundamentus_ok else float('nan')

            preco_fundamentus = _fund('Cotação')
            if not (eh_valido(preco_fundamentus) and preco_fundamentus > 0):
                preco_fundamentus = None
            preco = preco_yf if preco_yf is not None else preco_fundamentus

            pvp = _fund('P/VP')
            if not (eh_valido(pvp) and pvp > 0):
                pvp = float('nan')  # P/VP zero/nulo indica ausência, não um valor.
            dy = _fund('Dividend Yield')            # DY 0 é legítimo (fundo sem distribuição)
            liquidez = _fund('Liquidez')            # Liquidez 0 é legítima
            valor_mercado = _fund('Valor de Mercado')
            qtd_imoveis = _fund('Qtd de imóveis')   # 0 imóveis é legítimo
            vacancia_fund = _fund('Vacância Média') # Vacância 0 é legítima
            segmento_fund = f.get('Segmento') if fundamentus_ok else None
            if not isinstance(segmento_fund, str) or segmento_fund.strip() in ('', '-'):
                segmento_fund = segmentos_automaticos.get(ticker)

            if isinstance(segmento_fund, str) and segmento_fund.strip() not in ('', '-'):
                setor = segmento_fund.strip()
            else:
                setor = None

            ticker_novo = ticker not in tickers_planilha
            if ticker in sucessores_pendentes and not eh_valido(preco):
                # Não criar a linha atual nem reaproveitar cotação do código antigo.
                falhas.append(ticker)
                print(f"⚠️ Sucessor {ticker} ainda sem cotação válida.")
                continue
            # Tipo/Segmento são descritivos (write-once): o segmento do
            # Fundamentus NÃO reescreve B/C de quem já está classificado —
            # era isso que revertia correção manual e marcava papel como
            # tijolo ("Multicategoria"/"Logística" são segmento de atuação,
            # não mandato). Precedência: B/C válido existente > catálogo
            # verificado > rótulo de mandato da fonte. Sem evidência, N/D.
            tipo_atual, segmento_atual = classificacao_atual.get(ticker, ("", ""))
            try:
                from services.taxonomia_fiis_automatica import (
                    CLASSIFICACOES_FII_VERIFICADAS,
                )
                verificada = CLASSIFICACOES_FII_VERIFICADAS.get(ticker)
            except Exception:
                verificada = None
            gravar_classificacao = False
            if ticker in bloqueados_manuais and tipo_atual in MACROS_FII:
                _t, tipo, segmento = dados_linha_fii(
                    [ticker, tipo_atual, segmento_atual])
            elif verificada and (tipo_atual, segmento_atual) != verificada:
                tipo, segmento = verificada
                gravar_classificacao = True
            elif tipo_atual in MACROS_FII and segmento_atual.upper() not in (
                    "", "N/D", "N/A", "NA", "-", "NAN", "NONE", "NULL"):
                _t, tipo, segmento = dados_linha_fii(
                    [ticker, tipo_atual, segmento_atual])
            elif setor or ticker_novo:
                tipo, segmento, _emoji = classificar_fii(setor or "", ticker)
                gravar_classificacao = True
            else:
                tipo, segmento = None, None
            emoji = EMOJI_MACRO_FII.get(tipo, "🏢")

            vacancia = vacancia_fund
            # Fundamentus não fornece a lista de inquilinos. Não apagamos o
            # valor anterior da planilha enquanto não houver fonte oficial.
            inquilinos_planilha = None

            # Indicadores derivados: só calculados quando as entradas são válidas,
            # evitando gravar zeros/lixos provenientes de falha de fonte.
            vpa = (preco / pvp) if (eh_valido(preco) and eh_valido(pvp) and pvp > 0) else float('nan')
            numero_cotas = (valor_mercado / preco) if (eh_valido(valor_mercado) and eh_valido(preco) and preco > 0) else float('nan')
            media_div_mensal = (preco * dy) / 12 if (eh_valido(preco) and eh_valido(dy)) else float('nan')
            lucro_12m = valor_mercado * dy if (eh_valido(valor_mercado) and eh_valido(dy)) else float('nan')

            if ticker in tickers_planilha:
                linha_idx = linhas_por_ticker[ticker]
            else:
                linha_idx = proxima_linha_vazia

            # =========================================================================
            # 🗺️ GRAVAÇÃO CÉLULA A CÉLULA (A até R): somente indicadores válidos são
            # enviados. Campos inválidos são OMITIDOS, preservando o dado já existente.
            # =========================================================================
            valores = {}
            if ticker_novo:
                valores['A'] = ticker                 # Cria a linha do novo fundo
            if gravar_classificacao and tipo is not None:
                valores['B'] = tipo
            if gravar_classificacao and segmento is not None:
                valores['C'] = segmento
            if eh_valido(preco): valores['D'] = preco
            if eh_valido(numero_cotas): valores['E'] = numero_cotas
            if eh_valido(pvp): valores['F'] = pvp
            if eh_valido(dy): valores['G'] = dy
            if eh_valido(vacancia): valores['H'] = vacancia
            if eh_valido(qtd_imoveis): valores['I'] = qtd_imoveis
            if inquilinos_planilha: valores['J'] = inquilinos_planilha
            if ticker_novo:
                valores['K'] = "Pendente de IA"
                valores['L'] = "Pendente de IA"
            if eh_valido(liquidez): valores['M'] = liquidez
            if eh_valido(valor_mercado): valores['N'] = valor_mercado
            if eh_valido(vpa): valores['O'] = vpa
            if eh_valido(lucro_12m): valores['P'] = lucro_12m
            if eh_valido(media_div_mensal): valores['Q'] = media_div_mensal
            # A coluna R significa *última coleta de mercado*, não "última
            # resposta do Fundamentus". Antes, uma coleta válida pelo Yahoo
            # atualizava preço mas deixava a data antiga quando o Fundamentus
            # oscilava, fazendo o painel acusar falsamente um FII desatualizado.
            # Não carimbamos ausência: é exigido ao menos preço válido de uma
            # das duas fontes para declarar sucesso da coleta.
            if eh_valido(preco): valores['R'] = f"OK {agora_sp}"

            for coluna, valor in valores.items():
                batch_updates.append({'range': f'{coluna}{linha_idx}', 'values': [[valor]]})

            if ticker_novo:
                # Se a planilha tem coluna de CNPJ, a identidade vem do fato
                # relevante, nunca da similaridade do nome do fundo.
                identidade = identidade_fii_verificada(ticker)
                if identidade:
                    coluna_cnpj = next((i for i, c in enumerate(dados_planilha[0], start=1)
                                       if str(c).strip().upper() == "CNPJ"), None)
                    if coluna_cnpj:
                        from gspread.utils import rowcol_to_a1
                        batch_updates.append({
                            'range': rowcol_to_a1(linha_idx, coluna_cnpj),
                            'values': [[identidade[2]]],
                        })
                proxima_linha_vazia += 1

            preco_velho = precos_antigos.get(ticker, 0.0)
            preco_exib = preco if eh_valido(preco) else preco_velho
            tipo_exib = tipo if tipo else "N/D"
            # Fonte fora do ar: exibe o indicador da última coleta gravado
            # na planilha em vez de N/D — o aviso no topo da mensagem diz
            # que P/VP/DY são da rodada anterior. Nada é regravado a partir
            # do valor antigo (as células só recebem dado fresco válido).
            ant_exib = indicadores_antigos.get(ticker) or {}
            pvp_exib = pvp if eh_valido(pvp) else ant_exib.get("pvp")
            dy_exib = dy if eh_valido(dy) else ant_exib.get("dy")
            pvp_txt = f"{pvp_exib:.2f}" if eh_valido(pvp_exib) else "N/D"
            dy_txt = formatar_pct(dy_exib)
            icone_variacao = "📈" if preco_exib > preco_velho else ("📉" if preco_exib < preco_velho else "➖")
            txt_vacancia = f" | 🏚️ Vacância: {formatar_pct(vacancia)}" if (tipo == "Tijolo" and eh_valido(vacancia)) else ""

            rotulo = rotulo_ticker(ticker, "fii")
            texto_ind = (
                f"{emoji} *{rotulo}* ({tipo_exib})\n"
                f"   R$ {preco_velho:.2f} ➔ R$ {preco_exib:.2f} {icone_variacao}\n"
                f"   P/VP: {pvp_txt} | DY: {dy_txt}{txt_vacancia}"
            )
            itens_individuais.append(
                {
                    "ticker": ticker,
                    "texto": f"📌 *{ticker} — situação atual*\n{texto_ind}",
                }
            )
            if ticker in novatos_garimpados or ticker in cat_reconciliados:
                relatorio_opps.append(f"{emoji} *{rotulo}* ({tipo_exib})\n   R$ {preco_exib:.2f}\n   P/VP: {pvp_txt} | DY: {dy_txt}{txt_vacancia}")
            elif ticker in carteira_popular:
                texto_ativo = f"{emoji} *{rotulo}* ({tipo_exib})\n   R$ {preco_velho:.2f} ➔ R$ {preco_exib:.2f} {icone_variacao}\n   P/VP: {pvp_txt} | DY: {dy_txt}{txt_vacancia}"
                ant = indicadores_antigos.get(ticker) or {}
                ja_estava_barato = eh_oportunidade_fii(
                    ant.get("pvp"),
                    ant.get("dy"),
                    ant.get("liquidez"),
                    ant.get("vacancia"),
                    filtro_fii,
                )
                if ticker in oportunidades_gerais and not ja_estava_barato:
                    relatorio_fixas_opps.append(f"🚨 *{rotulo} ENTROU EM DESCONTO!* 🚨\n   {texto_ativo}")
                else:
                    relatorio_fixas.append(texto_ativo)
            elif ticker in oportunidades_gerais:
                relatorio_opps.append(f"{emoji} *{rotulo}* ({tipo_exib})\n   R$ {preco_exib:.2f}\n   P/VP: {pvp_txt} | DY: {dy_txt}{txt_vacancia}")

            print(f"   ✅ [OK] {ticker} mapeado e processado.")
        except Exception as e:
            print(f"   ❌ [ERRO] Falha {ticker}: {e}")
            falhas.append(ticker)
            try:
                aba_logs = planilha.worksheet("BD_Logs")
                aba_logs.append_row([str(datetime.now(sp_tz)), f"Ações: {ticker}", str(e)])
            except Exception as log_error:
                print(f"   ⚠️ Não foi possível gravar o log: {log_error}")

        if pausa_entre_ativos:
            sleep(pausa_entre_ativos)

    msg_blocos = ["🏢 *FIIs — atualização de mercado*"]
    if fundamentus_indisponivel:
        detalhe = (
            "a reconciliação de órfãos entrou mesmo assim, com preço pelo "
            "Yahoo; P/VP e DY são os da última coleta, e o garimpo de "
            "oportunidades ficou de fora."
            if cat_reconciliados else
            "preço pelo Yahoo; P/VP e DY são os da última coleta, e o "
            "garimpo de oportunidades ficou de fora."
        )
        msg_blocos.append(
            "⚠️ *Fundamentus indisponível nesta rodada* — " + detalhe
            + " A próxima varredura tenta de novo."
        )
    if relatorio_fixas_opps: msg_blocos.append("🏆 *ALERTA VIP:*\n" + "\n\n".join(relatorio_fixas_opps))
    if relatorio_fixas: msg_blocos.append("📌 *CARTEIRA POPULAR:*\n" + "\n\n".join(relatorio_fixas))
    if relatorio_opps: msg_blocos.append("🎯 *TOP OPORTUNIDADES:*\n" + "\n\n".join(relatorio_opps))
    tickers_digest = tickers_do_digest(fila_total)
    msg_out = "\n\n".join(msg_blocos) if (batch_updates or fundamentus_indisponivel) else ""

    digest = montar_digest(msg_out, tickers_digest, "fii", itens_individuais)
    digest["tentados"] = tentados
    digest["falhas"] = falhas
    digest["fundamentus_indisponivel"] = fundamentus_indisponivel
    digest["reconciliacao"] = reconciliacao
    return batch_updates, digest, aba_fiis
