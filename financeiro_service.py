"""Contas e baixas. Operações recebem a mesma conexão da transação da venda."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import hmac
import json
import secrets
from zoneinfo import ZoneInfo

FORMAS = ("Dinheiro", "Pix", "Cartão débito", "Cartão crédito", "Transferência", "Boleto", "Outro")


def forma_cobranca(venda):
    v=dict(venda)
    return v.get('forma_cobranca') or v.get('forma_pagamento') or 'Dinheiro'


def centavos(valor):
    """Lê moeda sem aceitar NaN, infinitos, negativos ou precisão oculta."""
    texto = str(valor if valor is not None else "").strip().replace("R$", "").replace(" ", "")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = Decimal(texto)
        if not numero.is_finite() or numero < 0 or numero > Decimal("999999999.99"):
            raise ValueError()
        arredondado = numero.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        if numero != arredondado:
            raise ValueError()
        return int(arredondado * 100)
    except (InvalidOperation, ValueError):
        raise ValueError("Informe um valor válido, com até duas casas decimais.")


def data_valida(texto, obrigatoria=True):
    texto = str(texto or "").strip()
    if not texto and not obrigatoria:
        return ""
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        raise ValueError("Informe uma data válida.")


def novo_token():
    return secrets.token_urlsafe(24)


def centavos_db(valor):
    return int(Decimal(str(valor or 0)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)*100)


def migrar(db, add_column):
    for coluna, ddl in (
        ("cliente_id", "INTEGER"), ("fornecedor_id", "INTEGER"),
        ("documento", "TEXT"), ("codigo_barras", "TEXT"), ("criacao_token", "TEXT")
    ):
        add_column(db, "financeiro", coluna, ddl)
    add_column(db, "vendas", "vencimento", "TEXT")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS financeiro_baixas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            financeiro_id INTEGER NOT NULL,
            valor_centavos INTEGER NOT NULL CHECK(valor_centavos > 0),
            data TEXT NOT NULL,
            forma TEXT,
            observacao TEXT,
            origem TEXT NOT NULL DEFAULT 'Manual',
            token TEXT NOT NULL UNIQUE,
            estornado_em TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_baixas_conta ON financeiro_baixas(financeiro_id);
        CREATE INDEX IF NOT EXISTS idx_financeiro_cliente ON financeiro(cliente_id);
        CREATE INDEX IF NOT EXISTS idx_financeiro_vencimento ON financeiro(vencimento);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_conta_criacao ON financeiro(criacao_token) WHERE criacao_token IS NOT NULL;
        CREATE TABLE IF NOT EXISTS financeiro_lotes (
            token TEXT PRIMARY KEY, cliente_id INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS financeiro_correcoes_venda (
            id INTEGER PRIMARY KEY AUTOINCREMENT, venda_id INTEGER NOT NULL,
            financeiro_id INTEGER NOT NULL, token TEXT NOT NULL UNIQUE, usuario TEXT,
            motivo TEXT NOT NULL, estornado_centavos INTEGER NOT NULL,
            baixas_ids TEXT NOT NULL, status_anterior TEXT, cliente_cobranca_id INTEGER,
            vencimento_anterior TEXT, vencimento_novo TEXT, dinheiro_anterior TEXT,
            criado_em TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_correcoes_venda ON financeiro_correcoes_venda(venda_id);
    """)
    for coluna in ('estorno_motivo','estornado_por'):
        add_column(db,'financeiro_baixas',coluna,'TEXT')
    # Vínculo por ID da venda; homônimos nunca são combinados pelo nome.
    db.execute("""UPDATE financeiro SET cliente_id=(
        SELECT v.cliente_id FROM vendas v WHERE v.id=financeiro.referencia_id
    ) WHERE referencia_tipo='Venda' AND cliente_id IS NULL
        AND EXISTS (SELECT 1 FROM vendas v JOIN clientes c ON c.id=v.cliente_id
                    WHERE v.id=financeiro.referencia_id)""")
    # Preserve a data em que a versão antiga marcou a conta como paga.
    db.execute("""INSERT OR IGNORE INTO financeiro_baixas
        (financeiro_id,valor_centavos,data,forma,origem,token,observacao)
        SELECT f.id, CAST(ROUND(f.valor*100) AS INTEGER), COALESCE(NULLIF(f.data,''),date('now')),
               f.forma, 'Legado', 'legado:' || f.id, 'Pagamento registrado na versão anterior'
        FROM financeiro f WHERE f.status='Pago' AND ROUND(f.valor*100)>0
        AND NOT EXISTS (SELECT 1 FROM financeiro_baixas b WHERE b.financeiro_id=f.id)""")


