"""Fila de updates do Telegram: webhook rápido, processo em background.

Auditoria de segurança 15/12/2026, item (f): antes o webhook processava o
update de forma síncrona (inclusive IA com provedores em sequência), então
uma ação demorada travava a requisição HTTP; e qualquer falha interna ainda
devolvia HTTP 200, perdendo a ação recebida sem chance de retry.

Desenho desta etapa (parcial, segura):

* o webhook só valida, registra o ``update_id`` e enfileira — responde 200
  em seguida, sem esperar handler/IA;
* um único worker processa em ordem (preserva a ordem do formulário de
  cadastro e evita concorrência entre handlers);
* ``update_id`` repetido (retry do Telegram) é reconhecido e ignorado —
  idempotência na entrega, sem reexecutar a ação;
* fila cheia devolve "cheia" para o webhook responder 503: aí o Telegram
  tenta de novo depois, e como o id só é marcado quando aceito, a nova
  tentativa pode entrar;
* falha de handler é registrada em log com o ``update_id`` e o id continua
  marcado: reexecutar automaticamente poderia duplicar efeito parcial
  (ex.: aprovar cadastro e falhar ao avisar). Não há retry cego.

Limite conhecido / próximo passo (decisão separada): a fila e o registro de
ids vivem na memória do processo. Se o Render reiniciar com updates na fila,
eles se perdem (hoje, com o processamento síncrono, um restart no meio do
handler também perde/duplica). A correção completa é uma caixa de entrada
durável no Neon (tabela ``telegram_updates`` com ``update_id`` único,
payload, status RECEBIDO/PROCESSANDO/CONCLUIDO/FALHA, retomada no boot só
dos RECEBIDOS nunca reivindicados e FALHA para revisão dos interrompidos),
com retenção curta do payload por conter dado pessoal. Isso exige migration
aplicada em produção e decisão do dono; não entra nesta PR.
"""

import logging
import queue
import threading
from collections import OrderedDict

logger = logging.getLogger("robo.fila_updates")

ACEITO = "aceito"
DUPLICADO = "duplicado"
CHEIA = "cheia"

_TAMANHO_FILA_PADRAO = 200
_IDS_LEMBRADOS_PADRAO = 2000


class FilaUpdatesTelegram:
    """Fila serial com deduplicação por ``update_id`` (memória do processo)."""

    def __init__(
        self,
        processar,
        tamanho_maximo=_TAMANHO_FILA_PADRAO,
        ids_lembrados=_IDS_LEMBRADOS_PADRAO,
    ):
        self._processar = processar
        self._fila = queue.Queue(maxsize=max(1, int(tamanho_maximo)))
        self._ids_lembrados = max(1, int(ids_lembrados))
        self._vistos = OrderedDict()
        self._lock = threading.Lock()
        self._worker = None

    def enfileirar(self, update_id, update):
        """Tenta aceitar o update; retorna ACEITO, DUPLICADO ou CHEIA.

        Sem ``update_id`` não há como deduplicar: aceita (comportamento
        anterior) em vez de descartar a ação.
        """
        with self._lock:
            if update_id is not None and update_id in self._vistos:
                return DUPLICADO
            try:
                self._fila.put_nowait((update_id, update))
            except queue.Full:
                # Não marca o id: o retry do Telegram (após o 503) precisa
                # poder entrar quando houver espaço.
                return CHEIA
            if update_id is not None:
                self._vistos[update_id] = True
                while len(self._vistos) > self._ids_lembrados:
                    self._vistos.popitem(last=False)
        self._garantir_worker()
        return ACEITO

    def _garantir_worker(self):
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._trabalhar, name="telegram-updates", daemon=True
            )
            self._worker.start()

    def _trabalhar(self):
        while True:
            update_id, update = self._fila.get()
            try:
                self._processar(update)
            except Exception:
                # Sem retry automático: efeito parcial + reexecução pode
                # duplicar a ação. O registro permite revisão manual.
                logger.exception(
                    "TELEGRAM - falha ao processar update_id=%s em background",
                    update_id,
                )
            finally:
                self._fila.task_done()

    def aguardar_esvaziar(self, timeout=None):
        """Espera a fila esvaziar (testes/encerramento gracioso)."""
        # queue.Queue.join não tem timeout; espera em fatias curtas.
        import time

        limite = None if timeout is None else time.monotonic() + timeout
        while self._fila.unfinished_tasks:
            if limite is not None and time.monotonic() >= limite:
                return False
            time.sleep(0.01)
        return True
