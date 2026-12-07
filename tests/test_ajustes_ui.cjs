// Testa os controles do HTML renderizado pelo Flask com dados sintéticos.
// Requer jsdom no ambiente de teste; não abre WhatsApp nem transmite notas.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const {JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'..');
const output=execFileSync('python3',['-c',`
import sys,json
sys.path.insert(0,'tests')
import test_ajustes_dezembro as t
b=t.AjustesFinanceirosTests();b.setUp()
try:
 pago=b.venda()
 pendente=b.pendente(cliente=False)
 boleto=b.boleto()
 docs={
  'pago':b.client.get(f'/vendas/{pago}/pagamento').get_data(as_text=True),
  'pendente':b.client.get(f'/vendas/{pendente}/pagamento').get_data(as_text=True),
  'boleto':b.client.get(f'/financeiro/contas/{boleto}/editar').get_data(as_text=True),
  'mes':b.client.get('/financeiro/pagar?mes=2026-12').get_data(as_text=True)
 }
 print('TELAS_JSON='+json.dumps(docs))
finally:b.doCleanups()
`],{cwd:root,encoding:'utf8'});
const docs=JSON.parse(output.split('TELAS_JSON=')[1]);
const script=fs.readFileSync(path.join(root,'static/venda_pagamento_editar.js'),'utf8');
function abrir(html){const d=new JSDOM(html,{url:'https://centralvet.example',runScripts:'outside-only'});d.window.eval(script);return d;}
{
 const d=abrir(docs.pago),w=d.window,get=id=>w.document.getElementById(id);
 const f=get('pagamento-editar'),acao=get('pagamento-acao');
 assert.equal(get('pagamento-receber').hidden,true);
 assert.equal(f.querySelector('[name=confirmar_estorno]').required,false);
 acao.value='pendente';acao.dispatchEvent(new w.Event('change'));
 assert.equal(get('pagamento-estorno').hidden,false);
 assert.equal(get('pagamento-baixas').hidden,false,'A lista de recebimentos deve continuar visível para conferir o estorno.');
 assert.equal(get('pagamento-baixas').querySelector('select').disabled,true);
 assert.match(get('pagamento-baixas-titulo').textContent,/serão estornados/);
 assert.equal(f.checkValidity(),false);
 f.querySelector('[name=confirmar_estorno]').checked=true;
 assert.equal(f.checkValidity(),true);
 acao.value='manter';acao.dispatchEvent(new w.Event('change'));
 assert.equal(get('pagamento-estorno').hidden,true);
 assert.equal(f.querySelector('[name=confirmar_estorno]').disabled,true);
 assert.equal(get('pagamento-baixas').querySelector('select').disabled,false);
 d.window.close();
}
{
 const d=abrir(docs.pendente),w=d.window,get=id=>w.document.getElementById(id);
 const f=get('pagamento-editar'),acao=get('pagamento-acao'),cliente=get('pagamento-cliente-id');
 assert.equal(get('pagamento-cliente').hidden,false);assert.equal(cliente.required,true);
 cliente.value='novo';cliente.dispatchEvent(new w.Event('change'));
 assert.equal(get('pagamento-novo-cliente').hidden,false);
 f.querySelector('[name=novo_nome]').value='';assert.equal(f.checkValidity(),false);
 f.querySelector('[name=novo_nome]').value='Cliente da cobrança';assert.equal(f.checkValidity(),true);
 acao.value='pago';acao.dispatchEvent(new w.Event('change'));
 assert.equal(get('pagamento-cliente').hidden,true);assert.equal(cliente.disabled,true);
 assert.equal(get('pagamento-receber').hidden,false);
 assert.equal(f.checkValidity(),false);
 f.querySelector('[name=forma_recebimento]').value='Pix';assert.equal(f.checkValidity(),true);
 d.window.close();
}
{
 const d=new JSDOM(docs.boleto),f=d.window.document.querySelector('form[data-single-submit]');
 assert.ok(f.querySelector('[name=assinatura]').value);assert.ok(f.querySelector('[name=token]').value);
 assert.equal(f.querySelector('[name=data]').readOnly,false);assert.equal(f.querySelector('[name=vencimento]').readOnly,false);
 assert.equal(f.checkValidity(),true);d.window.close();
}
{
 const d=new JSDOM(docs.mes),doc=d.window.document;
 assert.equal(doc.getElementById('contas-mes').value,'2026-12');
 assert.equal(doc.querySelector('.finance-filters [name=mes]').value,'2026-12');
 const links=[...doc.querySelectorAll('.finance-metrics a')];
 assert.ok(links.every(a=>a.href.includes('mes=2026-12')));
 assert.ok(doc.querySelector('a[href$="/editar"]'));d.window.close();
}
console.log('4 fluxos da interface aprovados: estorno, recebimento/cliente, edição de boleto e filtro mensal.');