BASE_QUERY = """
    SELECT f.*, c.nome cadastro_nome, c.cpf_cnpj cadastro_documento, c.telefone cadastro_telefone,
           fo.nome fornecedor_nome, fo.cpf_cnpj fornecedor_documento,
           COALESCE(b.baixado_centavos,0) baixado_centavos,
           COALESCE(b.baixas_ativas,0) baixas_ativas,
           MAX(0,CAST(ROUND(f.valor*100) AS INTEGER)-COALESCE(b.baixado_centavos,0)) saldo_centavos
    FROM financeiro f
    LEFT JOIN clientes c ON c.id=f.cliente_id
    LEFT JOIN fornecedores fo ON fo.id=f.fornecedor_id
    LEFT JOIN (
        SELECT financeiro_id,SUM(valor_centavos) baixado_centavos,COUNT(*) baixas_ativas
        FROM financeiro_baixas WHERE estornado_em IS NULL GROUP BY financeiro_id
    ) b ON b.financeiro_id=f.id
"""


def apresentar(row, hoje):
    r = dict(row)
    r["baixado"] = r["baixado_centavos"]/100
    r["saldo"] = r["saldo_centavos"]/100
    r["nome_exibicao"] = r["cadastro_nome"] or r["fornecedor_nome"] or r["pessoa"] or "Sem identificação"
    r["documento_exibicao"] = r["cadastro_documento"] or r["fornecedor_documento"] or ""
    r["status"] = "Pago" if r["saldo_centavos"] == 0 else ("Parcial" if r["baixado_centavos"] else "Pendente")
    r["vencida"] = bool(r["saldo_centavos"] and r["vencimento"] and r["vencimento"] < hoje)
    r["vence_hoje"] = bool(r["saldo_centavos"] and r["vencimento"] == hoje)
    return r


def conta(db, item_id, hoje):
    row = db.execute(BASE_QUERY+" WHERE f.id=?", (item_id,)).fetchone()
    if not row:
        raise ValueError("Conta não encontrada.")
    return apresentar(row, hoje)


def contas(db, hoje, tipo=None, cliente_id=None):
    where, params = [], []
    if tipo:
        where.append("f.tipo=?")
        params.append(tipo)
    if cliente_id is not None:
        where.append("f.cliente_id=?")
        params.append(cliente_id)
    sql = BASE_QUERY + (" WHERE "+" AND ".join(where) if where else "")
    sql += " ORDER BY COALESCE(NULLIF(f.vencimento,''),'9999-12-31'),f.id DESC"
    return [apresentar(r, hoje) for r in db.execute(sql, params).fetchall()]


def atualizar_status(db, item_id):
    r = db.execute("""SELECT f.valor, COALESCE(SUM(CASE WHEN b.estornado_em IS NULL
        THEN b.valor_centavos ELSE 0 END),0) pago FROM financeiro f
        LEFT JOIN financeiro_baixas b ON b.financeiro_id=f.id WHERE f.id=? GROUP BY f.id""",
        (item_id,)).fetchone()
    if not r:
        raise ValueError("Conta não encontrada.")
    total = centavos_db(r["valor"])
    status = "Pago" if r["pago"] >= total else ("Parcial" if r["pago"] else "Pendente")
    db.execute("UPDATE financeiro SET status=? WHERE id=?", (status, item_id))
    db.execute("""UPDATE vendas SET status=? WHERE id=(
        SELECT referencia_id FROM financeiro WHERE id=? AND referencia_tipo='Venda'
    )""", (status, item_id))
    return status


