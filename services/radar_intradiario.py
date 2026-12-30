"""Piloto intradiário: cotações datadas, comparação EOD e outbox separada.

Não é feed em tempo real, não altera preços/rankings EOD nem envia Telegram.
O Yahoo pode atrasar ou deixar de fornecer horário; falhamos fechado.
Brapi autenticada é opcional e requer reserva de cota antes de cada chamada.
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from sqlalchemy import text

from modules.calendario_pregao import calendario_cobre, eh_dia_pregao, ultimo_pregao_antes
from services.unidade_cotacao import fator_cotacao, FONTES_UNITARIAS

FUSO = ZoneInfo("America/Sao_Paulo")
UTC = ZoneInfo("UTC")
CLASSES = ("ACAO", "FII", "ETF", "BDR")
WATCHLIST_PADRAO = (("FII", "TRXF11"),)
MAX_TICKERS = 5
LIMITE_PADRAO = Decimal("7.00")
MAX_IDADE_MINUTOS = 45
# Interseção conservadora das grades normal de março e novembro 2026
# (https://www.b3.com.br/pt_br/noticias/operacoes-8AA8D0CD9C709633019CC38376552862.htm
# e https://b3.com.br/pt_br/noticias/b3-ajusta-horarios-de-negociacao-de-acoes-e-derivativos-acompanhando-fim-do-horario-de-verao-nos-eua.htm).
# Não tenta cobrir o fechamento, os calls ou o after market.
INICIO_PADRAO, FIM_PADRAO = time(10, 15), time(16, 55)
CINZAS = {date(2026, 2, 18), date(2027, 2, 10)}
CAUTELA_EVENTO = "SEM_EVENTO_REGISTRADO_NAO_GARANTE_AUSENCIA"


@dataclass(frozen=True)
class CotacaoIntradiaria:
    ticker: str
    preco: Decimal
    cotado_em: datetime
    fechamento_anterior: Decimal
    moeda: str
    fonte: str
    variacao_fonte: Decimal | None = None


@dataclass(frozen=True)
class FechamentoAnterior:
    data: date
    preco: Decimal
    fonte: str


@dataclass(frozen=True)
class MovimentoIntradiario:
    chave: str
    ticker: str
    classe: str
    data_sessao: date
    observado_em: datetime
    cotado_em: datetime
    data_anterior: date
    fechamento_anterior: Decimal
    fonte_fechamento: str
    preco: Decimal
    variacao_percentual: Decimal
    direcao: str
    limite: Decimal
    fonte: str
    status_evento_corporativo: str = CAUTELA_EVENTO

    @property
    def atraso_minutos(self):
        return (self.observado_em - self.cotado_em).total_seconds() / 60


@dataclass
class ResultadoIntradiario:
    movimentos: list[MovimentoIntradiario] = field(default_factory=list)
    diagnosticos: list[dict] = field(default_factory=list)
    fora_janela: bool = False


class CotacaoInvalida(ValueError):
    """Código seguro para relatar falha, sem payload ou credenciais."""


def _numero(valor):
    try:
        n = Decimal(str(valor))
        if n.is_finite() and abs(n) < Decimal("1000000000000"):
            return n
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


def _positivo(valor):
    n = _numero(valor)
    return n if n is not None and n > 0 else None


def _instante(valor):
    try:
        if isinstance(valor, datetime):
            d = valor
        elif isinstance(valor, (int, float)) and not isinstance(valor, bool):
            d = datetime.fromtimestamp(valor, UTC)
        elif isinstance(valor, str):
            d = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        else:
            raise ValueError
        if d.tzinfo is None or d.utcoffset() is None:
            raise ValueError
        return d
    except (ValueError, OverflowError, TypeError, OSError) as exc:
        raise CotacaoInvalida("SEM_HORARIO_FONTE") from exc


def _ticker(ticker):
    ticker = str(ticker).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4,10}", ticker):
        raise ValueError("ticker inválido")
    return ticker


def validar_watchlist(watchlist):
    """Lista explícita (classe,ticker), máximo cinco; não varre mercado."""
    if isinstance(watchlist, (str, bytes)):
        raise ValueError("watchlist deve conter pares classe/ticker")
    itens = []
    for item in watchlist:
        if isinstance(item, str):
            item = item.split(":")
        if len(item) != 2:
            raise ValueError("watchlist deve conter pares classe/ticker")
        classe, ticker = str(item[0]).strip().upper(), _ticker(item[1])
        if classe not in CLASSES:
            raise ValueError("classe inválida")
        chave = (classe, ticker)
        if chave in itens or any(t == ticker for _, t in itens):
            raise ValueError("ticker duplicado na watchlist")
        itens.append(chave)
        if len(itens) > MAX_TICKERS:
            raise ValueError("piloto limitado a cinco tickers")
    if not itens:
        raise ValueError("watchlist vazia")
    return itens


def _janela(agora, inicio, fim):
    local = _instante(agora).astimezone(FUSO)
    dia = local.date()
    if not INICIO_PADRAO <= inicio < fim <= FIM_PADRAO:
        raise ValueError("janela deve ser subconjunto de 10:15-16:55")
    abertura = time(13) if dia in CINZAS else time(10)
    inicio_efetivo = max(inicio, time(13, 15)) if dia in CINZAS else inicio
    dentro = (calendario_cobre(dia) and eh_dia_pregao(dia)
              and inicio_efetivo <= local.time() < fim)
    return dentro, abertura, local


def _parse_cotacao(dados, ticker, simbolo_esperado, fonte):
    if not isinstance(dados, dict) or dados.get("symbol") != simbolo_esperado:
        raise CotacaoInvalida("SIMBOLO_DIVERGENTE")
    if dados.get("currency") != "BRL":
        raise CotacaoInvalida("MOEDA_DIVERGENTE")
    preco = _positivo(dados.get("regularMarketPrice"))
    anterior = _positivo(dados.get("regularMarketPreviousClose"))
    outro = _positivo(dados.get("previousClose"))
    if anterior is None:
        anterior = outro
    if preco is None or anterior is None:
        raise CotacaoInvalida("PRECO_OU_FECHAMENTO_FONTE_AUSENTE")
    if outro is not None and not _compatibilidade_fechamento(anterior, outro):
        raise CotacaoInvalida("FECHAMENTOS_FONTE_DIVERGENTES")
    if "regularMarketChangePercent" in dados:
        variacao = _numero(dados["regularMarketChangePercent"])
        if variacao is None:
            raise CotacaoInvalida("VARIACAO_FONTE_INVALIDA")
    else:
        variacao = None
    return CotacaoIntradiaria(ticker, preco, _instante(dados.get("regularMarketTime")),
                             anterior, "BRL", fonte, variacao)


def buscar_cotacao_yahoo(ticker, *, ticker_factory=None):
    """Uma consulta por papel; NÃO usa preço sem regularMarketTime."""
    ticker = _ticker(ticker)
    if ticker_factory is None:
        import yfinance
        ticker_factory = yfinance.Ticker
    simbolo = ticker + ".SA"
    return _parse_cotacao(ticker_factory(simbolo).info, ticker, simbolo,
                          "YAHOO_FINANCE_ATRASO_POSSIVEL")


def buscar_cotacao_brapi(ticker, *, token, reservar, abrir=None):
    """Opcional: exige reserva durável da cota compartilhada, sem retries.

    O chamador deve passar callback que use reservar_consulta de
    scripts.mercado_amplo_eod com a data atual. Não utiliza o token do
    ambiente implicitamente, nem faz consulta de lista pública.
    Fonte informa atraso de pelo menos 15 minutos:
    https://brapi.dev/faq/qual-a-diferenca-real-no-atraso-delay-dos-dados-entre-os-planos
    """
    ticker = _ticker(ticker)
    if not token or not callable(reservar):
        raise ValueError("BRAPI exige token explícito e reserva de cota")
    abrir = abrir or urllib.request.urlopen
    reservar()
    pedido = urllib.request.Request(
        "https://brapi.dev/api/quote/" + ticker,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    with abrir(pedido, timeout=20) as resposta:
        dados = json.load(resposta)
    itens = dados.get("results") if isinstance(dados, dict) else None
    if not isinstance(itens, list) or len(itens) != 1:
        raise CotacaoInvalida("COTACAO_BRAPI_AUSENTE")
    return _parse_cotacao(itens[0], ticker, ticker, "BRAPI_ATRASO_MINIMO_15MIN")


def _session_factory(session_factory):
    if session_factory is None:
        from pipeline_dados.conexao import obter_session_factory
        return obter_session_factory()
    return session_factory


def carregar_referencia_e_evento(classe, ticker, dia, session_factory=None):
    """Só D-1 exato, fonte unitária e carga EOD registrada; sem fallback.

    Bloqueia eventos corporativos já registrados e data-ex explícita
    ou data-com do pregão anterior. Ausência de linha não prova ausência.
    """
    anterior = ultimo_pregao_antes(dia)
    if not calendario_cobre(anterior):
        return None, "CALENDARIO_ANTERIOR_SEM_COBERTURA"
    factory = _session_factory(session_factory)
    parametros = {"classe": classe, "ticker": ticker, "dia": dia, "anterior": anterior}
    with factory() as sessao:
        linha = sessao.execute(text("""
            SELECT c.fechamento,c.fonte FROM mercado_cotacoes_eod c
            JOIN mercado_cargas_eod l ON l.data_referencia=c.data_referencia
                AND l.fonte=c.fonte
            WHERE c.ticker=:ticker AND c.classe=:classe
                AND c.data_referencia=:anterior AND l.cotacoes>0
                AND c.fonte IN ('COTAHIST','BRAPI_LIST') AND c.fechamento>0
            """), parametros).first()
        if not linha or linha[1] not in FONTES_UNITARIAS or not _positivo(linha[0]):
            return None, "SEM_FECHAMENTO_CANONICO_D1"
        ref = FechamentoAnterior(anterior, _positivo(linha[0]), linha[1])
        evento = sessao.execute(text("""
            SELECT 1 FROM eventos_corporativos_ativos
            WHERE ticker=:ticker AND classe=:classe
                AND data_referencia>:anterior AND data_referencia<=:dia LIMIT 1
            """), parametros).first()
        if evento:
            return ref, "EVENTO_CORPORATIVO_REGISTRADO"
        ex = sessao.execute(text("""
            SELECT 1 FROM proventos_ativos
            WHERE ticker=:ticker AND classe=:classe
                AND data_ex>:anterior AND data_ex<=:dia LIMIT 1
            """), parametros).first()
        if ex:
            return ref, "DATA_EX_REGISTRADA"
        com = sessao.execute(text("""
            SELECT 1 FROM conciliacoes_proventos_oficiais
            WHERE ticker=:ticker AND classe=:classe AND data_com=:anterior LIMIT 1
            """), parametros).first()
        if com:
            return ref, "DATA_COM_ANTERIOR_POSSIVEL_EX"
    return ref, CAUTELA_EVENTO


def _compatibilidade_fechamento(a, b):
    tolerancia = min(Decimal("0.01"), b * Decimal("0.001"))
    return abs(a - b) <= tolerancia


def _limite(valor):
    n = _numero(valor)
    if n is None or not Decimal("0.50") <= n <= Decimal("100"):
        raise ValueError("limite deve estar entre 0,50% e 100%")
    normalizado = n.quantize(Decimal("0.01"))
    if n != normalizado:
        raise ValueError("limite deve ter no máximo duas casas decimais")
    return normalizado


def _max_idade(valor):
    if not isinstance(valor, int) or isinstance(valor, bool) or not 15 <= valor <= 60:
        raise ValueError("idade máxima de cotação deve estar entre 15 e 60 minutos")
    return timedelta(minutes=valor)


def avaliar_movimento(classe, ticker, cotacao, referencia, *, agora,
                      limite=LIMITE_PADRAO, max_idade_minutos=MAX_IDADE_MINUTOS,
                      inicio=INICIO_PADRAO, fim=FIM_PADRAO):
    """Avaliação pura: (evento ou None, motivo legível), sem banco ou rede."""
    limite = _limite(limite)
    max_idade = _max_idade(max_idade_minutos)
    dentro, abertura, local = _janela(agora, inicio, fim)
    dia = local.date()
    if not dentro:
        return None, "FORA_JANELA"
    if fator_cotacao(ticker) != 1:
        return None, "UNIDADE_ESPECIAL_NAO_HABILITADA"
    if cotacao.ticker != ticker or cotacao.moeda != "BRL":
        return None, "SIMBOLO_OU_MOEDA_DIVERGENTE"
    if cotacao.fonte not in {"YAHOO_FINANCE_ATRASO_POSSIVEL", "BRAPI_ATRASO_MINIMO_15MIN"}:
        return None, "FONTE_NAO_HABILITADA"
    try:
        instante = _instante(cotacao.cotado_em).astimezone(FUSO)
    except CotacaoInvalida:
        return None, "SEM_HORARIO_FONTE"
    if instante > local:
        return None, "COTACAO_FUTURA"
    if instante.date() != dia or not abertura <= instante.time() < fim:
        return None, "COTACAO_FORA_SESSAO"
    if local - instante > max_idade:
        return None, "COTACAO_DESATUALIZADA"
    if (referencia is None or referencia.data != ultimo_pregao_antes(dia)
            or referencia.fonte not in FONTES_UNITARIAS):
        return None, "SEM_FECHAMENTO_CANONICO_D1"
    preco, antes, fonte_antes = (_positivo(cotacao.preco), _positivo(referencia.preco),
                                   _positivo(cotacao.fechamento_anterior))
    if preco is None or antes is None or fonte_antes is None:
        return None, "PRECO_INVALIDO"
    if not _compatibilidade_fechamento(fonte_antes, antes):
        return None, "FECHAMENTO_FONTE_DIVERGENTE_POSSIVEL_AJUSTE"
    variacao = (preco / antes - 1) * 100
    if cotacao.variacao_fonte is not None:
        informada = _numero(cotacao.variacao_fonte)
        if informada is None or abs(variacao - informada) > Decimal("0.25"):
            return None, "VARIACAO_FONTE_DIVERGENTE_POSSIVEL_AJUSTE"
    # Limite de armazenamento e alerta plausível; valores extremos merecem
    # validação manual da unidade em vez de alerta automático.
    if abs(variacao) >= Decimal("1000"):
        return None, "VARIACAO_EXTREMA_UNIDADE_INDETERMINADA"
    if abs(variacao) < limite:
        return None, "ABAIXO_LIMITE"
    direcao = "queda" if variacao < 0 else "alta"
    chave = f"{ticker}:{classe}:intradiario:{dia.isoformat()}:{direcao}:{limite}"
    return MovimentoIntradiario(chave, ticker, classe, dia, local, instante,
        referencia.data, antes, referencia.fonte, preco, variacao, direcao, limite,
        cotacao.fonte), "MOVIMENTO_VALIDADO"


def registrar_movimento(movimento, session_factory=None):
    """Reserva primeira ultrapassagem observada por chave; não envia nada."""
    factory = _session_factory(session_factory)
    m = movimento
    with factory() as sessao:
        r = sessao.execute(text("""
            INSERT INTO radar_intradiario_movimentos
            (chave,ticker,classe,data_sessao,observado_em,cotado_em,data_anterior,
             fechamento_anterior,fonte_fechamento,preco,variacao_percentual,
             direcao,limite,fonte,status_evento_corporativo,status_entrega)
            VALUES (:chave,:ticker,:classe,:data_sessao,:observado_em,:cotado_em,
                :data_anterior,:fechamento_anterior,:fonte_fechamento,:preco,
                :variacao_percentual,:direcao,:limite,:fonte,:status_evento_corporativo,
                'PENDENTE')
            ON CONFLICT DO NOTHING
        """), {**vars(m), "observado_em": m.observado_em.isoformat(),
               "cotado_em": m.cotado_em.isoformat(),
               "fechamento_anterior": str(m.fechamento_anterior), "preco": str(m.preco),
               "variacao_percentual": str(m.variacao_percentual), "limite": str(m.limite)})
        inserido = r.rowcount == 1
        sessao.commit()
    return inserido


def carregar_pendentes(*, agora=None, session_factory=None, watchlist=WATCHLIST_PADRAO,
                      limite=LIMITE_PADRAO, max_registros=10,
                      inicio=INICIO_PADRAO, fim=FIM_PADRAO):
    """Recupera PENDENTE da sessão atual antes da primeira reivindicação.

    Usa o registro original (não um preço diferente da próxima consulta).
    Nunca devolve eventos de outro pregão, watchlist ou limiar e nunca
    recupera EM_ENVIO, FALHA ou INCERTO. Sem alterações no banco.
    """
    agora = agora if agora is not None else datetime.now(FUSO)
    itens = validar_watchlist(watchlist)
    limite = _limite(limite)
    if not isinstance(max_registros, int) or isinstance(max_registros, bool) or not 1 <= max_registros <= 20:
        raise ValueError("recuperação limitada a 20 registros")
    dentro, _, local = _janela(agora, inicio, fim)
    if not dentro:
        return []
    parametros = {"dia": local.date(), "limite": str(limite), "max_registros": max_registros}
    filtros = []
    for i, (classe, ticker) in enumerate(itens):
        filtros.append(f"(classe=:c{i} AND ticker=:t{i})")
        parametros[f"c{i}"], parametros[f"t{i}"] = classe, ticker
    factory = _session_factory(session_factory)
    with factory() as sessao:
        linhas = sessao.execute(text("""
            SELECT chave,ticker,classe,data_sessao,observado_em,cotado_em,data_anterior,
                fechamento_anterior,fonte_fechamento,preco,variacao_percentual,direcao,
                limite,fonte,status_evento_corporativo
            FROM radar_intradiario_movimentos
            WHERE status_entrega='PENDENTE' AND data_sessao=:dia AND limite=:limite
                AND (""" + " OR ".join(filtros) + """)
            ORDER BY observado_em,chave LIMIT :max_registros
            """), parametros).mappings().all()
    def data_bruta(valor):
        return valor if isinstance(valor, date) else date.fromisoformat(str(valor))
    return [MovimentoIntradiario(
        chave=r["chave"], ticker=r["ticker"], classe=r["classe"],
        data_sessao=data_bruta(r["data_sessao"]),
        observado_em=_instante(r["observado_em"]).astimezone(FUSO),
        cotado_em=_instante(r["cotado_em"]).astimezone(FUSO),
        data_anterior=data_bruta(r["data_anterior"]),
        fechamento_anterior=Decimal(str(r["fechamento_anterior"])),
        fonte_fechamento=r["fonte_fechamento"], preco=Decimal(str(r["preco"])),
        variacao_percentual=Decimal(str(r["variacao_percentual"])),
        direcao=r["direcao"], limite=Decimal(str(r["limite"])).quantize(Decimal("0.01")),
        fonte=r["fonte"], status_evento_corporativo=r["status_evento_corporativo"])
        for r in linhas]


def resumo_pendencias_intradiarias(*, agora=None, session_factory=None, janela_dias=7):
    """Contagem operacional de pendências, inclusive envios incertos.

    Só lê os últimos 7 dias por padrão. EM_ENVIO há 10min ou mais indica
    reconciliação manual: jamais é autorização de reenvio automático.
    """
    if not isinstance(janela_dias, int) or isinstance(janela_dias, bool) or not 1 <= janela_dias <= 31:
        raise ValueError("janela de inspeção deve ter 1 a 31 dias")
    local = _instante(agora if agora is not None else datetime.now(FUSO)).astimezone(FUSO)
    factory = _session_factory(session_factory)
    resumo = {chave: 0 for chave in ("PENDENTE", "PENDENTE_ANTERIOR", "EM_ENVIO",
                                      "EM_ENVIO_ATRASADO", "FALHA", "INCERTO", "ENVIADO")}
    parametros = {"dia": local.date(), "inicio": local.date() - timedelta(days=janela_dias-1),
                  "atrasado": (local - timedelta(minutes=10)).astimezone(UTC).isoformat()}
    with factory() as sessao:
        linhas = sessao.execute(text("""
            SELECT status_entrega, COUNT(*) FROM radar_intradiario_movimentos
            WHERE data_sessao BETWEEN :inicio AND :dia GROUP BY status_entrega
            """), parametros).all()
        for status, qtd in linhas:
            if status in resumo:
                resumo[status] = int(qtd)
        resumo["PENDENTE_ANTERIOR"] = int(sessao.execute(text("""
            SELECT COUNT(*) FROM radar_intradiario_movimentos
            WHERE status_entrega='PENDENTE' AND data_sessao>=:inicio AND data_sessao<:dia
            """), parametros).scalar())
        comparacao = ("datetime(atualizado_em)<=datetime(:atrasado)"
                     if sessao.get_bind().dialect.name == "sqlite"
                     else "atualizado_em<=:atrasado")
        resumo["EM_ENVIO_ATRASADO"] = int(sessao.execute(text("""
            SELECT COUNT(*) FROM radar_intradiario_movimentos
            WHERE status_entrega='EM_ENVIO' AND data_sessao BETWEEN :inicio AND :dia
                AND """ + comparacao), parametros).scalar())
    return resumo


def reivindicar_entrega(chave, session_factory=None, *, contexto=None):
    """Claim atômico. EM_ENVIO abandonado NÃO é automaticamente repetido."""
    factory = _session_factory(session_factory)
    payload = json.dumps(contexto, ensure_ascii=False, default=str) if contexto is not None else None
    if payload is not None and len(payload.encode("utf-8")) > 32_000:
        raise ValueError("contexto excede 32 KB")
    with factory() as sessao:
        r = sessao.execute(text("""
            UPDATE radar_intradiario_movimentos
            SET status_entrega='EM_ENVIO', tentativas=tentativas+1,
                contexto_json=:contexto, atualizado_em=CURRENT_TIMESTAMP
            WHERE chave=:chave AND status_entrega='PENDENTE'
            """), {"chave": chave, "contexto": payload})
        reivindicado = r.rowcount == 1
        sessao.commit()
    return reivindicado


def finalizar_entrega(chave, status, session_factory=None):
    """Estado terminal explícito, sem novo envio em falha ou incerteza."""
    if status not in {"ENVIADO", "FALHA", "INCERTO"}:
        raise ValueError("estado final inválido")
    factory = _session_factory(session_factory)
    with factory() as sessao:
        r = sessao.execute(text("""
            UPDATE radar_intradiario_movimentos SET status_entrega=:status,
                atualizado_em=CURRENT_TIMESTAMP,
                entregue_em=CASE WHEN :foi_enviado THEN CURRENT_TIMESTAMP ELSE NULL END
            WHERE chave=:chave AND status_entrega='EM_ENVIO'
            """), {"status": status, "foi_enviado": status == "ENVIADO", "chave": chave})
        atualizado = r.rowcount == 1
        sessao.commit()
    return atualizado


def executar_radar_intradiario(*, agora=None, watchlist=WATCHLIST_PADRAO,
                              session_factory=None, obter_cotacao=None,
                              persistir=False, limite=LIMITE_PADRAO,
                              max_idade_minutos=MAX_IDADE_MINUTOS,
                              inicio=INICIO_PADRAO, fim=FIM_PADRAO):
    """Executa lista pequena; por padrão apenas leitura/sombra.

    Em sombra devolve candidatos (podem reaparecer noutra rodada, nenhum
    registro/entrega). Com persistir=True devolve apenas novos registros
    reservados. O chamador escolhe se e quando reivindicar uma entrega.
    """
    agora = agora if agora is not None else datetime.now(FUSO)
    itens = validar_watchlist(watchlist)
    limite = _limite(limite)
    _max_idade(max_idade_minutos)
    dentro, _, local = _janela(agora, inicio, fim)
    resultado = ResultadoIntradiario(fora_janela=not dentro)
    if not dentro:
        return resultado
    buscar = obter_cotacao or buscar_cotacao_yahoo
    for classe, ticker in itens:
        evento, motivo = None, "UNIDADE_ESPECIAL_NAO_HABILITADA"
        if fator_cotacao(ticker) == 1:
            try:
                referencia, status = carregar_referencia_e_evento(
                    classe, ticker, local.date(), session_factory)
            except Exception as exc:
                motivo = "ERRO_BASE_" + type(exc).__name__
            else:
                motivo = status
                if referencia is not None and status == CAUTELA_EVENTO:
                    try:
                        cotacao = buscar(ticker)
                        evento, motivo = avaliar_movimento(classe, ticker, cotacao,
                            referencia, agora=local, limite=limite,
                            max_idade_minutos=max_idade_minutos, inicio=inicio, fim=fim)
                    except CotacaoInvalida as exc:
                        motivo = str(exc)
                    except Exception as exc:
                        motivo = "ERRO_FONTE_" + type(exc).__name__
        if evento is not None:
            if persistir:
                try:
                    novo = registrar_movimento(evento, session_factory)
                except Exception as exc:
                    motivo = "ERRO_PERSISTENCIA_" + type(exc).__name__
                    novo = False
                if not novo and motivo == "MOVIMENTO_VALIDADO":
                    motivo = "DUPLICADO"
                if novo:
                    resultado.movimentos.append(evento)
            else:
                resultado.movimentos.append(evento)
        resultado.diagnosticos.append({"ticker": ticker, "classe": classe, "status": motivo})
    return resultado
