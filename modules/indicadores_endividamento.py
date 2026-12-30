"""Indicadores de endividamento derivados da mesma linha do Fundamentus."""

from modules.utils import converter_numero, eh_valido


def divida_liquida_ebit_fundamentus(p_ebit, ev_ebit):
    """Dívida líquida/EBIT = EV/EBIT - P/EBIT, em múltiplos.

    A relação vale para a metodologia do Fundamentus (EV = valor de
    mercado + dívida líquida), não para EV de provedores com outros ajustes.
    Exemplo conferido nos dados da própria fonte para VLID3:
    https://fundamentus.com.br/detalhes.php?papel=VLID3
    (3,76 - 3,44 = 0,32; dívida líquida/EBIT 113.665.000/352.459.000).
    Ambos os múltiplos são arredondados pela fonte a duas casas; o
    resultado é uma estimativa na mesma precisão, não um dado contábil
    com precisão adicional.

    Os múltiplos não podem faltar, ser não finitos ou ser zero (nessa
    fonte, zero não distingue EBIT indefinido de múltiplo válido).
    A diferença zero ou negativa é válida, por exemplo caixa líquido.
    """
    p_ebit = converter_numero(p_ebit)
    ev_ebit = converter_numero(ev_ebit)
    if not (eh_valido(p_ebit) and eh_valido(ev_ebit)):
        return None
    if p_ebit == 0 or ev_ebit == 0:
        return None
    razao = ev_ebit - p_ebit
    return round(razao, 2) if eh_valido(razao) else None
