import unittest
from datetime import date, datetime, timedelta, timezone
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

    def _status(self, chave=None):
        return self.session.execute(text(
            'SELECT status FROM entregas_alertas_movimento WHERE chave=:chave'),
            {'chave': chave or self.item['chave']}).scalar()

    def test_queda_apos_telegram_aceitar_nao_duplica_na_reexecucao(self):
        # Simula a janela do defeito: o Telegram aceitou (mensagem consta
        # enviada) e a execução morreu antes de gravar ENVIADA.
        registrar_eventos(self.session,[self.item])
        agora=datetime(2026,12,3,12,0,tzinfo=timezone.utc)
        enviados=[]
        def enviar_e_morrer(destino,mensagem):
            enviados.append((destino,mensagem))
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            entregar(self.session,[self.item['chave']],'123','teste',
                     enviar_e_morrer,agora=agora)
        self.assertEqual(self._status(),'ENVIANDO')
        # Reexecução imediata: em andamento, não reenvia.
        self.assertFalse(entregar(self.session,[self.item['chave']],'123','teste',
            lambda d,m:enviados.append((d,m)),agora=agora+timedelta(minutes=1)))
        self.assertEqual(self._status(),'ENVIANDO')
        # Reexecução após a janela: vira INCERTA visível, continua sem reenviar.
        self.assertFalse(entregar(self.session,[self.item['chave']],'123','teste',
            lambda d,m:enviados.append((d,m)),agora=agora+timedelta(minutes=16)))
        self.assertEqual(self._status(),'INCERTA')
        self.assertEqual(enviados,[('123','teste')])

    def test_timeout_ambiguo_vira_incerta_e_nao_reenvia(self):
        registrar_eventos(self.session,[self.item])
        def timeout(*_): raise TimeoutError('resposta perdida')
        with self.assertRaises(TimeoutError):
            entregar(self.session,[self.item['chave']],'123','teste',timeout)
        self.assertEqual(self._status(),'INCERTA')
        enviados=[]
        self.assertFalse(entregar(self.session,[self.item['chave']],'123','teste',
            lambda d,m:enviados.append((d,m))))
        self.assertEqual(enviados,[])

    def test_lote_com_incerta_nao_envia_nem_reivindica_as_demais(self):
        outro=dict(self.item,chave='PETR4:ACAO:diario:2026-12-03:queda',
                   ticker='PETR4',classe='ACAO')
        registrar_eventos(self.session,[self.item,outro])
        def timeout(*_): raise TimeoutError('resposta perdida')
        with self.assertRaises(TimeoutError):
            entregar(self.session,[self.item['chave']],'123','teste',timeout)
        enviados=[]
        self.assertFalse(entregar(self.session,
            [self.item['chave'],outro['chave']],'123','lote',
            lambda d,m:enviados.append((d,m))))
        self.assertEqual(enviados,[])
        self.assertEqual(self._status(outro['chave']),'PENDENTE')

if __name__=='__main__':unittest.main()
