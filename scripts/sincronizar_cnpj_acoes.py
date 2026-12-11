"""Executado antes das oportunidades e da atualização noturna."""
import json
from services.cadastro_cnpj_oficial import sincronizar

if __name__ == "__main__":
    resultado = sincronizar()
    print(json.dumps(resultado, ensure_ascii=False, default=str))
    if resultado["nao_localizados"]:
        print("::warning::CNPJs ainda não confirmados: " + ", ".join(resultado["nao_localizados"]))
    # Ação nova na planilha já foi enfileirada pela sincronização do
    # universo: dispara a coleta de fundamentos na hora, sem esperar o
    # trimestre. Se o disparo falhar (sem credencial neste contexto), a
    # rodada diária de segurança do workflow de fundamentos recolhe.
    if resultado.get("fundamentos_novos"):
        from services.github_actions import disparar_fundamentos_novos

        ok, mensagem = disparar_fundamentos_novos()
        print(f"fundamentos_novos={resultado['fundamentos_novos']} "
              f"disparo={'ok' if ok else 'pendente'}: {mensagem}")
