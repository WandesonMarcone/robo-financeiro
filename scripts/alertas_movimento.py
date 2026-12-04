import argparse
import os
from services.entrega_movimentos import executar

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--periodo',choices=('diario','semanal'),required=True)
    args=parser.parse_args()
    classes = ("ETF", "BDR") if os.environ.get("MARKET_BRAPI_ENABLED") == "true" else None
    print(executar(args.periodo, classes=classes))
