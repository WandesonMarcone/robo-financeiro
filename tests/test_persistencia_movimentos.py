import unittest
from datetime import date
from pathlib import Path
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from services.entrega_movimentos import registrar_eventos, entregar


class PersistenciaMovimentosTest(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite:///:memory:')
        @event.listens_for(self.engine,'connect')
        def registrar_now(dbapi, _):
            dbapi.create_function('NOW',0,lambda:'2026-12-03 12:00:00')
        sql=Path('migrations/versions/0031_alertas_movimento.sql').read_text().replace('DEFAULT NOW()', 'DEFAULT CURRENT_TIMESTAMP')
        with self.engine.begin() as connection:
            for statement in sql.split(';'):
                statement='\n'.join(line for line in statement.splitlines() if not line.strip().startswith('--')).strip()
                if statement:
                    connection.execute(text(statement))
        self.session=Session(self.engine)
        self.item=dict(chave='MXRF11:FII:diario:2026-12-03:queda',ticker='MXRF11',classe='FII',
            periodo='diario',direcao='queda',referencia=date(2026,12,3),data_anterior=date(2026,12,2),
            preco_anterior=10,preco_atual=9.4,variacao=-6,extraordinario=True)

    def tearDown(self):
        self.session.close();self.engine.dispose()

    def test_evento_e_entrega_sao_idempotentes(self):
        registrar_eventos(self.session,[self.item,self.item])
        self.assertEqual(self.session.execute(text('SELECT count(*) FROM alertas_movimento_mercado')).scalar(),1)
        enviados=[]
        enviar=lambda destino,mensagem:enviados.append((destino,mensagem))
        self.assertTrue(entregar(self.session,[self.item['chave']],'123','teste',enviar))
        self.assertFalse(entregar(self.session,[self.item['chave']],'123','teste',enviar))
        self.assertEqual(enviados,[('123','teste')])

    def test_falha_fica_registrada_e_retentativa_entrega(self):
        registrar_eventos(self.session,[self.item])
        def falhar(*_): raise RuntimeError('falha simulada')
        with self.assertRaises(RuntimeError):
            entregar(self.session,[self.item['chave']],'123','teste',falhar)
        status=self.session.execute(text('SELECT status FROM entregas_alertas_movimento')).scalar()
        self.assertEqual(status,'FALHOU')
        self.assertTrue(entregar(self.session,[self.item['chave']],'123','teste',lambda *_: None))

if __name__=='__main__':unittest.main()
