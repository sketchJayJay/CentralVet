(() => {
  const cliente=document.getElementById('correcao-cliente');
  const painel=document.getElementById('correcao-novo-cliente');
  if(!cliente || !painel)return;
  function atualizar(){
    const novo=cliente.value==='novo';
    painel.hidden=!novo;
    painel.querySelectorAll('input').forEach(input=>{input.disabled=!novo;});
    document.getElementById('correcao-nome').required=novo;
  }
  cliente.addEventListener('change',atualizar);atualizar();
})();
