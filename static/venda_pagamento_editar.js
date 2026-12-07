(() => {
  const form=document.getElementById('pagamento-editar');
  if(!form)return;
  const acao=document.getElementById('pagamento-acao');
  const cliente=document.getElementById('pagamento-cliente-id');
  function grupo(id,visivel){
    const el=document.getElementById(id);if(!el)return;
    el.hidden=!visivel;
    el.querySelectorAll('input,select').forEach(c=>{c.disabled=!visivel;});
  }
  function atualizar(){
    const pendente=acao.value==='pendente';
    const aberto=pendente || (acao.value==='manter' && Number(form.dataset.saldo)>0);
    const receber=acao.value==='pago' && Number(form.dataset.saldo)>0;
    grupo('pagamento-receber',receber);
    document.querySelectorAll('#pagamento-receber input,#pagamento-receber select').forEach(c=>c.required=receber);
    grupo('pagamento-estorno',pendente);
    const confirmar=form.querySelector('[name=confirmar_estorno]');
    if(confirmar)confirmar.required=pendente;
    const baixas=document.getElementById('pagamento-baixas');
    if(baixas)baixas.querySelectorAll('select').forEach(c=>{c.disabled=pendente;});
    const titulo=document.getElementById('pagamento-baixas-titulo');
    const ajuda=document.getElementById('pagamento-baixas-ajuda');
    if(titulo)titulo.textContent=pendente?'Recebimentos que serão estornados':'Formas dos recebimentos já registrados';
    if(ajuda)ajuda.textContent=pendente?'Confira as datas e os valores antes de confirmar o estorno.':'Se um recebimento foi lançado com a forma errada, corrija na linha correspondente. As datas e os valores são mantidos.';
    const vencimento=document.getElementById('pagamento-vencimento');
    vencimento.required=aberto;
    if(aberto && !vencimento.value)vencimento.value=form.dataset.vencimentoPadrao || '';
    grupo('pagamento-cliente',aberto);
    if(cliente){
      cliente.required=aberto;
      const novo=aberto && cliente.value==='novo';
      grupo('pagamento-novo-cliente',novo);
      form.querySelector('[name=novo_nome]').required=novo;
    }
  }
  acao.addEventListener('change',atualizar);
  if(cliente)cliente.addEventListener('change',atualizar);
  atualizar();
})();
