"""Teste documental retrospectivo do piloto autorizado em 04/01/2027.

Não coleta cotações, não usa outbox, não envia Telegram. A data histórica
é apenas o corte documental. A CLI exige a janela real autorizada e usa
a mesma sessão PostgreSQL read-only do radar em sombra.
"""
from __future__ import annotations

from datetime import date, datetime, time
import json
from types import SimpleNamespace

from scripts.radar_intradiario import BRASILIA, _buscar_contexto, _session_factory

DIA_PILOTO = date(2027, 1, 4)
REFERENCIA = datetime(2026, 12, 30, 12, 8, 15, tzinfo=BRASILIA)
PROTOCOLO = "1423398"
_DRIVE_VERIFICADO = {"EXISTE_LIDO", "EXISTE_SEM_TEXTO", "EXISTE_NAO_LIDO"}
_STATUS_CONTEXTO = {"ENCONTRADO", "SEM_DOCUMENTO_CONHECIDO", "INCONCLUSIVO"}


def janela_autorizada(agora):
    if not isinstance(agora, datetime) or agora.tzinfo is None or agora.utcoffset() is None:
        return False
    local = agora.astimezone(BRASILIA)
    return local.date() == DIA_PILOTO and time(10, 15) <= local.time() < time(16, 55)


def _resumo(contexto):
    # Somente agregados e protocolo público conhecido. Nunca expor
    # metadados privados, URL de Drive, trecho, aviso ou exceção bruta.
    docs = contexto.get("documentos")
    if not isinstance(docs, list):
        docs = []
    docs = [d for d in docs if isinstance(d, dict)]
    alvo = [d for d in docs if d.get("id_origem") == PROTOCOLO]
    material = any(d.get("status_evidencia") == "TRECHO_MATERIAL" for d in alvo)
    drive = any(d.get("status_drive") in _DRIVE_VERIFICADO for d in alvo)
    lido = any(d.get("status_drive") == "EXISTE_LIDO" for d in alvo)
    completo = contexto.get("busca_completa") is True
    status = contexto.get("status")
    if not isinstance(status, str) or status not in _STATUS_CONTEXTO:
        status = "INCONCLUSIVO"
    return {
        "modo": "SMOKE_DOCUMENTAL_RETROSPECTIVO",
        "ticker": "TRXF11",
        "referencia_historica": REFERENCIA.isoformat(),
        "protocolo_publico_esperado": PROTOCOLO,
        "status_contexto": status,
        "busca_completa": completo,
        "documentos": len(docs),
        "protocolo_encontrado": bool(alvo),
        "protocolo_com_trecho_material": material,
        "protocolo_drive_verificado": drive,
        "protocolo_drive_lido": lido,
        "status": ("OK" if status == "ENCONTRADO" and completo and alvo and material and drive and lido
                   else "PARCIAL_DOCUMENTAL"),
    }


def executar_smoke(*, agora, session_factory, buscar=None):
    if not janela_autorizada(agora):
        return {"modo": "SMOKE_DOCUMENTAL_RETROSPECTIVO", "status": "FORA_PILOTO"}
    if buscar is None:
        from services.contexto_movimento import buscar_contexto_movimento
        buscar = buscar_contexto_movimento
    # Usar a mesma camada que suprime stdout/stderr/logs brutos de
    # dependências documentais. Nenhuma ocorrência/preço é criada.
    movimento = SimpleNamespace(ticker="TRXF11", classe="FII", cotado_em=REFERENCIA)
    contexto = _buscar_contexto(buscar, movimento, session_factory)
    return _resumo(contexto)


def main(*, relogio=None):
    agora = relogio() if relogio is not None else datetime.now(BRASILIA)
    if not janela_autorizada(agora):
        print(json.dumps({"modo": "SMOKE_DOCUMENTAL_RETROSPECTIVO", "status": "FORA_PILOTO"}))
        return 0
    try:
        resumo = executar_smoke(agora=agora, session_factory=_session_factory(False))
    except Exception:
        resumo = _resumo({"status": "INCONCLUSIVO", "busca_completa": False, "documentos": []})
    print(json.dumps(resumo, ensure_ascii=False))
    return 0 if resumo["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
