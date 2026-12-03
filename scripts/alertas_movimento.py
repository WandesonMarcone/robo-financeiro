import argparse
from services.entrega_movimentos import executar

if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--periodo',choices=('diario','semanal'),required=True)
    args=parser.parse_args()
    print(executar(args.periodo))
