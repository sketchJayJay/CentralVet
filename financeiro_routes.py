"""Telas de contas a pagar, receber e ficha de crediário."""
import hmac
from datetime import date, timedelta
from flask import request, render_template, redirect, url_for, flash, session, abort
import financeiro_service as fs
import ajustes_financeiros as ajustes


def registrar_rotas(app, get_db, backup_db, login_required, today_str):
    @app.context_processor
    def formularios_financeiros():
        if "financeiro_csrf" not in session:
            session["financeiro_csrf"] = fs.novo_token()
        return dict(financeiro_csrf=session["financeiro_csrf"], financeiro_token=fs.novo_token,
                    formas_financeiras=fs.FORMAS,formas_cobranca=ajustes.FORMAS_COBRANCA,forma_cobranca=fs.forma_cobranca)

    def proteger():
        esperado = session.get("financeiro_csrf", "")
        recebido = request.form.get("csrf_token", "")
        if not esperado or not hmac.compare_digest(esperado.encode(), recebido.encode()):
            abort(400, "A sessão do formulário expirou. Atualize a página e tente novamente.")

    @app.route('/vendas/<int:venda_id>/pagamento',methods=['GET','POST'])
    @login_required
    def editar_pagamento_venda(venda_id):
        valores={}
        if request.method=='POST':
            proteger();valores=request.form.to_dict()
            try:
                with get_db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    resultado=ajustes.salvar_pagamento(db,venda_id,request.form,today_str(),session.get('user') or 'Administrador')
                if resultado['alterado']:backup_db('pagamento-venda-editado')
                flash('Pagamento atualizado. Financeiro e crediário conferidos.' if resultado['alterado'] else 'Este ajuste já foi salvo. Confira a situação atual.','ok')
                return redirect(url_for('recibo_venda',venda_id=venda_id))
            except ValueError as exc:
                flash(str(exc),'erro');valores.pop('confirmar_estorno',None)
        with get_db() as db:
            try:estado=ajustes.estado_venda(db,venda_id,today_str())
            except ValueError as exc:
                flash(str(exc),'erro');return redirect(url_for('vendas'))
            clientes=db.execute('SELECT * FROM clientes ORDER BY nome').fetchall() if not estado['cliente'] else []
        if not valores:
            valores=dict(acao=request.args.get('acao') if request.args.get('acao') in ('pago','pendente') else 'manter',forma_cobranca=estado['forma_cobranca'],motivo='Correção dos dados de pagamento.',
                vencimento=(estado['conta']['vencimento'] if estado['conta'] else '') or estado['venda']['vencimento']
                or ((date.fromisoformat(today_str())+timedelta(days=30)).isoformat() if estado['saldo_centavos'] else ''),data_recebimento=today_str())
        return render_template('venda_pagamento_editar.html',estado=estado,valores=valores,clientes=clientes,hoje=today_str(),
            vencimento_padrao=(date.fromisoformat(today_str())+timedelta(days=30)).isoformat())

    @app.route('/vendas/<int:venda_id>/corrigir-pagamento',methods=['GET','POST'])
    @login_required
    def corrigir_pagamento_venda(venda_id):
        valores={}
        if request.method=='POST':
            proteger()
            valores=request.form.to_dict()
            try:
                with get_db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    resultado=fs.reabrir_venda(db,venda_id,request.form,today_str(),session.get('user') or 'Administrador')
                if resultado['alterado']:backup_db('venda-pagamento-corrigido')
                flash('Venda corrigida para Pendente e saldo do crediário atualizado. A correção ficou no histórico.' if resultado['alterado']
                      else 'Esta correção já foi aplicada. Confira a situação atual da venda.','ok')
                return redirect(url_for('recibo_venda',venda_id=venda_id))
            except ValueError as exc:
                flash(str(exc),'erro')
                # Renova a confirmação após qualquer erro ou mudança de valores.
                valores.pop('confirmar_estorno',None)
        with get_db() as db:
            try:estado=fs.preparar_reabertura_venda(db,venda_id,today_str())
            except ValueError as exc:
                flash(str(exc),'erro')
                return redirect(url_for('vendas'))
            clientes=db.execute('SELECT * FROM clientes ORDER BY nome').fetchall() if not estado['cliente'] else []
        if not valores:
            valores=dict(motivo='Pagamento marcado como pago por engano.',
                vencimento=(estado['conta']['vencimento'] if estado['conta'] else '') or estado['venda']['vencimento']
                    or (date.fromisoformat(today_str())+timedelta(days=30)).isoformat())
        return render_template('venda_pagamento_corrigir.html',estado=estado,valores=valores,clientes=clientes)

    def pagina_contas(tipo):
        hoje = today_str()
        q = request.args.get("q", "").strip()
        status = request.args.get("status", "abertas")
        inicio = request.args.get("inicio", "")
        fim = request.args.get("fim", "")
        visao = request.args.get("visao", "clientes" if tipo=="Entrada" else "contas")
        with get_db() as db:
            todas = fs.contas(db, hoje, tipo)
        mes=request.args.get('mes',hoje[:7]) if tipo=='Saída' else 'todos'
        try:periodo=ajustes.periodo_contas(todas,mes)
        except ValueError as exc:abort(400,str(exc))
        sem_vencimento=sum(not r['vencimento'] for r in todas)
        cards = dict(total=sum(r["saldo_centavos"] for r in periodo)/100,
                     original=sum(fs.centavos_db(r['valor']) for r in periodo)/100,
                     vencidas=sum(r["saldo_centavos"] for r in periodo if r["vencida"])/100,
                     hoje=sum(r["saldo_centavos"] for r in periodo if r["vence_hoje"])/100,
                     quitado=sum(r["baixado_centavos"] for r in periodo)/100)
        rows = []
        for r in periodo:
            if status == "abertas" and not r["saldo_centavos"]: continue
            if status == "vencidas" and not r["vencida"]: continue
            if status == "hoje" and not r["vence_hoje"]: continue
            if status == "pagas" and r["saldo_centavos"]: continue
            if inicio and (not r["vencimento"] or r["vencimento"] < inicio): continue
            if fim and (not r["vencimento"] or r["vencimento"] > fim): continue
            texto = " ".join(str(r.get(k) or "") for k in ("nome_exibicao","documento_exibicao","descricao","documento","cadastro_telefone","id"))
            numeros_q = "".join(c for c in q if c.isdigit())
            numeros_doc = "".join(c for c in r["documento_exibicao"] if c.isdigit())
            busca_documento = numeros_q and not any(c.isalpha() for c in q) and numeros_q in numeros_doc
            if q and q.casefold() not in texto.casefold() and not busca_documento:
                continue
            rows.append(r)
        grupos = {}
        sem_cadastro = []
        for r in rows:
            if not r["cliente_id"]:
                sem_cadastro.append(r)
                continue
            g = grupos.setdefault(r["cliente_id"], dict(id=r["cliente_id"], nome=r["nome_exibicao"],
                cpf_cnpj=r["documento_exibicao"], telefone=r["cadastro_telefone"], saldo_centavos=0,
                vencido_centavos=0, quantidade=0, vencimento=""))
            g["saldo_centavos"] += r["saldo_centavos"]
            g["vencido_centavos"] += r["saldo_centavos"] if r["vencida"] else 0
            g["quantidade"] += 1
            if r["saldo_centavos"] and r["vencimento"] and (not g["vencimento"] or r["vencimento"] < g["vencimento"]):
                g["vencimento"] = r["vencimento"]
        grupos = sorted(grupos.values(), key=lambda g:(-g["vencido_centavos"],-g["saldo_centavos"],g["nome"].casefold()))
        return render_template("contas.html", tipo=tipo, rows=rows, cards=cards, q=q, status=status,
            inicio=inicio, fim=fim, visao=visao, grupos=grupos, sem_cadastro=sem_cadastro, hoje=hoje,
            mes=mes,sem_vencimento=sem_vencimento,saldo_lista=sum(r['saldo_centavos'] for r in rows)/100)

    @app.route("/financeiro", methods=["GET", "POST"])
    @login_required
    def financeiro():
        if request.method == "POST":
            return nova_conta()
        hoje = today_str()
        with get_db() as db:
            cards = fs.resumo(db, hoje)
            proximas = [r for r in fs.contas(db,hoje) if r["saldo_centavos"]][:8]
            baixas = db.execute("""SELECT b.*,f.tipo,f.descricao,f.id conta_id,COALESCE(c.nome,f.pessoa) pessoa
                FROM financeiro_baixas b JOIN financeiro f ON f.id=b.financeiro_id
                LEFT JOIN clientes c ON c.id=f.cliente_id
                WHERE b.estornado_em IS NULL ORDER BY b.data DESC,b.id DESC LIMIT 10""").fetchall()
        return render_template("financeiro.html",cards=cards,proximas=proximas,baixas=baixas,hoje=hoje)

    @app.route("/financeiro/pagar")
    @login_required
    def contas_pagar():
        return pagina_contas("Saída")

    @app.route("/financeiro/receber")
    @login_required
    def contas_receber():
        return pagina_contas("Entrada")

    def render_form(row, erro=False):
        with get_db() as db:
            clientes = db.execute("SELECT * FROM clientes ORDER BY nome").fetchall()
            fornecedores = db.execute("SELECT * FROM fornecedores ORDER BY nome").fetchall()
            assinatura=ajustes.assinatura(ajustes.estado_conta(db,row['id'],today_str())) if row.get('id') else ''
        return render_template("conta_form.html",row=row,clientes=clientes,fornecedores=fornecedores,
                               erro=erro,hoje=today_str(),assinatura_conta=assinatura)

    def ler_conta(db, antiga=None):
        venda = antiga and antiga["referencia_tipo"]=="Venda"
        tipo = antiga["tipo"] if antiga else request.form.get("tipo", "Saída")
        if tipo not in ("Entrada","Saída"): raise ValueError("Escolha contas a pagar ou a receber.")
        descricao = (antiga["descricao"] if venda else request.form.get("descricao","")).strip()
        if not descricao: raise ValueError("Informe a descrição da conta.")
        total = fs.centavos(antiga["valor"] if venda else request.form.get("valor"))
        if total <= 0: raise ValueError("O valor da conta deve ser maior que zero.")
        if antiga and total < antiga["baixado_centavos"]:
            raise ValueError("O valor não pode ser menor que o total já pago. Estorne a baixa antes de corrigir.")
        data = antiga["data"] if venda else fs.data_valida(request.form.get("data") or today_str())
        vencimento = fs.data_valida(request.form.get("vencimento"))
        pessoa = request.form.get("pessoa","").strip()
        documento = request.form.get("documento","").strip()
        cliente_id = fornecedor_id = None
        if venda:
            cliente_id = antiga["cliente_id"]
            pessoa = antiga["pessoa"]
        elif tipo == "Entrada":
            escolha = request.form.get("cliente_id", "")
            if escolha and escolha != "novo":
                c = db.execute("SELECT * FROM clientes WHERE id=?", (escolha,)).fetchone()
                if not c: raise ValueError("Cliente não encontrado.")
                cliente_id,pessoa = c["id"],c["nome"]
            else:
                pessoa = request.form.get("novo_nome","").strip()
                if not pessoa: raise ValueError("Selecione um cliente ou informe o nome no novo cadastro.")
                cliente_id = db.execute("INSERT INTO clientes (nome,cpf_cnpj,telefone) VALUES (?,?,?)",
                    (pessoa,request.form.get("novo_documento","").strip(),request.form.get("novo_telefone","").strip())).lastrowid
        else:
            escolha = request.form.get("fornecedor_id", "")
            if escolha:
                c = db.execute("SELECT * FROM fornecedores WHERE id=?", (escolha,)).fetchone()
                if not c: raise ValueError("Fornecedor não encontrado.")
                fornecedor_id,pessoa = c["id"],c["nome"]
            if not pessoa: raise ValueError("Informe o fornecedor ou a pessoa que vai receber.")
        if antiga and antiga["baixado_centavos"] and (cliente_id or None)!=(antiga["cliente_id"] or None):
            raise ValueError("Esta conta tem recebimentos. Estorne-os antes de trocar o cliente.")
        forma=antiga['forma'] if venda else request.form.get('forma','Boleto' if tipo=='Saída' else 'Outro')
        if not venda and forma not in fs.FORMAS and not (antiga and forma==(antiga['forma'] or '')):
            raise ValueError('Escolha a forma de pagamento da conta.')
        return dict(tipo=tipo,descricao=descricao,valor=total/100,data=data,vencimento=vencimento,
                    pessoa=pessoa,documento=documento,cliente_id=cliente_id,fornecedor_id=fornecedor_id,
                    forma=forma,
                    codigo_barras=request.form.get("codigo_barras","").strip(),
                    observacao=request.form.get("observacao","").strip())

    @app.route("/financeiro/contas/nova", methods=["GET","POST"])
    @login_required
    def nova_conta():
        tipo = "Entrada" if request.args.get("tipo")=="Entrada" else "Saída"
        row = dict(id=None,tipo=tipo,data=today_str(),status="Pendente",forma="Boleto" if tipo=="Saída" else "Outro",
                   criacao_token=fs.novo_token())
        if request.method == "POST":
            proteger()
            row.update(request.form.to_dict())
            try:
                with get_db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    token = request.form.get("criacao_token","")
                    if not token or len(token)>150: raise ValueError("Atualize o formulário e tente novamente.")
                    anterior = db.execute("SELECT id FROM financeiro WHERE criacao_token=?", (token,)).fetchone()
                    if anterior: return redirect(url_for("ver_conta",item_id=anterior["id"]))
                    valores = ler_conta(db)
                    if request.form.get("status") not in ("Pago","Pendente"):
                        raise ValueError("Escolha o status da conta.")
                    item_id = db.execute("""INSERT INTO financeiro
                        (tipo,descricao,valor,data,vencimento,pessoa,documento,cliente_id,fornecedor_id,forma,codigo_barras,observacao,status,criacao_token)
                        VALUES (:tipo,:descricao,:valor,:data,:vencimento,:pessoa,:documento,:cliente_id,:fornecedor_id,:forma,:codigo_barras,:observacao,'Pendente',:criacao_token)""",
                        dict(valores,criacao_token=token)).lastrowid
                    if request.form.get("status") == "Pago":
                        fs.registrar_baixa(db,item_id,str(valores["valor"]),request.form.get("data_pagamento") or today_str(),
                                          valores["forma"],"Baixa no cadastro",fs.novo_token(),today_str())
                backup_db("conta-criada")
                flash("Conta salva.", "ok")
                return redirect(url_for("ver_conta",item_id=item_id))
            except ValueError as exc:
                flash(str(exc),"erro")
        return render_form(row)

    @app.route("/financeiro/contas/<int:item_id>")
    @login_required
    def ver_conta(item_id):
        with get_db() as db:
            try: row = fs.conta(db,item_id,today_str())
            except ValueError:
                flash("Conta não encontrada.","erro")
                return redirect(url_for("financeiro"))
            baixas = db.execute("SELECT * FROM financeiro_baixas WHERE financeiro_id=? ORDER BY data DESC,id DESC",(item_id,)).fetchall()
            correcoes=db.execute('SELECT * FROM financeiro_correcoes_venda WHERE financeiro_id=? ORDER BY id DESC',(item_id,)).fetchall()
            alteracoes=db.execute('SELECT * FROM financeiro_alteracoes WHERE financeiro_id=? ORDER BY id DESC',(item_id,)).fetchall()
        return render_template("conta_detalhe.html",row=row,baixas=baixas,correcoes=correcoes,alteracoes=alteracoes,hoje=today_str())

    @app.route("/financeiro/contas/<int:item_id>/editar", methods=["GET","POST"])
    @login_required
    def editar_conta(item_id):
        with get_db() as db:
            try: row = fs.conta(db,item_id,today_str())
            except ValueError:
                flash("Conta não encontrada.","erro")
                return redirect(url_for("financeiro"))
        if request.method == "POST":
            proteger()
            try:
                with get_db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    token=request.form.get('token','')
                    if not token or len(token)>150:raise ValueError('Atualize a página antes de editar a conta.')
                    repetido=db.execute('SELECT financeiro_id FROM financeiro_alteracoes WHERE token=?',(token,)).fetchone()
                    if repetido:
                        if repetido['financeiro_id']!=item_id:raise ValueError('Solicitação já usada em outra conta.')
                        flash('Esta alteração já foi salva.','ok');return redirect(url_for('ver_conta',item_id=item_id))
                    antes=ajustes.estado_conta(db,item_id,today_str())
                    ajustes.conferir_assinatura(ajustes.assinatura(antes),request.form.get('assinatura'))
                    antiga=fs.conta(db,item_id,today_str())
                    valores=ler_conta(db,antiga)
                    db.execute("""UPDATE financeiro SET descricao=:descricao,valor=:valor,data=:data,
                        vencimento=:vencimento,pessoa=:pessoa,documento=:documento,cliente_id=:cliente_id,
                        fornecedor_id=:fornecedor_id,forma=:forma,codigo_barras=:codigo_barras,observacao=:observacao
                        WHERE id=:id""",dict(valores,id=item_id))
                    if antiga["referencia_tipo"]=="Venda":
                        db.execute("UPDATE vendas SET vencimento=? WHERE id=?",(valores["vencimento"],antiga["referencia_id"]))
                    fs.atualizar_status(db,item_id)
                    depois=ajustes.estado_conta(db,item_id,today_str())
                    resumo=f"Vencimento: {antiga['vencimento'] or 'sem data'} → {valores['vencimento']}. Valor: {antiga['valor']:.2f} → {valores['valor']:.2f}."
                    ajustes.registrar_historico(db,item_id,antiga['referencia_id'] if antiga['referencia_tipo']=='Venda' else None,
                        token,'Edição da conta','Correção do cadastro da conta',session.get('user') or 'Administrador',antes,depois,resumo)
                backup_db("conta-editada")
                flash("Conta atualizada. Histórico de pagamentos preservado.","ok")
                return redirect(url_for("ver_conta",item_id=item_id))
            except ValueError as exc:
                flash(str(exc),"erro")
                row.update(request.form.to_dict())
        return render_form(row)

    @app.route("/financeiro/<int:item_id>/pagar", methods=["POST"])
    @login_required
    def financeiro_pagar(item_id):
        proteger()
        try:
            with get_db() as db:
                db.execute("BEGIN IMMEDIATE")
                registrado=fs.registrar_baixa(db,item_id,request.form.get("valor"),request.form.get("data"),request.form.get("forma"),
                    request.form.get("observacao","").strip(),request.form.get("token"),today_str())
            if registrado: backup_db("conta-baixada")
            flash("Pagamento registrado." if registrado else "Este pagamento já foi registrado.","ok")
        except ValueError as exc:
            flash(str(exc),"erro")
        return redirect(url_for("ver_conta",item_id=item_id))

    @app.route("/financeiro/contas/<int:item_id>/baixas/<int:baixa_id>/estornar", methods=["POST"])
    @login_required
    def estornar_baixa(item_id,baixa_id):
        proteger()
        try:
            with get_db() as db:
                db.execute("BEGIN IMMEDIATE")
                alterado=fs.estornar(db,item_id,baixa_id,today_str(),usuario=session.get('user') or 'Administrador')
            if alterado: backup_db("baixa-estornada")
            flash("Baixa estornada e saldo atualizado.","ok")
        except ValueError as exc:
            flash(str(exc),"erro")
        return redirect(url_for("ver_conta",item_id=item_id))

    @app.route("/financeiro/<int:item_id>/excluir", methods=["POST"])
    @login_required
    def financeiro_excluir(item_id):
        proteger()
        try:
            with get_db() as db:
                db.execute("BEGIN IMMEDIATE")
                row=fs.conta(db,item_id,today_str())
                if row["referencia_tipo"]=="Venda":
                    raise ValueError("Este lançamento pertence a uma venda. Use Excluir recibo na venda para ajustar também o estoque.")
                if db.execute("SELECT 1 FROM financeiro_baixas WHERE financeiro_id=? LIMIT 1",(item_id,)).fetchone():
                    raise ValueError("Esta conta possui histórico de pagamentos. O histórico deve ser preservado; use Estornar para corrigir uma baixa.")
                db.execute("DELETE FROM financeiro WHERE id=?",(item_id,))
            backup_db("conta-excluida")
            flash("Conta excluída.","ok")
            return redirect(url_for("contas_receber" if row["tipo"]=="Entrada" else "contas_pagar"))
        except ValueError as exc:
            flash(str(exc),"erro")
            return redirect(url_for("ver_conta",item_id=item_id))

    @app.route("/financeiro/crediario/<int:cliente_id>")
    @login_required
    def crediario_cliente(cliente_id):
        hoje=today_str()
        with get_db() as db:
            cliente=db.execute("SELECT * FROM clientes WHERE id=?",(cliente_id,)).fetchone()
            if not cliente:
                flash("Cliente não encontrado.","erro")
                return redirect(url_for("contas_receber"))
            rows=fs.contas(db,hoje,"Entrada",cliente_id)
            baixas=db.execute("""SELECT b.*,f.descricao FROM financeiro_baixas b
                JOIN financeiro f ON f.id=b.financeiro_id WHERE f.cliente_id=? AND f.tipo='Entrada'
                ORDER BY b.data DESC,b.id DESC""",(cliente_id,)).fetchall()
        saldo=sum(r["saldo_centavos"] for r in rows)/100
        recebido=sum(r["baixado_centavos"] for r in rows)/100
        vencido=sum(r["saldo_centavos"] for r in rows if r["vencida"])/100
        return render_template("crediario_cliente.html",cliente=cliente,rows=rows,baixas=baixas,
                               saldo=saldo,recebido=recebido,vencido=vencido,hoje=hoje)

    @app.route("/financeiro/crediario/<int:cliente_id>/receber", methods=["POST"])
    @login_required
    def receber_cliente(cliente_id):
        proteger()
        try:
            with get_db() as db:
                db.execute("BEGIN IMMEDIATE")
                token=request.form.get("token","")
                if not token or len(token)>100: raise ValueError("Atualize a página e tente novamente.")
                anterior=db.execute("SELECT cliente_id FROM financeiro_lotes WHERE token=?",(token,)).fetchone()
                if anterior:
                    if anterior["cliente_id"] != cliente_id: raise ValueError("Solicitação já utilizada.")
                    flash("Este recebimento já foi registrado.","ok")
                    return redirect(url_for("crediario_cliente",cliente_id=cliente_id))
                abertas=[r for r in fs.contas(db,today_str(),"Entrada",cliente_id) if r["saldo_centavos"]]
                valor=fs.centavos(request.form.get("valor"))
                if valor<=0 or valor>sum(r["saldo_centavos"] for r in abertas):
                    raise ValueError("Informe um valor maior que zero e até o saldo devedor do cliente.")
                db.execute("INSERT INTO financeiro_lotes (token,cliente_id) VALUES (?,?)",(token,cliente_id))
                restante=valor
                for r in abertas:
                    if not restante: break
                    parcela=min(restante,r["saldo_centavos"])
                    fs.registrar_baixa(db,r["id"],str(parcela/100),request.form.get("data"),request.form.get("forma"),
                        request.form.get("observacao","").strip() or "Recebimento na ficha do cliente",
                        token+":"+str(r["id"]),today_str())
                    restante-=parcela
            backup_db("crediario-recebido")
            flash("Recebimento registrado, abatendo primeiro as contas com vencimento mais antigo.","ok")
        except ValueError as exc:
            flash(str(exc),"erro")
        return redirect(url_for("crediario_cliente",cliente_id=cliente_id))
