import datetime
import pytz
import config
from modules.utils import (
    buscar_indices_b3_ohlc,
    conectar_gspread,
    disparar_alertas,
    notificar_seguidores_ticker,
)
from modules.calendario_pregao import eh_dia_pregao, motivo_sem_pregao
from modules.scraper_acoes import rodar_garimpo_acoes
from modules.scraper_fiis import rodar_garimpo_fiis
from modules.eod_snapshots import (
    eod_apos_fechamento,
    eod_habilitado,
    tentar_persistir_eod,
)
from pipeline_dados.repositorio_indices import persistir_indices_diarios


def _texto_digest(pacote):
    if isinstance(pacote, dict):
        return str(pacote.get("texto") or "").strip()
    return str(pacote or "").strip()


def _tickers_digest(pacote):
    if isinstance(pacote, dict):
        return list(pacote.get("tickers") or [])
    return []


def _tipo_digest(pacote, padrao):
    if isinstance(pacote, dict):
        return pacote.get("tipo") or padrao
    return padrao


def _itens_digest(pacote):
    if isinstance(pacote, dict):
        return list(pacote.get("itens") or [])
    return []


def _enviar_movimentacao(pacote, tipo):
    """Push de MOVIMENTACAO (Sheets+Telegram). Nao grava alertas_eventos."""
    texto = _texto_digest(pacote)
    if not texto:
        return False
    return disparar_alertas(
        texto,
        tickers=_tickers_digest(pacote),
        tipo=_tipo_digest(pacote, tipo),
    )


def _enviar_favoritos(pacote, tipo):
    """Aviso individual a quem favoritou o ticker (admin incluso)."""
    itens = _itens_digest(pacote)
    if not itens:
        return 0
    return notificar_seguidores_ticker(itens, tipo)


def tentar_persistir_indices_eod(agora_dt):
    """Persiste uma linha diária por índice somente após o fechamento.

    Falhas no novo armazenamento não interrompem a varredura principal.
    """
    if not eod_habilitado() or not eod_apos_fechamento(agora_dt):
        return None
    registros = buscar_indices_b3_ohlc()
    if not registros:
        print("OHLC dos índices indisponível; nada persistido.")
        return None
    por_data = {}
    for registro in registros:
        # Vela de feriado/fim de semana é preço repetido, não pregão.
        if not eh_dia_pregao(registro["data_pregao"]):
            continue
        por_data.setdefault(registro["data_pregao"], []).append(registro)
    resultados = []
    for data_pregao, lote in por_data.items():
        try:
            resultado = persistir_indices_diarios(lote, data_pregao)
            resultados.append(resultado)
            print(
                f"Índices EOD: {resultado.get('gravados', 0)} registros "
                f"gravados para {data_pregao}."
            )
        except Exception as exc:
            # A migração pode ainda não ter sido aplicada; não derruba o job.
            print(
                f"Falha ao persistir OHLC dos índices: {type(exc).__name__}"
            )
    return resultados or None


def executar_auditoria_carteira(agora_dt=None):
    agora_dt = agora_dt or datetime.datetime.now(
        pytz.timezone('America/Sao_Paulo'))
    if not eh_dia_pregao(agora_dt.date()):
        # Sem pregão não há oportunidade intradiária: coletar preço
        # repetido só gera alerta de feriado e snapshot falso.
        print(f"Sem pregão novo ({motivo_sem_pregao(agora_dt.date())}); "
              "varredura de oportunidades omitida.")
        return
    print("INICIANDO ATUALIZAÇÃO OPERACIONAL DE AÇÕES E FIIs")

    print("[1/5] Conectando ao Banco de Dados (Google Sheets)...")
    gc = conectar_gspread()
    planilha = gc.open_by_url(config.SPREADSHEET_URL)
    
    sp_tz = pytz.timezone('America/Sao_Paulo')
    agora_dt = datetime.datetime.now(sp_tz)
    agora_sp = agora_dt.strftime('%d/%m %H:%M')
    
    print("\nAcionando Motor de Fundos Imobiliarios...")
    batch_updates_fiis, digest_fiis, aba_fiis = rodar_garimpo_fiis(planilha, agora_dt, agora_sp, sp_tz)
    
    print("\nAcionando Motor de Acoes Estruturais...")
    batch_updates_acoes, digest_acoes, aba_acoes = rodar_garimpo_acoes(planilha, agora_dt, agora_sp, sp_tz)

    print("\nTriagem operacional restrita a ações e FIIs.")
    
    print("\n[5/5] Consolidando gravacao de dados e envio de notificacoes...")
    if batch_updates_fiis:
        aba_fiis.batch_update(batch_updates_fiis)
        print(f"Sucesso: {len(batch_updates_fiis)} registros de FIIs gravados.")
        
    if batch_updates_acoes:
        aba_acoes.batch_update(batch_updates_acoes)
        print(f"Sucesso: {len(batch_updates_acoes)} registros de acoes gravados.")
        
    enviou_fii = _enviar_movimentacao(digest_fiis, "fii")
    enviou_acao = _enviar_movimentacao(digest_acoes, "acao")
    _enviar_favoritos(digest_fiis, "fii")
    _enviar_favoritos(digest_acoes, "acao")
    if not enviou_fii and not enviou_acao:
        print("Execucao concluida com sucesso. (Mercado estavel, sem alertas de distorcoes).")

    tentar_persistir_eod(planilha, agora_dt)
    tentar_persistir_indices_eod(agora_dt)

if __name__ == "__main__":
    executar_auditoria_carteira()
