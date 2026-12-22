"""Coordenação de lotes. Sem acesso a dados externos na importação."""
import time


def drenar(rotinas, medir, prazo, limite=20, rodadas=5, relogio=time.monotonic):
    """Intercala as classes e não insiste em falha, adiamento ou falta de progresso."""
    totais = {}
    ativas = dict(rotinas)
    for rodada in range(rodadas):
        for chave, executar in list(ativas.items()):
            if relogio() >= prazo:
                break
            lote = executar(limite=limite, prazo=prazo)
            if chave not in totais:
                totais[chave] = lote.copy()
                totais[chave]["rodadas"] = 1
            else:
                acumulado = totais[chave]
                for campo in ("lote", "processados", "salvo_drive", "revisao",
                              "erros", "adiados", "notificados"):
                    acumulado[campo] += lote[campo]
                acumulado["itens"].extend(lote["itens"])
                acumulado["erro"] = lote["erro"]
                acumulado["rodadas"] += 1
            if (lote["erro"] or lote["erros"] or lote["adiados"]
                    or not lote["processados"] or lote["fila"] <= lote["lote"]):
                del ativas[chave]
        if not ativas or relogio() >= prazo:
            break
    return totais, medir()
