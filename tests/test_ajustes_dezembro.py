"""Cenários financeiros reais em banco temporário; sem transmissões fiscais."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from flask import template_rendered
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_correcao_pagamento as fixtures
import ajustes_financeiros as ajustes


@contextmanager
def templates(app):
    capturados=[]
    def receber(sender,template,context,**kwargs):capturados.append(context)
    with template_rendered.connected_to(receber,app):yield capturados


class AjustesFinanceirosTests(unittest.TestCase):
    def setUp(self):
        self.base=fixtures.CorrecaoPagamentoTests();self.base.setUp();self.addCleanup(self.base.doCleanups)
        self.cv=self.base.cv;self.client=self.base.client;self.fs=self.cv.fs;self.hoje=self.cv.today_str()

    def venda(self,**kwargs):return self.base.venda(**kwargs)
    def row(self,vid):return self.base.row(vid)
    def conta(self,vid):return self.base.conta(vid)
    def form(self,vid,**extras):
        r=self.client.get(f'/vendas/{vid}/pagamento');self.assertEqual(r.status_code,200)
        dados=fixtures.Inputs(r.get_data(as_text=True)).campos
        return dados|dict(acao='manter',forma_cobranca=self.fs.forma_cobranca(self.row(vid)),vencimento='2026-12-20',
            motivo='Correção de lançamento',data_recebimento=self.hoje,forma_recebimento='Pix')|extras
    def post(self,vid,form=None):return self.client.post(f'/vendas/{vid}/pagamento',data=form or self.form(vid))
    def pendente(self,**kwargs):
        vid=self.venda(**kwargs);cid=self.conta(vid)['id']
        with self.cv.get_db() as db:
            for b in self.base.baixas(cid):self.fs.estornar(db,cid,b['id'],self.hoje)
        return vid
    def snapshot(self):
        return self.base.base.snapshot()|dict(vendas=[tuple(r) for r in self.cv.fetch_all('SELECT * FROM vendas ORDER BY id')])
    def boleto(self,valor=100,vencimento='2026-12-15',nome='Boleto teste',data='2026-10-01'):
        with self.cv.get_db() as db:
            return db.execute("""INSERT INTO financeiro(data,tipo,descricao,valor,forma,status,pessoa,documento,vencimento)
                VALUES (?,'Saída',?,?,'Boleto','Pendente','Fornecedor teste','NF 123',?)""",(data,nome,valor,vencimento)).lastrowid
    def baixar(self,cid,valor,data=None):
        with self.cv.get_db() as db:self.fs.registrar_baixa(db,cid,str(valor),data or self.hoje,'Boleto','Pago no banco',self.fs.novo_token(),self.hoje)
    def form_conta(self,cid,**extras):
        r=self.client.get(f'/financeiro/contas/{cid}/editar');self.assertEqual(r.status_code,200)
        with self.cv.get_db() as db:row=self.fs.conta(db,cid,self.hoje)
        campos=fixtures.Inputs(r.get_data(as_text=True)).campos
        return campos|dict(forma=row['forma'],pessoa=row['pessoa'],observacao=row['observacao'] or '')|extras

    def test_forma_de_cobranca_com_nota_preserva_xml_e_dados_originais(self):
        vid=self.venda(forma='Cartão crédito');original=self.row(vid);antes=self.base.base.snapshot()
        pasta=Path(self.base.base.temp.name);xml=pasta/'nota.xml';pdf=pasta/'nota.pdf'
        xml.write_bytes(b'XML ORIGINAL');pdf.write_bytes(b'%PDF-1.4 original')
        self.cv.exec_sql('UPDATE vendas SET nf_xml_path=?,nf_danfe_path=? WHERE id=?',(str(xml),str(pdf),vid))
        with patch.object(self.cv,'run_fiscal_engine') as engine:
            r=self.post(vid,self.form(vid,forma_cobranca='Pix'));self.assertEqual(engine.call_count,0)
        self.assertEqual(r.status_code,302);self.assertEqual(self.row(vid)['forma_pagamento'],'Cartão crédito')
        self.assertEqual(self.row(vid)['forma_cobranca'],'Pix');self.assertEqual(self.conta(vid)['forma'],'Pix')
        self.assertEqual(xml.read_bytes(),b'XML ORIGINAL');self.assertEqual(pdf.read_bytes(),b'%PDF-1.4 original')
        for c in original:
            if c.startswith('nf_') and c not in ('nf_xml_path','nf_danfe_path'):self.assertEqual(original[c],self.row(vid)[c],c)
        for tabela in ('produtos','venda_itens','estoque_mov','financeiro_baixas'):self.assertEqual(antes[tabela],self.base.base.snapshot()[tabela])
        self.assertIn(b'Pix',self.client.get(f'/vendas/{vid}/recibo').data)

    def test_forma_errada_de_um_recebimento_preserva_as_outras_parcelas(self):
        vid=self.pendente();cid=self.conta(vid)['id']
        with self.cv.get_db() as db:
            for valor,forma in [('20','Dinheiro'),('25','Cartão crédito')]:self.fs.registrar_baixa(db,cid,valor,self.hoje,forma,'Parcela',self.fs.novo_token(),self.hoje)
        antes=self.base.baixas(cid);ativas=[b for b in antes if not b['estornado_em']]
        self.post(vid,self.form(vid,**{f"baixa_forma_{ativas[0]['id']}":'Pix'}))
        depois=self.base.baixas(cid)
        for b in depois:
            velho=next(v for v in antes if v['id']==b['id'])
            for campo in velho:
                if b['id']==ativas[0]['id'] and campo=='forma':self.assertEqual(b[campo],'Pix')
                else:self.assertEqual(b[campo],velho[campo],campo)
        self.assertEqual(self.conta(vid)['baixado_centavos'],4500)
        self.assertIn('Dinheiro → Pix',self.cv.fetch_one('SELECT resumo FROM financeiro_alteracoes')[0])

    def test_sem_registro_fiscal_forma_corrigida_alimenta_emissao_futura(self):
        vid=self.venda(forma='Cartão crédito',fiscal=False)
        self.cv.exec_sql("UPDATE vendas SET pagamento_autorizacao='AUT-ANTIGA',pagamento_bandeira='02' WHERE id=?",(vid,))
        self.post(vid,self.form(vid,forma_cobranca='Pix'))
        self.assertEqual(self.row(vid)['forma_pagamento'],'Pix');self.assertIsNone(self.row(vid)['pagamento_autorizacao'])
        self.assertEqual(self.row(vid)['nf_status'],'Não emitida')

    def test_pendente_para_pago_com_nota_cria_recebimento_real_e_atualiza_caixa(self):
        vid=self.pendente();antes=self.base.base.snapshot();nf=self.row(vid)['nf_chave']
        r=self.post(vid,self.form(vid,acao='pago',forma_recebimento='Pix'))
        self.assertEqual(r.status_code,302);self.assertEqual(self.row(vid)['status'],'Pago')
        self.assertEqual(self.conta(vid)['saldo_centavos'],0);self.assertEqual(self.conta(vid)['baixado_centavos'],4500)
        self.assertEqual(self.row(vid)['nf_chave'],nf)
        ativas=[b for b in self.base.baixas(self.conta(vid)['id']) if not b['estornado_em']]
        self.assertEqual(len(ativas),1);self.assertEqual(ativas[0]['forma'],'Pix');self.assertEqual(ativas[0]['data'],self.hoje)
        for tabela in ('produtos','venda_itens','estoque_mov'):self.assertEqual(antes[tabela],self.base.base.snapshot()[tabela])

    def test_pago_quita_apenas_saldo_apos_parcela(self):
        vid=self.pendente();cid=self.conta(vid)['id']
        with self.cv.get_db() as db:self.fs.registrar_baixa(db,cid,'15',self.hoje,'Dinheiro','Entrada',self.fs.novo_token(),self.hoje)
        self.post(vid,self.form(vid,acao='pago',forma_recebimento='Pix'))
        ativas=[b for b in self.base.baixas(cid) if not b['estornado_em']]
        self.assertEqual([b['valor_centavos'] for b in ativas],[1500,3000]);self.assertEqual(self.row(vid)['status'],'Pago')

    def test_pago_para_pendente_reabre_saldo_com_mesma_tela(self):
        vid=self.venda();dados=self.form(vid,acao='pendente',confirmar_estorno='1',forma_cobranca='Crediário')
        r=self.post(vid,dados);self.assertEqual(r.status_code,302)
        self.assertEqual(self.row(vid)['status'],'Pendente');self.assertEqual(self.conta(vid)['saldo_centavos'],4500)
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_correcoes_venda')[0],1)
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_alteracoes')[0],1)

    def test_estorno_sem_confirmacao_e_recebimento_sem_data_ou_forma_nao_modificam(self):
        vid=self.venda();antes=self.snapshot()
        r=self.post(vid,self.form(vid,acao='pendente'));self.assertEqual(r.status_code,200);self.assertEqual(antes,self.snapshot())
        vid=self.pendente()
        for extras in ({'data_recebimento':''},{'forma_recebimento':''},{'forma_recebimento':'Crediário'},
                       {'data_recebimento':(date.fromisoformat(self.hoje)+timedelta(days=1)).isoformat()}):
            dados=self.form(vid,acao='pago')|extras;antes=self.snapshot()
            self.assertEqual(self.post(vid,dados).status_code,200);self.assertEqual(antes,self.snapshot())

    def test_repeticao_de_formulario_nao_duplica_recebimento_nem_ajuste(self):
        vid=self.pendente();dados=self.form(vid,acao='pago');self.post(vid,dados);antes=self.snapshot()
        self.post(vid,dados);self.assertEqual(antes,self.snapshot())
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_alteracoes')[0],1)

    def test_correcao_de_forma_em_outra_aba_impede_sobrescrita(self):
        vid=self.venda();antigo=self.form(vid,forma_cobranca='Dinheiro')
        self.post(vid,self.form(vid,forma_cobranca='Pix'));antes=self.snapshot()
        r=self.post(vid,antigo);self.assertEqual(r.status_code,200);self.assertIn('mudaram depois'.encode(),r.data)
        self.assertEqual(antes,self.snapshot())

    def test_recebimento_de_outra_conta_nao_pode_ser_editado(self):
        vid=self.venda();outra=self.venda();b=self.base.baixas(self.conta(outra)['id'])[0]
        antes=self.snapshot();r=self.post(vid,self.form(vid,**{f"baixa_forma_{b['id']}":'Pix'}))
        self.assertEqual(r.status_code,200);self.assertEqual(antes,self.snapshot())

    def test_quitado_nao_cria_outro_pagamento_e_nota_nao_pode_ser_excluida(self):
        vid=self.venda();cid=self.conta(vid)['id'];n=len(self.base.baixas(cid))
        self.post(vid,self.form(vid,acao='pago'));self.assertEqual(len(self.base.baixas(cid)),n)
        self.client.post(f'/vendas/{vid}/excluir');self.assertIsNotNone(self.cv.fetch_one('SELECT id FROM vendas WHERE id=?',(vid,)))

    def test_pago_sem_cliente_pode_voltar_a_crediario_sem_mudar_destinatario(self):
        vid=self.venda(cliente=False);original=self.row(vid)
        self.post(vid,self.form(vid,acao='pendente',confirmar_estorno='1',cliente_id='novo',novo_nome='Responsável pelo pagamento'))
        self.assertEqual(self.conta(vid)['nome_exibicao'],'Responsável pelo pagamento')
        self.assertEqual(self.row(vid)['cliente_id'],original['cliente_id']);self.assertEqual(self.row(vid)['cliente_nome'],original['cliente_nome'])

    def test_editar_pagamento_exige_login_csrf_e_valida_inputs(self):
        vid=self.venda();url=f'/vendas/{vid}/pagamento';anon=self.cv.app.test_client()
        self.assertEqual(anon.get(url).status_code,302);self.assertEqual(anon.post(url).status_code,302)
        self.assertEqual(self.client.post(url,data={}).status_code,400)
        for extras in ({'assinatura':'inválida'},{'acao':'excluir'},{'motivo':''},{'forma_cobranca':'INVÁLIDA'}):
            dados=self.form(vid)|extras;antes=self.snapshot();self.assertEqual(self.post(vid,dados).status_code,200);self.assertEqual(antes,self.snapshot())
        self.assertIn(b'Editar pagamento',self.client.get(f'/vendas/{vid}/recibo').data)

    def test_erro_ao_gravar_ajuste_desfaz_pagamento_tambem(self):
        vid=self.pendente();dados=self.form(vid,acao='pago');antes=self.snapshot()
        with self.cv.get_db() as db:db.execute("CREATE TRIGGER falhar_ajuste BEFORE INSERT ON financeiro_alteracoes BEGIN SELECT RAISE(ABORT,'Falha simulada'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.post(vid,dados)
        self.assertEqual(antes,self.snapshot())

    def test_concorrencia_de_quitacao_nao_cobra_saldo_duas_vezes(self):
        vid=self.pendente();dados=self.form(vid,acao='pago')
        def aplicar(_):
            with self.cv.get_db() as db:
                db.execute('BEGIN IMMEDIATE')
                return ajustes.salvar_pagamento(db,vid,dados,self.hoje,'Teste simultâneo')
        with ThreadPoolExecutor(max_workers=2) as pool:resultados=list(pool.map(aplicar,range(2)))
        self.assertEqual(sum(r['alterado'] for r in resultados),1)
        self.assertEqual(self.conta(vid)['baixado_centavos'],4500)

    def test_boleto_edita_datas_valor_documento_e_preserva_baixas(self):
        cid=self.boleto(valor=200,vencimento='2026-11-30');self.baixar(cid,40)
        antes=self.base.baixas(cid)
        dados=self.form_conta(cid,data='2026-11-15',vencimento='2026-12-15',valor='180,00',documento='Boleto correto')
        r=self.client.post(f'/financeiro/contas/{cid}/editar',data=dados);self.assertEqual(r.status_code,302)
        with self.cv.get_db() as db:row=self.fs.conta(db,cid,self.hoje)
        self.assertEqual((row['data'],row['vencimento'],row['valor'],row['saldo_centavos']),('2026-11-15','2026-12-15',180,14000))
        self.assertEqual(row['documento'],'Boleto correto');self.assertEqual(antes,self.base.baixas(cid))
        self.assertEqual(self.cv.fetch_one('SELECT COUNT(*) FROM financeiro_alteracoes WHERE financeiro_id=?',(cid,))[0],1)

    def test_erro_de_edicao_de_boleto_nao_altera_dados(self):
        cid=self.boleto();self.baixar(cid,30)
        for extras in ({'data':'2026-02-31'},{'vencimento':'inválido'},{'valor':'29,99'},{'valor':'NaN'}):
            dados=self.form_conta(cid)|extras;antes=self.snapshot()
            self.assertEqual(self.client.post(f'/financeiro/contas/{cid}/editar',data=dados).status_code,200)
            self.assertEqual(antes,self.snapshot())

    def test_boleto_aberto_em_duas_abas_nao_sobrescreve_alteracao(self):
        cid=self.boleto();antigo=self.form_conta(cid,vencimento='2026-12-25')
        self.baixar(cid,10);antes=self.snapshot()
        r=self.client.post(f'/financeiro/contas/{cid}/editar',data=antigo)
        self.assertEqual(r.status_code,200);self.assertEqual(antes,self.snapshot())
        self.assertIn('mudaram depois'.encode(),r.data)

    def test_total_do_mes_por_vencimento_desconta_parciais_e_exclui_outros_meses(self):
        novembro=self.boleto(150,'2026-11-30','Novembro');self.baixar(novembro,50,data='2026-11-25')
        dezembro=self.boleto(100,'2026-12-01','Boleto pequeno');self.baixar(dezembro,20,data='2026-11-30')
        self.boleto(200,'2026-12-31','Boleto maior');self.boleto(300,'2027-01-01','Janeiro')
        quitado=self.boleto(90,'2026-12-15','Quitado');self.baixar(quitado,90,data='2026-11-30')
        self.boleto(60,'','Sem vencimento')
        with templates(self.cv.app) as ctx:r=self.client.get('/financeiro/pagar?mes=2026-12')
        self.assertEqual(r.status_code,200)
        self.assertEqual((ctx[-1]['cards']['total'],ctx[-1]['cards']['quitado'],ctx[-1]['cards']['original']),(280,110,390))
        self.assertEqual(ctx[-1]['sem_vencimento'],1);self.assertNotIn(b'Janeiro',r.data)
        with templates(self.cv.app) as ctx:self.client.get('/financeiro/pagar?mes=todos')
        self.assertEqual(ctx[-1]['cards']['total'],740)
        with templates(self.cv.app) as ctx:self.client.get('/financeiro/pagar?mes=2026-12&q=pequeno&status=todas')
        self.assertEqual(ctx[-1]['cards']['total'],280);self.assertEqual(ctx[-1]['saldo_lista'],80)

    def test_editar_vencimento_transfere_saldo_entre_meses_sem_somar_duas_vezes(self):
        cid=self.boleto(100,'2026-11-30')
        self.client.post(f'/financeiro/contas/{cid}/editar',data=self.form_conta(cid,vencimento='2026-12-01'))
        with templates(self.cv.app) as ctx:self.client.get('/financeiro/pagar?mes=2026-11')
        self.assertEqual(ctx[-1]['cards']['total'],0)
        with templates(self.cv.app) as ctx:r=self.client.get('/financeiro/pagar?mes=2026-12')
        self.assertEqual(ctx[-1]['cards']['total'],100);self.assertIn(f'/financeiro/contas/{cid}/editar'.encode(),r.data)
        self.baixar(cid,25)
        with templates(self.cv.app) as ctx:self.client.get('/financeiro/pagar?mes=2026-12')
        self.assertEqual(ctx[-1]['cards']['total'],75)

    def test_mes_invalido_e_limites_de_calendario(self):
        for mes in ('2026-13','2026-00','../','2026-2','0000-12'):
            self.assertEqual(self.client.get('/financeiro/pagar',query_string={'mes':mes}).status_code,400)
        self.assertEqual(ajustes.intervalo_mes('2028-02'),('2028-02-01','2028-02-29'))
        self.assertEqual(ajustes.intervalo_mes('2026-12'),('2026-12-01','2026-12-31'))

    def test_migracao_preserva_pagamentos_e_preferencia_corrigida(self):
        vid=self.venda();self.post(vid,self.form(vid,forma_cobranca='Pix'))
        antes=self.snapshot();self.cv.init_db();self.assertEqual(antes,self.snapshot())
        self.assertEqual(self.fs.forma_cobranca(self.row(vid)),'Pix')


if __name__=='__main__':unittest.main()
