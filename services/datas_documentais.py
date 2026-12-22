"""Datas civis da fonte e instantes de operação têm semânticas diferentes."""
from datetime import date, datetime, timezone
import re
import unicodedata
from zoneinfo import ZoneInfo

BRASILIA = ZoneInfo("America/Sao_Paulo")


def agora():
    return datetime.now(timezone.utc)


def hoje():
    return datetime.now(BRASILIA).date()


def data_fonte(valor):
    """Retorna (dia local, instante UTC). Nunca cria meia-noite artificial."""
    if not valor:
        return None, None
    if isinstance(valor, datetime):
        instante = valor
    elif isinstance(valor, date):
        return valor, None
    else:
        texto = re.sub(r"\s+", " ", str(valor).strip())
        if re.fullmatch(r"\d{2}[-/]\d{2}[-/]\d{4}.*", texto):
            texto = texto[6:10] + '-' + texto[3:5] + '-' + texto[:2] + texto[10:]
        try:
            if len(texto) == 10:
                return date.fromisoformat(texto), None
            instante = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            return None, None
    if instante.tzinfo is None:
        instante = instante.replace(tzinfo=BRASILIA)
    return instante.astimezone(BRASILIA).date(), instante.astimezone(timezone.utc)


def coluna_data(campos, *alternativas):
    def chave(valor):
        return re.sub('[^a-z0-9]', '', unicodedata.normalize('NFD', valor.lower()))
    nomes = {chave(c): c for c in campos}
    return next((nomes[chave(n)] for n in alternativas if chave(n) in nomes), None)
