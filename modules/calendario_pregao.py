"""Calendário de pregões da B3 (dias sem negociação).

Fonte única para "hoje tem pregão?" no Radar, na noturna/EOD e nas
Oportunidades. Antes, cada caminho conhecia só sábado/domingo: no Natal
de 2026 o sistema gravou snapshot datado de 24 e 25/12 com preço
repetido, alertou em feriado e o Radar falhou seis vezes por "sem
pregão novo" (auditoria de 27/12/2026).

Proveniência (ofícios circulares oficiais da B3):
- 2026: Ofício Circular 003/2026-VNC (revoga o 054/2025-VNC) —
  https://www.b3.com.br/pt_br/noticias/calendario-de-negociacao-da-b3-confira-o-funcionamento-da-bolsa-em-2026.htm
- 2027: Ofício Circular 057/2026-VNC, de 17/11/2026.

Atualização anual: a B3 publica o calendário do ano seguinte por volta
de novembro. Ao sair o ofício novo, acrescentar o ano em
``FERIADOS_B3`` (só dias úteis sem negociação; feriado em fim de semana
não entra) e estender os testes. Quarta-feira de Cinzas TEM pregão
(abertura às 13h) e não entra na lista. Feriados municipais de São
Paulo (25/01 e 09/07) têm pregão normal desde 2022 e também não entram.

Ano fora da cobertura: ``eh_dia_pregao`` cai para seg–sex (comportamento
antigo) em vez de travar o sistema — mas isso é dívida visível:
``calendario_cobre`` permite conferir e o teste de cobertura trava o
ano corrente e o seguinte.
"""
from __future__ import annotations

from datetime import date, timedelta

FERIADOS_B3 = {
    # 2026 — Ofício Circular 003/2026-VNC.
    date(2026, 1, 1): "Confraternização Universal",
    date(2026, 2, 16): "Carnaval",
    date(2026, 2, 17): "Carnaval",
    date(2026, 4, 3): "Sexta-feira Santa",
    date(2026, 4, 21): "Tiradentes",
    date(2026, 5, 1): "Dia do Trabalho",
    date(2026, 6, 4): "Corpus Christi",
    date(2026, 9, 7): "Independência do Brasil",
    date(2026, 10, 12): "Nossa Senhora Aparecida",
    date(2026, 11, 2): "Finados",
    date(2026, 11, 20): "Dia Nacional de Zumbi e da Consciência Negra",
    date(2026, 12, 24): "Véspera de Natal (sem sessão de negociação)",
    date(2026, 12, 25): "Natal",
    date(2026, 12, 31): "Véspera de Ano Novo (sem sessão de negociação)",
    # 2027 — Ofício Circular 057/2026-VNC (01/05, 20/11 e 25/12 caem em
    # sábado e não afetam o pregão).
    date(2027, 1, 1): "Confraternização Universal",
    date(2027, 2, 8): "Carnaval",
    date(2027, 2, 9): "Carnaval",
    date(2027, 3, 26): "Sexta-feira Santa",
    date(2027, 4, 21): "Tiradentes",
    date(2027, 5, 27): "Corpus Christi",
    date(2027, 9, 7): "Independência do Brasil",
    date(2027, 10, 12): "Nossa Senhora Aparecida",
    date(2027, 11, 2): "Finados",
    date(2027, 11, 15): "Proclamação da República",
    date(2027, 12, 24): "Véspera de Natal (sem sessão de negociação)",
    date(2027, 12, 31): "Véspera de Ano Novo (sem sessão de negociação)",
}

ANOS_COBERTOS = frozenset(dia.year for dia in FERIADOS_B3)


def calendario_cobre(dia):
    """True se o ano de ``dia`` está na lista oficial mantida."""
    return dia.year in ANOS_COBERTOS


def motivo_sem_pregao(dia):
    """Por que não há pregão em ``dia``, ou None se há pregão."""
    if dia.weekday() >= 5:
        return "fim de semana"
    feriado = FERIADOS_B3.get(dia)
    if feriado:
        return f"feriado B3: {feriado}"
    return None


def eh_dia_pregao(dia):
    """True se a B3 tem sessão de negociação em ``dia``."""
    return motivo_sem_pregao(dia) is None


def ultimo_pregao_antes(dia):
    """Último dia com pregão estritamente antes de ``dia``."""
    candidato = dia - timedelta(days=1)
    while not eh_dia_pregao(candidato):
        candidato -= timedelta(days=1)
    return candidato


def ultimo_pregao_ate(dia):
    """Último dia com pregão em ``dia`` ou antes dele."""
    candidato = dia
    while not eh_dia_pregao(candidato):
        candidato -= timedelta(days=1)
    return candidato
