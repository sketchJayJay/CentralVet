"""Corrige pagamentos no banco de teste, sem emitir ou alterar documentos fiscais."""
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_pagamento_fiscal as fixtures


class Inputs(HTMLParser):
    def __init__(self,html):
        super().__init__();self.campos={};self.feed(html)
    def handle_starttag(self,tag,attrs):
        d=dict(attrs)
        if tag=='input' and d.get('name') and d.get('type')!='checkbox':self.campos[d['name']]=d.get('value','')


class CorrecaoPagamentoTests(unittest.TestCase):
    def setUp(self):
        self.base=fixtures.PagamentoFiscalTests();self.base.setUp();self.addCleanup(self.base.doCleanups)
        self.cv=fixtures.cv;self.fs=self.cv.fs;self.client=self.base.client
        with self.client.session_transaction() as s:s['user']='Operador teste'
        with self.cv.get_db() as db:
            self.cliente=db.execute("INSERT INTO clientes(nome,cpf_cnpj) VALUES ('Cliente crediário','12345678909')").lastrowid

    def venda(self,forma='Crediário',fiscal=True,cliente=True):
        vid=self.base.venda(forma=forma,status_fiscal='Autorizada SEFAZ' if fiscal else 'Não emitida',cstat='100' if fiscal else '')
        with self.cv.get_db() as db:
            if cliente:
                db.execute('UPDATE vendas SET cliente_id=? WHERE id=?',(self.cliente,vid))
                db.execute("UPDATE financeiro SET cliente_id=? WHERE referencia_tipo='Venda' AND referencia_id=?",(self.cliente,vid))
            if fiscal:db.execute("UPDATE vendas SET nf_chave=?,nf_protocolo='123456789' WHERE id=?",('1'*44,vid))
            else:db.execute('UPDATE vendas SET nf_numero=NULL,nf_chave=NULL,nf_protocolo=NULL WHERE id=?',(vid,))
        return vid

    def row(self,vid):return dict(self.cv.fetch_one('SELECT * FROM vendas WHERE id=?',(vid,)))
    def conta(self,vid):
        with self.cv.get_db() as db:
            cid=db.execute("SELECT id FROM financeiro WHERE referencia_tipo='Venda' AND referencia_id=?",(vid,)).fetchone()[0]
            return self.fs.conta(db,cid,self.cv.today_str())
    def form(self,vid):
        r=self.client.get(f'/vendas/{vid}/corrigir-pagamento');self.assertEqual(r.status_code,200)
        campos=Inputs(r.get_data(as_text=True)).campos
        return campos|dict(motivo='Pagamento marcado como pago por engano.',vencimento='2026-12-18',confirmar_estorno='1')
    def post(self,vid,dados=None):return self.client.post(f'/vendas/{vid}/corrigir-pagamento',data=dados if dados is not None else self.form(vid))
    def baixas(self,cid):return [dict(r) for r in self.cv.fetch_all('SELECT * FROM financeiro_baixas WHERE financeiro_id=? ORDER BY id',(cid,))]
    def totais(self):
        with self.cv.get_db() as db:return self.fs.resumo(db,self.cv.today_str())

    def test_pago_para_pendente_atualiza_caixa_crediario_e_historico(self):
        vid=self.venda();original=self.row(vid);antes=self.base.snapshot();row=self.conta(vid)
        r=self.post(vid)
        self.assertEqual(r.status_code,302);self.assertEqual(self.row(vid)['status'],'Pendente')
        nova=self.conta(vid)
        self.assertEqual((nova['saldo_centavos'],nova['baixado_centavos'],nova['status']),(4500,0,'Pendente'))
        self.assertEqual((self.totais()['entradas'],self.totais()['receber']),(0,45))
        for campo in original.keys()-{'status','vencimento','valor_entregue','troco'}:self.assertEqual(original[campo],self.row(vid)[campo],campo)
        for tabela in ('produtos','venda_itens','estoque_mov'):self.assertEqual(antes[tabela],self.base.snapshot()[tabela],tabela)
        b=self.baixas(row['id'])[0]
        self.assertIsNotNone(b['estornado_em']);self.assertIn('por engano',b['estorno_motivo']);self.assertEqual(b['estornado_por'],'Operador teste')
        log=self.cv.fetch_one('SELECT * FROM financeiro_correcoes_venda WHERE venda_id=?',(vid,))
        self.assertEqual(log['estornado_centavos'],4500);self.assertEqual(json.loads(log['baixas_ids']),[b['id']])
        self.assertIn(b'Corre',self.client.get(f"/financeiro/contas/{row['id']}").data)
        self.assertIn(b'Venda #',self.client.get(f'/financeiro/crediario/{self.cliente}').data)

    def test_nota_autorizada_permanece_intacta_e_motor_nao_e_chamado(self):
        vid=self.venda();antes=self.row(vid)
        with patch.object(self.cv,'run_fiscal_engine') as engine:
            self.post(vid);self.assertEqual(engine.call_count,0)
        depois=self.row(vid)
        for campo in antes:
            if campo.startswith('nf_') or campo.startswith('pagamento_'):self.assertEqual(antes[campo],depois[campo],campo)
        self.assertFalse(self.cv.recibo_editavel(depois))
        self.assertIn(b'Voltar para pendente',self.client.get('/vendas').data if depois['status']=='Pago' else self.client.get('/vendas/'+str(vid)+'/corrigir-pagamento').data)

    def test_mesma_correcao_repetida_nao_duplica_nem_estorna_novo_recebimento(self):
        vid=self.venda();dados=self.form(vid)
        self.post(vid,dados);cid=self.conta(vid)['id']
        with self.cv.get_db() as db:self.fs.registrar_baixa(db,cid,'45',self.cv.today_str(),'Pix','Recebimento correto',self.fs.novo_token(),self.cv.today_str())
        antes=self.base.snapshot();self.post(vid,dados)
        self.assertEqual(self.row(vid)['status'],'Pago');self.assertEqual(antes,self.base.snapshot())
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_correcoes_venda')[0],1)

    def test_pagamento_novo_em_outra_aba_invalida_confirmacao_antiga(self):
        vid=self.venda();dados=self.form(vid);cid=self.conta(vid)['id']
        with self.cv.get_db() as db:
            self.fs.estornar(db,cid,self.baixas(cid)[0]['id'],self.cv.today_str())
            self.fs.registrar_baixa(db,cid,'20',self.cv.today_str(),'Pix','Pagamento real',self.fs.novo_token(),self.cv.today_str())
        antes=self.base.snapshot();r=self.post(vid,dados)
        self.assertEqual(r.status_code,200);self.assertIn('mudou depois'.encode(),r.data)
        self.assertEqual(antes,self.base.snapshot());self.assertEqual(self.conta(vid)['baixado_centavos'],2000)
        self.assertNotIn(b'name="confirmar_estorno" value="1" checked',r.data)

    def test_pagamentos_parciais_listados_e_todos_estornados_so_com_confirmacao(self):
        vid=self.venda();cid=self.conta(vid)['id']
        with self.cv.get_db() as db:
            self.fs.estornar(db,cid,self.baixas(cid)[0]['id'],self.cv.today_str())
            for valor in ('10','15'):self.fs.registrar_baixa(db,cid,valor,self.cv.today_str(),'Dinheiro','Parcela',self.fs.novo_token(),self.cv.today_str())
        dados=self.form(vid);dados.pop('confirmar_estorno');antes=self.base.snapshot()
        r=self.post(vid,dados);self.assertEqual(r.status_code,200);self.assertEqual(antes,self.base.snapshot())
        self.assertIn('Confirme o estorno'.encode(),r.data)
        self.post(vid,self.form(vid));self.assertEqual(self.conta(vid)['saldo_centavos'],4500)
        self.assertTrue(all(b['estornado_em'] for b in self.baixas(cid)))

    def test_valida_motivo_data_assinatura_e_cliente_sem_mudar_dados(self):
        vid=self.venda(cliente=False);padrao=self.form(vid)
        for extras in ({'motivo':''},{'vencimento':'2026-02-31'},{'assinatura':'inválida'},{'cliente_id':'9999999'},{}):
            dados=padrao|extras;antes=self.base.snapshot();r=self.post(vid,dados)
            self.assertEqual(r.status_code,200);self.assertEqual(antes,self.base.snapshot())
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_correcoes_venda')[0],0)

    def test_cliente_avulso_vincula_cobranca_sem_alterar_destinatario_fiscal(self):
        vid=self.venda(cliente=False);antes=self.row(vid)
        self.post(vid,self.form(vid)|dict(cliente_id='novo',novo_nome='Responsável pela compra',novo_documento='12345678909'))
        row=self.conta(vid)
        self.assertTrue(row['cliente_id']);self.assertEqual(row['nome_exibicao'],'Responsável pela compra')
        self.assertEqual((self.row(vid)['cliente_id'],self.row(vid)['cliente_nome']),(antes['cliente_id'],antes['cliente_nome']))
        recibo=self.client.get(f'/vendas/{vid}/recibo')
        self.assertEqual(recibo.status_code,200);self.assertIn('Responsável pela compra'.encode(),recibo.data)

    def test_cliente_ja_vinculado_e_preservado(self):
        vid=self.venda();self.post(vid,self.form(vid)|dict(cliente_id='novo',novo_nome='Outro nome'))
        self.assertEqual(self.conta(vid)['cliente_id'],self.cliente)
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM clientes')[0],1)

    def test_venda_antiga_sem_conta_financeira_cria_uma_conta_pendente(self):
        vid=self.venda();cid=self.conta(vid)['id']
        with self.cv.get_db() as db:
            db.execute('DELETE FROM financeiro_baixas WHERE financeiro_id=?',(cid,));db.execute('DELETE FROM financeiro WHERE id=?',(cid,))
        self.post(vid);self.assertEqual(self.conta(vid)['saldo_centavos'],4500)
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_baixas')[0],0)

    def test_legado_e_migracao_nao_recriam_pagamento_estornado(self):
        vid=self.venda();cid=self.conta(vid)['id'];self.cv.exec_sql("UPDATE financeiro_baixas SET origem='Legado' WHERE financeiro_id=?",(cid,))
        self.post(vid);antes=self.base.snapshot();self.cv.init_db()
        self.assertEqual(antes,self.base.snapshot());self.assertEqual(self.conta(vid)['status'],'Pendente')

    def test_novo_recebimento_apos_correcao_volta_a_quitar_normalmente(self):
        vid=self.venda();self.post(vid);cid=self.conta(vid)['id']
        with self.cv.get_db() as db:self.fs.registrar_baixa(db,cid,'45',self.cv.today_str(),'Pix','Recebido',self.fs.novo_token(),self.cv.today_str())
        self.assertEqual(self.row(vid)['status'],'Pago');self.assertEqual(self.conta(vid)['saldo_centavos'],0)
        self.assertEqual((self.totais()['entradas'],self.totais()['receber']),(45,0))

    def test_dinheiro_e_troco_sao_limpados_e_valores_anteriores_ficam_na_correcao(self):
        vid=self.venda(forma='Dinheiro');self.cv.exec_sql('UPDATE vendas SET valor_entregue=50,troco=5 WHERE id=?',(vid,))
        self.post(vid)
        self.assertIsNone(self.row(vid)['troco']);self.assertIsNone(self.row(vid)['valor_entregue'])
        log=self.cv.fetch_one('SELECT dinheiro_anterior FROM financeiro_correcoes_venda WHERE venda_id=?',(vid,))[0]
        self.assertEqual(json.loads(log),dict(valor_entregue=50,troco=5))

    def test_editor_recibo_nao_informa_sucesso_sem_estornar_recebimento(self):
        vid=self.venda(fiscal=False);antes=self.base.snapshot()
        dados=dict(data='2026-10-01',cliente_id=str(self.cliente),forma_pagamento='Crediário',status='Pendente',
            nf_tipo='NFC-e',desconto='5',vencimento='2026-12-18',**{'produto_id[]':str(self.base.produto),'quantidade[]':'2','preco_unit[]':'25'})
        r=self.client.post(f'/vendas/{vid}/editar',data=dados)
        self.assertEqual(r.status_code,200);self.assertIn(b'Voltar para pendente',r.data)
        self.assertEqual(antes,self.base.snapshot());self.assertEqual(self.row(vid)['status'],'Pago')

    def test_editar_outro_dado_de_crediario_quitado_preserva_pagamento(self):
        vid=self.venda(fiscal=False);dados=dict(data='2026-10-01',cliente_id=str(self.cliente),forma_pagamento='Crediário',status='Pago',
            nf_tipo='NFC-e',desconto='5',vencimento='2026-12-18',observacao='Observação corrigida',
            **{'produto_id[]':str(self.base.produto),'quantidade[]':'2','preco_unit[]':'25'})
        r=self.client.post(f'/vendas/{vid}/editar',data=dados)
        self.assertEqual(r.status_code,302);self.assertEqual(self.row(vid)['status'],'Pago')
        self.assertEqual(self.row(vid)['observacao'],'Observação corrigida')
        self.assertEqual(len(self.baixas(self.conta(vid)['id'])),1)

    def test_csrf_login_get_e_botao_disponivel_mesmo_com_nota(self):
        vid=self.venda();url=f'/vendas/{vid}/corrigir-pagamento';antes=self.base.snapshot()
        anon=self.cv.app.test_client()
        self.assertEqual(anon.get(url).status_code,302);self.assertEqual(anon.post(url,data={}).status_code,302)
        self.assertEqual(self.client.post(url,data={}).status_code,400)
        self.assertEqual(self.client.post(url,data={'csrf_token':'inválido'}).status_code,400)
        self.assertEqual(self.client.get(url).status_code,200);self.assertEqual(antes,self.base.snapshot())
        for rota in ('/vendas',f'/vendas/{vid}/recibo',f"/financeiro/contas/{self.conta(vid)['id']}",'/financeiro/receber?status=pagas&visao=contas'):
            r=self.client.get(rota)
            self.assertEqual(r.status_code,200,rota);self.assertIn(b'Voltar para pendente',r.data,rota)

    def test_duas_correcoes_simultaneas_so_estornam_uma_vez(self):
        vid=self.venda();dados=self.form(vid)
        def aplicar(_):
            with self.cv.get_db() as db:
                db.execute('BEGIN IMMEDIATE')
                return self.fs.reabrir_venda(db,vid,dados,self.cv.today_str(),'Teste paralelo')
        with ThreadPoolExecutor(max_workers=2) as pool:resultados=list(pool.map(aplicar,range(2)))
        self.assertEqual(sum(r['alterado'] for r in resultados),1)
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_correcoes_venda')[0],1)

    def test_erro_ao_gravar_historico_desfaz_a_transacao_inteira(self):
        vid=self.venda();dados=self.form(vid);antes=self.base.snapshot();venda=self.row(vid)
        with self.cv.get_db() as db:db.execute("CREATE TRIGGER falhar_correcao BEFORE INSERT ON financeiro_correcoes_venda BEGIN SELECT RAISE(ABORT,'Falha de teste'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.post(vid,dados)
        self.assertEqual(antes,self.base.snapshot());self.assertEqual(venda,self.row(vid))

    def test_contas_duplicadas_ou_divergentes_nao_sao_alteradas(self):
        vid=self.venda();cid=self.conta(vid)['id']
        self.cv.exec_sql('UPDATE financeiro SET valor=46 WHERE id=?',(cid,));antes=self.base.snapshot()
        self.assertEqual(self.client.get(f'/vendas/{vid}/corrigir-pagamento').status_code,302);self.assertEqual(antes,self.base.snapshot())
        self.cv.exec_sql('UPDATE financeiro SET valor=45 WHERE id=?',(cid,))
        with self.cv.get_db() as db:db.execute("INSERT INTO financeiro(tipo,valor,referencia_tipo,referencia_id) VALUES ('Entrada',45,'Venda',?)",(vid,))
        antes=self.base.snapshot();self.assertEqual(self.client.get(f'/vendas/{vid}/corrigir-pagamento').status_code,302);self.assertEqual(antes,self.base.snapshot())


if __name__=='__main__':unittest.main()
