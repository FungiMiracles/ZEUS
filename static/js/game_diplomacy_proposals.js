"use strict";
(() => {
    for(const form of document.querySelectorAll('[data-diplomacy-proposal-form]')){
        form.addEventListener('submit',async event=>{
            event.preventDefault();
            if(form.dataset.busy)return;
            const decision=event.submitter?.value;
            if(!['accept','reject'].includes(decision))return;
            form.dataset.busy='1';
            const buttons=form.querySelectorAll('button'),status=form.querySelector('[data-proposal-result]');
            buttons.forEach(button=>button.disabled=true);status.hidden=false;status.textContent='Zapisywanie…';
            const body=new FormData(form);body.set('decision',decision);
            try{
                const response=await fetch(form.action,{method:'POST',credentials:'same-origin',headers:{Accept:'application/json'},body});
                const data=await response.json();
                if(!response.ok){if(response.status===409)form.dataset.stale='1';throw new Error(data.error||'Nie udało się zapisać odpowiedzi.');}
                window.location.reload();
            }catch(error){status.textContent=error.message;}
            finally{delete form.dataset.busy;if(!form.dataset.stale)buttons.forEach(button=>button.disabled=false);}
        });
    }
    // 28 Nov 2026: decyzja zbiorcza — zaznaczone albo wszystkie otrzymane propozycje
    const bulk=document.querySelector('[data-diplomacy-bulk-form]');
    if(bulk){
        const items=[...document.querySelectorAll('[data-bulk-item]')],all=bulk.querySelector('[data-bulk-select-all]'),status=bulk.querySelector('[data-bulk-result]');
        const buttons=[...bulk.querySelectorAll('button')];
        const refresh=()=>{
            const count=items.filter(item=>item.checked).length;
            bulk.querySelectorAll('[data-scope=selected]').forEach(button=>button.disabled=!count||!!bulk.dataset.busy);
            all.checked=count>0&&count===items.length;all.indeterminate=count>0&&count<items.length;
            items.forEach(item=>item.closest('.diplomacy-proposal-card')?.classList.toggle('is-selected',item.checked));
        };
        items.forEach(item=>item.addEventListener('change',refresh));
        all.addEventListener('change',()=>{items.forEach(item=>item.checked=all.checked);refresh();});
        bulk.addEventListener('submit',async event=>{
            event.preventDefault();
            if(bulk.dataset.busy)return;
            const button=event.submitter,decision=button?.value,scope=button?.dataset.scope;
            if(!['accept','reject'].includes(decision)||!['selected','all'].includes(scope))return;
            const count=scope==='all'?items.length:items.filter(item=>item.checked).length;
            if(!count)return;
            const verb=decision==='accept'?'zaakceptować':'odrzucić';
            if(!window.confirm(`Czy na pewno ${verb} ${scope==='all'?'wszystkie':'zaznaczone'} propozycje (${count})?`))return;
            bulk.dataset.busy='1';buttons.forEach(item=>item.disabled=true);status.hidden=false;status.textContent='Zapisywanie…';
            const body=new FormData(bulk);body.set('decision',decision);body.set('scope',scope);
            if(scope==='all')body.delete('ids');
            try{
                const response=await fetch(bulk.action,{method:'POST',credentials:'same-origin',headers:{Accept:'application/json'},body});
                const data=await response.json();
                if(!response.ok&&!data.message)throw new Error(data.error||'Nie udało się zapisać odpowiedzi.');
                status.textContent=data.message||data.error;
                if(data.done||data.expired)window.setTimeout(()=>window.location.reload(),1400);
            }catch(error){status.textContent=error.message;}
            finally{delete bulk.dataset.busy;buttons.filter(item=>item.dataset.scope==='all').forEach(item=>item.disabled=false);refresh();}
        });
        refresh();
    }
})();