def registrar_baixa(db, item_id, valor, data, forma, observacao, token, hoje, origem="Manual"):
    if not token or len(token) > 150:
        raise ValueError("Atualize a página antes de registrar o pagamento.")
    anterior = db.execute("SELECT financeiro_id FROM financeiro_baixas WHERE token=?", (token,)).fetchone()
    if anterior:
        if anterior["financeiro_id"] != item_id:
            raise ValueError("Solicitação já utilizada em outra conta.")
        return False
    r = conta(db, item_id, hoje)
    qtd = centavos(valor)
    if qtd <= 0:
        raise ValueError("O valor do pagamento deve ser maior que zero.")
    if qtd > r["saldo_centavos"]:
        raise ValueError("O pagamento não pode ser maior que o saldo em aberto.")
    data = data_valida(data)
    if data > hoje:
        raise ValueError("A data do pagamento não pode estar no futuro.")
    if forma not in FORMAS:
        raise ValueError("Escolha a forma de pagamento.")
    db.execute("""INSERT INTO financeiro_baixas
        (financeiro_id,valor_centavos,data,forma,observacao,origem,token) VALUES (?,?,?,?,?,?,?)""",
        (item_id,qtd,data,forma,observacao,origem,token))
    atualizar_status(db, item_id)
    return True


def estornar(db, item_id, baixa_id, hoje, motivo='', usuario=''):
    r = db.execute("SELECT * FROM financeiro_baixas WHERE id=? AND financeiro_id=?",
                   (baixa_id,item_id)).fetchone()
    if not r:
        raise ValueError("Pagamento não encontrado.")
    if r["estornado_em"]:
        return False
    db.execute("UPDATE financeiro_baixas SET estornado_em=CURRENT_TIMESTAMP,estorno_motivo=?,estornado_por=? WHERE id=?",
               (motivo or 'Estorno do recebimento/pagamento',usuario,baixa_id))
    atualizar_status(db, item_id)
    return True


