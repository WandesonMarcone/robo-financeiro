import json
from services.cadastro_cnpj_fiis import sincronizar


if __name__ == "__main__":
    print(json.dumps(sincronizar(), ensure_ascii=False))
