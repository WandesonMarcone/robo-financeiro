"""Endpoint público de resolução de logos por raiz (carteira consolidada).

GET /api/v1/logos/<ticker>?tipo=acao
Resposta: {"ticker", "raiz", "fonte", "logo_url", "drive_file_id"}.

Sem autenticação: só devolve URLs públicas de logo (miniatura do Drive ou
CDN do Logo.dev) e nunca expõe segredos. Qualquer falha vira ``logo_url``
null com HTTP 200 — a carteira mostra as iniciais do ticker nesse caso.
"""

import logging

from flask import Blueprint, jsonify, request

logger = logging.getLogger("robo.logo_api")

logo_api = Blueprint("logo_api", __name__)


@logo_api.route("/api/v1/logos/<ticker>", methods=["GET"])
def resolver_logo(ticker):
    tipo = (request.args.get("tipo") or "").strip()
    try:
        from services.logo_service import resolver_logo_raiz

        resultado = resolver_logo_raiz(ticker, tipo)
    except Exception:
        logger.exception("Falha ao resolver logo de %s", ticker)
        resultado = {
            "ticker": str(ticker or "").strip().upper(),
            "raiz": "",
            "fonte": None,
            "logo_url": None,
            "drive_file_id": None,
        }
    return jsonify(resultado), 200