def preparar_reabertura_venda(db,venda_id,hoje):
    venda=db.execute('SELECT * FROM vendas WHERE id=?',(venda_id,)).fetchone()
    if not venda:raise ValueError('Venda não encontrada.')
    venda=dict(venda)
    contas_venda=db.execute("SELECT id FROM financeiro WHERE referencia_tipo='Venda' AND referencia_id=? ORDER BY id",(venda_id,)).fetchall()
    if len(contas_venda)>1:raise ValueError('Esta venda possui mais de uma conta. Confira os lançamentos antes de corrigir o pagamento.')
    row=conta(db,contas_venda[0]['id'],hoje) if contas_venda else None
    if row and (row['tipo']!='Entrada' or centavos_db(row['valor'])!=centavos_db(venda['total'])):
        raise ValueError('O valor ou o tipo da conta diverge da venda. Confira o lançamento antes de corrigir.')
    baixas=[dict(r) for r in db.execute('SELECT * FROM financeiro_baixas WHERE financeiro_id=? ORDER BY id',(row['id'],))] if row else []
    campos=('id','status','total','cliente_id','cliente_nome','data','vencimento','forma_pagamento','forma_cobranca','valor_entregue','troco')
    dados=[{c:venda[c] for c in campos},row,baixas]
    assinatura=sha256(json.dumps(dados,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    ativas=[b for b in baixas if not b['estornado_em']]
    cliente_id=(row['cliente_id'] if row else None) or venda['cliente_id']
    cliente=db.execute('SELECT * FROM clientes WHERE id=?',(cliente_id,)).fetchone() if cliente_id else None
    return dict(venda=venda,conta=row,baixas=ativas,recebido_centavos=sum(b['valor_centavos'] for b in ativas),
                assinatura=assinatura,cliente=dict(cliente) if cliente else None,
                pode_reabrir=centavos_db(venda['total'])>0 and (bool(ativas) or venda['status']!='Pendente'))


def cliente_cobranca(db,cliente,form):
    if cliente:return cliente
    escolha=str(form.get('cliente_id','')).strip()
    if escolha=='novo':
        nome=str(form.get('novo_nome','')).strip()
        if not nome or len(nome)>200:raise ValueError('Informe o nome do cliente responsável pela cobrança.')
        cliente_id=db.execute('INSERT INTO clientes(nome,cpf_cnpj,telefone) VALUES (?,?,?)',
            (nome,str(form.get('novo_documento','')).strip()[:40],str(form.get('novo_telefone','')).strip()[:40])).lastrowid
        return dict(id=cliente_id,nome=nome)
    try:cliente_id=int(escolha)
    except ValueError:raise ValueError('Selecione ou cadastre o cliente responsável pelo crediário.')
    cliente=db.execute('SELECT * FROM clientes WHERE id=?',(cliente_id,)).fetchone()
    if not cliente:raise ValueError('Cliente não encontrado.')
    return cliente


def reabrir_venda(db,venda_id,form,hoje,usuario=''):
    """Executar na transação BEGIN IMMEDIATE da rota; preserva a nota e o estoque."""
    token=form.get('token','')
    if not token or len(token)>150:raise ValueError('Atualize a página antes de corrigir o pagamento.')
    anterior=db.execute('SELECT * FROM financeiro_correcoes_venda WHERE token=?',(token,)).fetchone()
    if anterior:
        if anterior['venda_id']!=venda_id:raise ValueError('Esta solicitação já foi utilizada em outra venda.')
        return dict(alterado=False,conta_id=anterior['financeiro_id'])
    estado=preparar_reabertura_venda(db,venda_id,hoje)
    if not hmac.compare_digest(estado['assinatura'].encode(),str(form.get('assinatura','')).encode()):
        raise ValueError('O pagamento ou a venda mudou depois que esta tela foi aberta. Confira os valores atualizados e tente novamente.')
    if not estado['pode_reabrir']:raise ValueError('Esta venda já está pendente ou não possui valor em aberto para corrigir.')
    motivo=str(form.get('motivo','')).strip()
    if not motivo or len(motivo)>500:raise ValueError('Informe o motivo da correção, com até 500 caracteres.')
    vencimento=data_valida(form.get('vencimento'))
    if estado['baixas'] and form.get('confirmar_estorno')!='1':
        raise ValueError('Confirme o estorno dos recebimentos listados para voltar a venda inteira para Pendente.')
    cliente=cliente_cobranca(db,estado['cliente'],form)
    venda=estado['venda'];row=estado['conta']
    for baixa in estado['baixas']:
        estornar(db,row['id'],baixa['id'],hoje,'Correção para Pendente: '+motivo,usuario)
    db.execute("UPDATE vendas SET status='Pendente',vencimento=?,valor_entregue=NULL,troco=NULL WHERE id=?",(vencimento,venda_id))
    if row:
        conta_id=row['id']
        db.execute('UPDATE financeiro SET cliente_id=?,pessoa=?,vencimento=? WHERE id=?',(cliente['id'],cliente['nome'],vencimento,conta_id))
    else:
        conta_id=db.execute("""INSERT INTO financeiro(data,tipo,descricao,valor,forma,status,pessoa,referencia_tipo,referencia_id,cliente_id,vencimento)
            VALUES (?,'Entrada',?,?,?,'Pendente',?,'Venda',?,?,?)""",(venda['data'],f'Venda #{venda_id}',venda['total'],
            forma_cobranca(venda),cliente['nome'],venda_id,cliente['id'],vencimento)).lastrowid
    atualizar_status(db,conta_id)
    db.execute('''INSERT INTO financeiro_correcoes_venda(venda_id,financeiro_id,token,usuario,motivo,estornado_centavos,baixas_ids,
        status_anterior,cliente_cobranca_id,vencimento_anterior,vencimento_novo,dinheiro_anterior,criado_em)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',(venda_id,conta_id,token,usuario,motivo,estado['recebido_centavos'],
        json.dumps([b['id'] for b in estado['baixas']]),venda['status'],cliente['id'],venda['vencimento'],vencimento,
        json.dumps(dict(valor_entregue=venda['valor_entregue'],troco=venda['troco'])),
        datetime.now(ZoneInfo('America/Sao_Paulo')).isoformat(timespec='seconds')))
    return dict(alterado=True,conta_id=conta_id)


def resumo(db, hoje):
    todas = contas(db, hoje)
    recebidos = db.execute("""SELECT f.tipo,COALESCE(SUM(b.valor_centavos),0) total
        FROM financeiro_baixas b JOIN financeiro f ON f.id=b.financeiro_id
        WHERE b.estornado_em IS NULL GROUP BY f.tipo""").fetchall()
    pagos = {r["tipo"]:r["total"]/100 for r in recebidos}
    receber = sum(r["saldo_centavos"] for r in todas if r["tipo"] == "Entrada")/100
    pagar = sum(r["saldo_centavos"] for r in todas if r["tipo"] == "Saída")/100
    return dict(entradas=pagos.get("Entrada",0), saidas=pagos.get("Saída",0), receber=receber, pagar=pagar,
                receber_vencido=sum(r["saldo_centavos"] for r in todas if r["tipo"]=="Entrada" and r["vencida"])/100,
                pagar_vencido=sum(r["saldo_centavos"] for r in todas if r["tipo"]=="Saída" and r["vencida"])/100)


def caixa_periodo(db, inicio, fim, tipo):
    return db.execute("""SELECT COALESCE(SUM(b.valor_centavos),0) total
        FROM financeiro_baixas b JOIN financeiro f ON f.id=b.financeiro_id
        WHERE b.estornado_em IS NULL AND f.tipo=? AND b.data BETWEEN ? AND ?""",
        (tipo,inicio,fim)).fetchone()["total"]/100


def sincronizar_venda(db, venda_id, hoje):
    v = db.execute("SELECT * FROM vendas WHERE id=?", (venda_id,)).fetchone()
    existentes = db.execute("SELECT id FROM financeiro WHERE referencia_tipo='Venda' AND referencia_id=? ORDER BY id", (venda_id,)).fetchall()
    if len(existentes) > 1:
        raise ValueError("Esta venda possui mais de um lançamento financeiro. Confira os lançamentos antes de editar.")
    tem_baixas = False
    if existentes:
        item_id = existentes[0]["id"]
        r = conta(db,item_id,hoje)
        if v['status']=='Pendente' and r['baixado_centavos']:
            raise ValueError('Para desfazer um pagamento já lançado, use Voltar para pendente. O recebimento precisa ser estornado no financeiro.')
        if v['status']=='Pago' and r['saldo_centavos'] and db.execute('SELECT 1 FROM financeiro_baixas WHERE financeiro_id=? LIMIT 1',(item_id,)).fetchone():
            raise ValueError('Registre o recebimento em Ver conta / receber para marcar esta venda como paga.')
        if centavos_db(v["total"]) < r["baixado_centavos"]:
            raise ValueError("O novo total é menor que o valor já recebido. Estorne o recebimento na conta antes de corrigir o recibo.")
        if r["baixado_centavos"] and (v["cliente_id"] or None) != (r["cliente_id"] or None):
            raise ValueError("Esta venda já tem recebimentos. Estorne-os antes de trocar o cliente.")
        tem_baixas = db.execute("SELECT 1 FROM financeiro_baixas WHERE financeiro_id=? LIMIT 1", (item_id,)).fetchone() is not None
        # Não apaga baixas nem troca sua conta de origem ao editar um recibo.
        db.execute("""UPDATE financeiro SET data=?,descricao=?,valor=?,forma=?,pessoa=?,
            cliente_id=?,vencimento=? WHERE id=?""",
            (v["data"],f"Venda #{venda_id}",v["total"],forma_cobranca(v),v["cliente_nome"],v["cliente_id"] or None,v["vencimento"],item_id))
    else:
        item_id = db.execute("""INSERT INTO financeiro
            (data,tipo,descricao,valor,forma,status,pessoa,referencia_tipo,referencia_id,cliente_id,vencimento)
            VALUES (?,'Entrada',?,?,?,'Pendente',?,'Venda',?,?,?)""",
            (v["data"],f"Venda #{venda_id}",v["total"],forma_cobranca(v),v["cliente_nome"],venda_id,v["cliente_id"] or None,v["vencimento"])).lastrowid
    if v["status"] == "Pago" and not tem_baixas and centavos_db(v["total"]) > 0:
        forma = v["forma_pagamento"] if v["forma_pagamento"] in FORMAS else "Outro"
        registrar_baixa(db,item_id,str(centavos_db(v["total"])/100),v["data"],forma,"Pagamento da venda",
                        novo_token(),hoje,origem="Inicial")
    atualizar_status(db,item_id)
    return item_id
