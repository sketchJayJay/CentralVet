"""Edição da cobrança local e histórico financeiro, preservando o documento emitido."""
import calendar
from datetime import date, datetime
from hashlib import sha256
import hmac
import json
import re
from zoneinfo import ZoneInfo

import financeiro_service as fs
import pagamento_fiscal as pf

FORMAS_COBRANCA=('Crediário',)+fs.FORMAS


def migrar(db,add_column):
    add_column(db,'vendas','forma_cobranca','TEXT')
    db.executescript('''CREATE TABLE IF NOT EXISTS financeiro_alteracoes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, financeiro_id INTEGER NOT NULL,
        venda_id INTEGER, token TEXT NOT NULL UNIQUE, acao TEXT NOT NULL,
        motivo TEXT NOT NULL, usuario TEXT, antes TEXT NOT NULL, depois TEXT NOT NULL,
        resumo TEXT NOT NULL, criado_em TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS financeiro_alteracoes_conta ON financeiro_alteracoes(financeiro_id,id);
    ''')


def agora():
    return datetime.now(ZoneInfo('America/Sao_Paulo')).isoformat(timespec='seconds')


def assinatura(dados):
    return sha256(json.dumps(dados,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def conferir_assinatura(esperada,recebida):
    if not hmac.compare_digest(esperada.encode(),str(recebida or '').encode()):
        raise ValueError('Os dados mudaram depois que a tela foi aberta. Confira os valores atualizados e salve novamente.')


def estado_conta(db,item_id,hoje):
    row=fs.conta(db,item_id,hoje)
    baixas=[dict(r) for r in db.execute('SELECT * FROM financeiro_baixas WHERE financeiro_id=? ORDER BY id',(item_id,))]
    return dict(conta=row,baixas=baixas)


def registrar_historico(db,item_id,venda_id,token,acao,motivo,usuario,antes,depois,resumo):
    db.execute('''INSERT INTO financeiro_alteracoes(financeiro_id,venda_id,token,acao,motivo,usuario,antes,depois,resumo,criado_em)
        VALUES (?,?,?,?,?,?,?,?,?,?)''',(item_id,venda_id,token,acao,motivo,usuario,
        json.dumps(antes,ensure_ascii=False,sort_keys=True),json.dumps(depois,ensure_ascii=False,sort_keys=True),resumo,agora()))


def intervalo_mes(mes):
    if not re.fullmatch(r'\d{4}-\d{2}',mes or ''):raise ValueError('Selecione um mês válido.')
    try:
        ano,numero=map(int,mes.split('-'))
        inicio=date(ano,numero,1)
        fim=date(ano,numero,calendar.monthrange(ano,numero)[1])
    except (ValueError,OverflowError):raise ValueError('Selecione um mês válido.')
    return inicio.isoformat(),fim.isoformat()


def periodo_contas(rows,mes):
    if mes=='todos':return rows
    inicio,fim=intervalo_mes(mes)
    return [r for r in rows if r['vencimento'] and inicio<=r['vencimento']<=fim]


def fiscal_preservado(venda):
    return bool(venda.get('nf_numero') or venda.get('nf_chave') or venda.get('nf_protocolo')
                or venda.get('nf_status') not in (None,'','Não emitida'))


def estado_venda(db,venda_id,hoje):
    estado=fs.preparar_reabertura_venda(db,venda_id,hoje)
    venda=estado['venda'];row=estado['conta']
    estado['forma_cobranca']=fs.forma_cobranca(venda)
    estado['fiscal_preservado']=fiscal_preservado(venda)
    estado['saldo_centavos']=row['saldo_centavos'] if row else fs.centavos_db(venda['total'])
    return estado


def salvar_pagamento(db,venda_id,form,hoje,usuario=''):
    """A rota abre BEGIN IMMEDIATE. Campos de produtos e nota nunca são atualizados aqui."""
    token=str(form.get('token',''))
    if not token or len(token)>150:raise ValueError('Atualize a página antes de salvar o pagamento.')
    anterior=db.execute('SELECT * FROM financeiro_alteracoes WHERE token=?',(token,)).fetchone()
    if anterior:
        if anterior['venda_id']!=venda_id:raise ValueError('Esta solicitação já foi utilizada em outra conta.')
        return dict(alterado=False,conta_id=anterior['financeiro_id'])
    estado=estado_venda(db,venda_id,hoje)
    conferir_assinatura(estado['assinatura'],form.get('assinatura'))
    venda=estado['venda'];row=estado['conta'];total=fs.centavos_db(venda['total'])
    antes=dict(venda={c:venda[c] for c in ('status','forma_pagamento','forma_cobranca','vencimento','valor_entregue','troco')},
               financeiro=estado_conta(db,row['id'],hoje) if row else None)
    acao=form.get('acao','manter')
    if acao not in ('manter','pendente','pago'):raise ValueError('Escolha a situação correta do pagamento.')
    forma=form.get('forma_cobranca','')
    if forma not in FORMAS_COBRANCA:raise ValueError('Escolha uma forma de cobrança válida.')
    motivo=str(form.get('motivo','')).strip()
    if not motivo or len(motivo)>500:raise ValueError('Informe o motivo do ajuste, com até 500 caracteres.')
    pendente=acao=='pendente' or (acao=='manter' and (not row or row['saldo_centavos']>0))
    vencimento=fs.data_valida(form.get('vencimento'),obrigatoria=pendente)
    if total<=0:raise ValueError('A venda não possui valor para registrar uma cobrança.')
    if not row and acao=='manter' and venda['status']=='Pago':
        raise ValueError('Esta venda antiga está sem conta financeira. Selecione Pendente ou Pago para conferir o lançamento.')
    if acao=='pendente' and (estado['baixas'] or venda['status']!='Pendente'):
        resultado=fs.reabrir_venda(db,venda_id,form,hoje,usuario)
        item_id=resultado['conta_id']
    else:
        cliente=fs.cliente_cobranca(db,estado['cliente'],form) if pendente else estado['cliente']
        item_id=row['id'] if row else db.execute('''INSERT INTO financeiro(data,tipo,descricao,valor,forma,status,pessoa,
            referencia_tipo,referencia_id,cliente_id,vencimento) VALUES (?,'Entrada',?,?,?,'Pendente',?,'Venda',?,?,?)''',
            (venda['data'],f'Venda #{venda_id}',venda['total'],forma,venda['cliente_nome'],venda_id,venda['cliente_id'],vencimento)).lastrowid
        if cliente:
            db.execute('UPDATE financeiro SET cliente_id=?,pessoa=? WHERE id=?',(cliente['id'],cliente['nome'],item_id))
    db.execute('UPDATE financeiro SET forma=?,vencimento=? WHERE id=?',(forma,vencimento,item_id))
    db.execute('UPDATE vendas SET forma_cobranca=?,vencimento=? WHERE id=?',(forma,vencimento,venda_id))
    # Antes da primeira emissão, a correção também alimenta o pagamento do XML futuro.
    # Quando há registro fiscal, a forma que originou esse documento é preservada.
    if not estado['fiscal_preservado'] and forma!=venda['forma_pagamento']:
        db.execute('UPDATE vendas SET forma_pagamento=? WHERE id=?',(forma,venda_id))
        pf.salvar(db,venda_id,{c:None for c in pf.CAMPOS})
    if forma!='Dinheiro' or acao=='pendente':
        db.execute('UPDATE vendas SET valor_entregue=NULL,troco=NULL WHERE id=?',(venda_id,))
    recebimentos_corrigidos=[]
    if acao!='pendente':
        ids={b['id'] for b in estado['baixas']}
        for campo in form:
            if campo.startswith('baixa_forma_'):
                try:baixa_id=int(campo.removeprefix('baixa_forma_'))
                except ValueError:raise ValueError('Recebimento inválido. Atualize a tela.')
                if baixa_id not in ids:raise ValueError('O recebimento não pertence a esta venda ou foi estornado.')
                nova_forma=form.get(campo)
                baixa=next(b for b in estado['baixas'] if b['id']==baixa_id)
                if nova_forma==baixa['forma']:continue
                if nova_forma not in fs.FORMAS:raise ValueError('Escolha a forma correta do recebimento.')
                db.execute('UPDATE financeiro_baixas SET forma=? WHERE id=?',(nova_forma,baixa_id))
                recebimentos_corrigidos.append(f"Recebimento #{baixa_id}: {baixa['forma'] or 'não informada'} → {nova_forma}.")
    conta=fs.conta(db,item_id,hoje)
    if acao=='pago' and conta['saldo_centavos']:
        data=fs.data_valida(form.get('data_recebimento'))
        forma_recebida=form.get('forma_recebimento')
        fs.registrar_baixa(db,item_id,f"{conta['saldo_centavos']/100:.2f}",data,forma_recebida,
            motivo,token,hoje,origem='Recebimento da venda')
    fs.atualizar_status(db,item_id)
    depois_venda=dict(db.execute('SELECT * FROM vendas WHERE id=?',(venda_id,)).fetchone())
    depois=dict(venda={c:depois_venda[c] for c in antes['venda']},financeiro=estado_conta(db,item_id,hoje))
    resumo=f"Cobrança: {forma}. Situação: {antes['venda']['status']} → {depois_venda['status']}."
    if antes['venda']['vencimento']!=vencimento:resumo+=f" Vencimento: {antes['venda']['vencimento'] or 'sem data'} → {vencimento or 'sem data'}."
    if recebimentos_corrigidos:resumo+=' '+' '.join(recebimentos_corrigidos)
    registrar_historico(db,item_id,venda_id,token,'Pagamento da venda',motivo,usuario,antes,depois,resumo)
    return dict(alterado=True,conta_id=item_id)
