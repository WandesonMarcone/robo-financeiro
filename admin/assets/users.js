async function loadUsersPanel(){
  if(!state.api||!state.token){view('configuracoes');return}
  try{
    const usersPayload=await api('/api/admin/users');
    const users=usersPayload.users||[];
    $('#users-list').innerHTML=users.map(x=>`<div class="health"><div><span>${esc(x.name)} <small>· ${esc(x.role)}</small></span><b class="${x.active&&x.alerts_active?'ok':'neutral'}">${x.alerts_active?'Alertas ativos':'Alertas desativados'}</b></div><small>${x.favorites} favorito(s) · ${esc(x.status)} · última notificação: ${formatDateTime(x.last_notification)}</small></div>`).join('')||'<p class="empty">Nenhum usuário cadastrado foi encontrado.</p>';
  }catch(e){$('#users-list').innerHTML=`<p class="empty">${esc(e.message)}</p>`}
}
document.querySelector('#refresh-users')?.addEventListener('click',loadUsersPanel);
