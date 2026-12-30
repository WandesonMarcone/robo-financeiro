"""Validação da unidade de cotação para instrumentos com FATCOT especial.

A série canônica de mercado (COTAHIST/BRAPI_LIST) é por unidade. No caso
RAIZ55, o COTAHIST de 16/12/2026 registra FATCOT=100: R$ 13,90 por 100
unidades, ou R$ 0,139 cada. A auditoria encontrou a planilha na escala
do lote e o mercado na escala unitária em oito pregões. Não inferimos
FATCOT a partir da magnitude de um preço ou do sufixo do ticker.

A convenção do provedor pode mudar. Para instrumentos explicitamente
documentados, confrontamos dois candidatos (bruto e bruto/FATCOT)
com um fechamento canônico recente; nunca dividimos simplesmente
por 100 um preço já unitário, nem usamos a própria planilha como prova.
Sem referência adequada, não publicamos a cotação como atualizada.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
import logging

logger = logging.getLogger(__name__)

# Manter apenas instrumentos e fatores comprovados pela B3.
# RAIZ55: COTAHIST_D16122026, mercado à vista, FATCOT=100.
FATORES_COTACAO = {"RAIZ55": 100}
FONTES_UNITARIAS = frozenset({"COTAHIST", "BRAPI_LIST"})
FONTES_COTACAO = frozenset({"YAHOO_FINANCE", "FUNDAMENTUS"})
MAX_IDADE_REFERENCIA_DIAS = 7
# Tolerância larga (até 4x) permite oscilação e feriados sem confundir
# candidatos separados pelo fator documentado 100. Não é filtro de
# variação diária; apenas evidência da unidade de medida.
TOLERANCIA_FATOR = 4.0


@dataclass(frozen=True)
class ReferenciaUnitaria:
    preco: float
    data: date
    fonte: str


@dataclass(frozen=True)
class CotacaoValidada:
    preco: float | None
    bruto: float | None
    fonte: str
    divisor: int | None
    referencia: ReferenciaUnitaria | None
    status: str


def fator_cotacao(ticker):
    return FATORES_COTACAO.get(str(ticker or "").strip().upper(), 1)


def _positivo(valor):
    try:
        numero = float(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    return numero if not isinstance(valor, bool) and isfinite(numero) and numero > 0 else None


def buscar_referencia_unitaria(ticker, dia, session_factory=None):
    """Busca fechamento unitário do próprio instrumento, inclusive D-1.

    Só consulta a tabela de mercado; não altera o banco, não chama API
    externa e não permite referências futuras ou mais antigas que 7 dias.
    Falha de banco não libera publicação de preço não verificado.
    """
    try:
        from sqlalchemy import text

        if session_factory is None:
            from pipeline_dados.conexao import obter_session_factory
            session_factory = obter_session_factory()
        with session_factory() as sessao:
            linha = sessao.execute(text("""
                SELECT fechamento, data_referencia, fonte
                  FROM mercado_cotacoes_eod
                 WHERE ticker=:ticker AND classe='ACAO'
                   AND data_referencia BETWEEN :inicio AND :fim
                   AND fonte IN ('COTAHIST', 'BRAPI_LIST')
                   AND fechamento > 0
                 ORDER BY data_referencia DESC
                 LIMIT 1
            """), {
                "ticker": ticker, "inicio": dia - timedelta(days=MAX_IDADE_REFERENCIA_DIAS),
                "fim": dia,
            }).first()
            if linha:
                preco = _positivo(linha[0])
                data_ref = date.fromisoformat(str(linha[1]))
                if preco is not None and linha[2] in FONTES_UNITARIAS:
                    return ReferenciaUnitaria(preco, data_ref, linha[2])
    except Exception as exc:
        logger.warning("referencia_unidade_indisponivel ticker=%s erro=%s",
                       ticker, type(exc).__name__)
    return None


def validar_unidade(ticker, fonte, bruto, dia, referencia=None):
    """Normaliza apenas fator conhecido; não altera instrumentos padrão.

    Referência serve para decidir unidade, não para substituir o preço
    atual por um fechamento velho. Cada resultado preserva evidência.
    """
    bruto = _positivo(bruto)
    if bruto is None:
        return CotacaoValidada(None, None, fonte, None, referencia, "SEM_COTACAO")
    fator = fator_cotacao(ticker)
    if fator == 1:
        return CotacaoValidada(bruto, bruto, fonte, 1, None, "UNIDADE_PADRAO")
    if fonte not in FONTES_COTACAO:
        return CotacaoValidada(None, bruto, fonte, None, referencia, "FONTE_NAO_VALIDADA")
    if (referencia is None or referencia.fonte not in FONTES_UNITARIAS
            or _positivo(referencia.preco) is None
            or not dia - timedelta(days=MAX_IDADE_REFERENCIA_DIAS) <= referencia.data <= dia):
        return CotacaoValidada(None, bruto, fonte, None, referencia, "SEM_REFERENCIA_RECENTE")

    candidatos = [(bruto, 1), (bruto / fator, fator)]
    plausiveis = [(preco, divisor) for preco, divisor in candidatos
                  if 1 / TOLERANCIA_FATOR <= preco / referencia.preco <= TOLERANCIA_FATOR]
    if len(plausiveis) != 1:
        return CotacaoValidada(None, bruto, fonte, None, referencia, "UNIDADE_INDETERMINADA")
    preco, divisor = plausiveis[0]
    return CotacaoValidada(preco, bruto, fonte, divisor, referencia, "VALIDADO")
