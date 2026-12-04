(() => {
    'use strict';
    // Ekran handlu. 22 Nov 2026: oferta bez wyboru transportu (towar w magazynie sprzedającego); kupujący wybiera drogę
    // dostawy (kolej / morze / powietrze, trasy przez różne państwa tranzytowe); cło lądowe; miasta, tory i pociągi na mapie.
    const node=document.getElementById('trade-config');if(!node)return;
    const config=JSON.parse(node.textContent);let state=config,selectedOffer=null,deliveryOptions=[],chosenOption=null,anchor=Date.parse(state.gameNow),realAnchor=performance.now(),refreshing=false;
    const make=(tag,text)=>{const node=document.createElement(tag);if(text!=null)node.textContent=text;return node;};
    const number=value=>new Intl.NumberFormat('pl-PL').format(value),error=document.getElementById('trade-error'),status=document.getElementById('trade-status');
    const offerForm=document.getElementById('trade-offer-form'),dialog=document.getElementById('trade-buy-dialog'),buyForm=document.getElementById('trade-buy-form');
    const MODE_LABELS={land:'Kolej',sea:'Droga morska',air:'Droga lotnicza'},SPEEDS={land:config.railSpeed||120,sea:config.shipSpeed,air:config.airSpeed};
    function uuid(){return crypto.randomUUID?crypto.randomUUID():'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,c=>{const r=crypto.getRandomValues(new Uint8Array(1))[0]&15;return(c==='x'?r:r&3|8).toString(16);});}
    const requests=new Map();
    async function post(payload){const signature=JSON.stringify(payload);if(!requests.has(signature))requests.set(signature,uuid());const response=await fetch(config.changeUrl,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':config.csrf},body:JSON.stringify({...payload,request_id:requests.get(signature)})});const result=await response.json();if(!response.ok)throw new Error(result.error||'Operacja nie powiodła się.');requests.delete(signature);return result;}
    function cents(value){const match=/^(\d+)(?:\.(\d{1,2}))?$/.exec(String(value));return match?BigInt(match[1])*100n+BigInt((match[2]||'').padEnd(2,'0')):null;}
    function money(value){return typeof value==='bigint'?window.GameMoney.formatCents(value):window.GameMoney.format(value);}
    const dateTime=value=>new Intl.DateTimeFormat('pl-PL',{timeZone:'UTC',dateStyle:'short',timeStyle:'short'}).format(new Date(value));
    // 12 Nov 2026: cena w MLN albo MLD (przełącznik); poniżej 1 MLD przełącznik sam przechodzi na MLN; minimum 1 MLN.
    const unit=()=>offerForm.querySelector('[name="price_unit"]:checked')?.value||'MLD';
    function parsePrice(){const raw=offerForm.elements.price.value.trim().replace(/[\s ]/g,'').replace(',','.');const m=/^(\d+)(?:\.(\d{1,3}))?$/.exec(raw);if(!m)return null;
        const scale=unit()==='MLD'?1000000000n:1000000n,frac=(m[2]||'');if(unit()==='MLN'&&frac&&/[1-9]/.test(frac))return null;
        return BigInt(m[1])*scale+(unit()==='MLD'?BigInt(frac.padEnd(3,'0'))*1000000n:0n);}
    const inputPrice=()=>{const value=parsePrice();return value!=null&&value>0n?value.toString():'';};
    function autoUnit(){if(unit()!=='MLD')return;const value=parsePrice();if(value!=null&&value>0n&&value<1000000000n){offerForm.querySelector('[name="price_unit"][value="MLN"]').checked=true;offerForm.elements.price.value=String(value/1000000n);}}
    offerForm.elements.price.addEventListener('change',()=>{autoUnit();updateOffer();});
    for(const radio of offerForm.querySelectorAll('[name="price_unit"]'))radio.addEventListener('change',()=>{autoUnit();updateOffer();});
    const limits=config.priceLimits||{};
    function rangeText(code,quantity=1){const l=limits[code];if(!l)return '';return window.GameMoney.format((BigInt(l.min)*BigInt(quantity)).toString(),false)+' – '+window.GameMoney.format((BigInt(l.max)*BigInt(quantity)).toString(),false);}
    function chosenCargo(){return [...offerForm.querySelectorAll('[data-cargo]')].filter(input=>Number(input.value)>0);}
    function updateSingle(){const chosen=chosenCargo();for(const input of offerForm.querySelectorAll('[data-cargo]')){const locked=chosen.length>0&&!chosen.includes(input);input.disabled=locked;input.closest('label').classList.toggle('trade-cargo-locked',locked);}}
    function priceProblem(){const chosen=chosenCargo(),price=parsePrice();const node=document.getElementById('trade-price-range');
        if(chosen.length!==1){node.textContent='Wybierz jeden towar — oferta obejmuje jeden rodzaj towaru.';return 'Wybierz jeden towar.';}
        const code=chosen[0].dataset.cargo,quantity=Number(chosen[0].value),l=limits[code];
        node.textContent=l?`Dozwolona cena za ${number(quantity)} jedn.: ${rangeText(code,quantity)} ROI.`:'';
        if(price==null||price<=0n)return 'Podaj cenę.';if(price<1000000n)return 'Najniższa cena oferty to 1 MLN ROI.';
        if(l&&(price<BigInt(l.min)*BigInt(quantity)||price>BigInt(l.max)*BigInt(quantity)))return 'Cena poza dozwolonym zakresem.';
        return null;}
    function cargoList(cargo,parent){const list=make('div');list.className='trade-cargo-list';for(const [code,quantity] of Object.entries(cargo)){const row=make('p'),icon=make('img');icon.src=config.resources[code].icon;icon.alt='';row.append(icon,make('span',config.resources[code].label),make('strong',number(quantity)));list.append(row);}parent.append(list);}
    const ordered=[...(config.resourceOrder||[]).filter(code=>config.resources[code]),...Object.keys(config.resources).filter(code=>!(config.resourceOrder||[]).includes(code))];   // 19 Nov 2026: surowce → produkty fabryk → sprzęt wojskowy
    for(const [code,item] of ordered.map(code=>[code,config.resources[code]])){const label=make('label'),name=make('span',item.label),available=make('span'),input=make('input');name.className='trade-cargo-name';available.className='trade-cargo-available';const count=make('span'),range=make('span',limits[code]?rangeText(code):'');count.className='trade-cargo-count';range.className='trade-cargo-range';range.title='Cena 1 jednostki';available.append(count,range);label.append(name,available);input.setAttribute('aria-label',item.label);input.type='number';input.name=code;input.min='0';input.step='1';input.value='0';input.dataset.cargo=code;const icon=make('img');icon.src=item.icon;icon.alt='';label.append(icon,input);document.getElementById('trade-cargo-fields').append(label);}
    for(const [id,name] of Object.entries(config.countries)){if(Number(id)===config.countryId)continue;const label=make('label'),input=make('input'),note=make('small');input.type='checkbox';input.value=id;input.name='excluded';note.className='trade-sanction-note';note.hidden=true;label.append(input,make('span',name),note);document.getElementById('trade-exclusions').append(label);}
    // 3 Dec 2026 (ZEUS-GAME-0004 / WYM0033 e.i): państwa objęte sankcjami na wybrany towar — zaznaczone, bez możliwości odznaczenia
    function updateSanctions(){const forced=((state&&state.sanctions)||config.sanctions||{}).forced||{},codes=chosenCargo().map(input=>input.dataset.cargo);
        document.querySelectorAll('#trade-exclusions [name="excluded"]').forEach(input=>{const item=forced[input.value],hit=!!item&&codes.some(code=>(item.goods||[]).includes(code)),note=input.parentElement.querySelector('.trade-sanction-note');
            if(hit){if(!input.dataset.sanctioned)input.dataset.userChecked=input.checked?'1':'';input.dataset.sanctioned='1';input.checked=true;input.disabled=true;note.textContent=`(sankcje gospodarcze - ${item.imposer})`;note.hidden=false;}
            else if(input.dataset.sanctioned){delete input.dataset.sanctioned;input.disabled=false;input.checked=input.dataset.userChecked==='1';note.hidden=true;}});}
    function updateOffer(){updateSingle();updateSanctions();const problem=priceProblem(),price=cents(inputPrice());offerForm.querySelector('button[type="submit"]').disabled=!!problem;
        const quote=document.getElementById('trade-departure-quote');if(problem){quote.textContent=problem==='Podaj cenę.'?'Podaj łączną cenę.':problem;return;}
        quote.textContent=`Do rezerwy trafi ${money(price)} (przy dostawie morskiej — pomniejszone o opłatę portu wysyłki). Koszty dostawy, cła i opłatę MFW płaci kupujący.`;}
    offerForm.oninput=updateOffer;
    offerForm.onsubmit=async event=>{event.preventDefault();const button=offerForm.querySelector('button[type="submit"]');button.disabled=true;error.textContent='';try{const problem=priceProblem();if(problem)throw new Error(problem);const cargo=Object.fromEntries(chosenCargo().map(input=>[input.dataset.cargo,Number(input.value)]));await post({action:'offer',cargo,price:inputPrice(),excluded:[...offerForm.querySelectorAll('[name="excluded"]:checked')].filter(input=>!input.dataset.sanctioned).map(input=>Number(input.value))});status.textContent='Oferta wystawiona. Towary zarezerwowano w magazynie.';await refresh();}catch(exc){error.textContent=exc.message;}finally{button.disabled=!!state.tradeProblem;}};

    // ---------- zakup: wybór drogi dostawy ----------
    function legsText(option){return option.legs.map(leg=>`${MODE_LABELS[leg.mode]} ${Math.round(leg.km).toLocaleString('pl-PL')} km`).join(' → ');}
    function optionLabel(option){
        const box=make('div');box.className='trade-delivery-text';
        const title=make('strong',option.label+(option.mode==='sea'?` · ${option.departurePort} → ${option.arrivalPort}`:option.mode==='air'?` · ${option.departureAirport} → ${option.arrivalAirport}`:option.transit.length?' · przez: '+option.transit.map(t=>t.name).join(', '):' · bez tranzytu'));
        const total=make('span',`Razem z rezerwy: ${money(option.total)}`);total.className='trade-delivery-total';
        box.append(title,make('span',`${legsText(option)} · ok. ${option.hours.toLocaleString('pl-PL',{maximumFractionDigits:1})} godz. Entendy`),total);
        const fees=[];if(option.transit.length)fees.push('cło lądowe: '+option.transit.map(t=>`${t.name} ${t.rate}% (${money(t.amount)})`).join(', '));
        if(Number(option.imfFee))fees.push(`opłata MFW ${option.imfRate}%: ${money(option.imfFee)}`);else fees.push('opłata MFW: 0%');
        if(Number(option.arrivalFee))fees.push(`port odbioru: ${money(option.arrivalFee)}`);
        box.append(make('small',fees.join(' · ')));return box;}
    function showRoute(option){routeLayer?.clearLayers();if(!option||!map)return;for(const leg of option.legs){if(leg.path?.length<2)continue;L.polyline(leg.path.map(p=>[p[1],p[0]]),{color:leg.mode==='land'?'#f57c00':leg.mode==='air'?'#6a1b9a':'#1565c0',weight:3,dashArray:leg.mode==='land'?null:'6 6',opacity:.9,interactive:false}).addTo(routeLayer);}}
    function updateBuy(){const quote=document.getElementById('trade-buy-quote');const submit=buyForm.querySelector('button[type="submit"]');submit.disabled=!chosenOption;
        if(!chosenOption){quote.textContent=deliveryOptions.length?'Wybierz sposób dostawy.':'';showRoute(null);return;}
        quote.textContent=`Cena towaru: ${money(selectedOffer.price)}. Razem z rezerwy: ${money(chosenOption.total)}. Towar trafi do magazynu po zakończeniu transportu.`;showRoute(chosenOption);}
    async function buy(offer){selectedOffer=offer;buyForm.querySelector('h2').textContent=offer.demandId?`Przyjęcie oferty #${offer.id} (zapotrzebowanie #${offer.demandId})`:'Zakup oferty';buyForm.querySelector('button[type="submit"]').textContent=offer.demandId?'Przyjmij i wyślij ładunek':'Kup i wyślij ładunek';deliveryOptions=[];chosenOption=null;document.getElementById('trade-buy-error').textContent='';const cargo=document.getElementById('trade-buy-cargo');cargo.replaceChildren();cargoList(offer.cargo,cargo);
        const list=document.getElementById('trade-delivery-options');list.replaceChildren(make('p','Wczytywanie dostępnych dróg dostawy…'));updateBuy();dialog.showModal();
        try{const response=await fetch(config.deliveryUrl+'?offer_id='+offer.id,{credentials:'same-origin',cache:'no-store'});const data=await response.json();if(!response.ok)throw new Error(data.error||'Nie udało się wczytać dróg dostawy.');
            deliveryOptions=data.options||[];list.replaceChildren();
            if(!deliveryOptions.length){list.append(make('p','Brak dostępnej drogi dostawy: magazyny nie są połączone koleją, a porty i lotniska nie mają połączenia kolejowego z magazynami (albo brak portów i lotnisk).'));}
            for(const option of deliveryOptions){const label=make('label');label.className='trade-delivery-option trade-delivery-'+option.mode;const input=make('input');input.type='radio';input.name='delivery';input.value=option.key;input.onchange=()=>{chosenOption=option;updateBuy();};label.append(input,optionLabel(option));list.append(label);}
            if(deliveryOptions.length===1){list.querySelector('input').checked=true;chosenOption=deliveryOptions[0];}
            updateBuy();}
        catch(exc){list.replaceChildren(make('p',exc.message));}}
    buyForm.onsubmit=async event=>{event.preventDefault();const button=buyForm.querySelector('button[type="submit"]');button.disabled=true;try{if(!chosenOption)throw new Error('Wybierz sposób dostawy.');await post({action:'buy',offer_id:selectedOffer.id,delivery:chosenOption.key,expected_total:chosenOption.total});const mode=chosenOption.mode;dialog.close();selectedOffer=null;showRoute(null);
        status.textContent=mode==='land'?'Zakup opłacony. Pociąg towarowy wyruszył z magazynu sprzedającego.':mode==='air'?'Zakup opłacony. Ładunek jedzie do lotniska i poleci samolotem towarowym.':'Zakup opłacony. Ładunek jedzie do portu i popłynie statkiem.';await refresh();}catch(exc){document.getElementById('trade-buy-error').textContent=exc.message;}finally{button.disabled=!chosenOption;}};
    document.getElementById('trade-buy-cancel').onclick=()=>{dialog.close();showRoute(null);};

    // ---------- 4 Dec 2026 (ZEUS-GAME-0005): zapotrzebowania ----------
    const demandDialog=document.getElementById('trade-demand-dialog'),demandForm=document.getElementById('trade-demand-form');
    const respondDialog=document.getElementById('trade-respond-dialog'),respondForm=document.getElementById('trade-respond-form');
    const responsesDialog=document.getElementById('trade-responses-dialog');let respondDemand=null,responsesDemandId=null,openDemand=config.openDemand||null;
    for(const box of [demandDialog,respondDialog,responsesDialog]){box.querySelectorAll('[data-close]').forEach(button=>button.onclick=()=>box.close());box.addEventListener('click',event=>{if(event.target===box)box.close();});}
    demandDialog.querySelector('[data-demand-days]').textContent=state.demandLifetimeDays||30;
    function goodsTile(code,name,disabledReason){const label=make('label');label.className='trade-demand-good'+(disabledReason?' trade-demand-good-locked':'');const input=make('input');input.type='radio';input.name='code';input.value=code;input.disabled=!!disabledReason;const icon=make('img');icon.src=config.resources[code].icon;icon.alt='';label.append(input,icon,make('span',config.resources[code].label));if(disabledReason){const note=make('small',disabledReason);label.append(note);label.title=disabledReason;}return label;}
    function fillDemandGoods(){const box=document.getElementById('trade-demand-goods');box.replaceChildren();const missing=state.acquirable||{};
        for(const code of ordered){if(!(code in missing))continue;box.append(goodsTile(code,config.resources[code].label,missing[code]?'Wymaga technologii: '+missing[code]:null));}}
    document.getElementById('trade-demand-open').onclick=()=>{fillDemandGoods();demandForm.reset();document.getElementById('trade-demand-error').textContent='';demandDialog.showModal();};
    demandForm.onsubmit=async event=>{event.preventDefault();const button=demandForm.querySelector('button[type="submit"]'),problem=document.getElementById('trade-demand-error');button.disabled=true;problem.textContent='';
        try{const code=demandForm.querySelector('[name="code"]:checked')?.value;if(!code)throw new Error('Wybierz towar.');const quantity=Number(demandForm.elements.quantity.value);if(!Number.isInteger(quantity)||quantity<1)throw new Error('Podaj ilość (co najmniej 1).');
            await post({action:'demand',code,quantity});demandDialog.close();status.textContent='Zapotrzebowanie zgłoszone — inne państwa mogą składać oferty.';await refresh();}
        catch(exc){problem.textContent=exc.message;}finally{button.disabled=false;}};
    const respondUnit=()=>respondForm.querySelector('[name="respond_unit"]:checked')?.value||'MLD';
    function respondPrice(){const raw=respondForm.elements.price.value.trim().replace(/[\s ]/g,'').replace(',','.');const m=/^(\d+)(?:\.(\d{1,3}))?$/.exec(raw);if(!m)return null;const mld=respondUnit()==='MLD',frac=m[2]||'';if(!mld&&frac&&/[1-9]/.test(frac))return null;return BigInt(m[1])*(mld?1000000000n:1000000n)+(mld?BigInt(frac.padEnd(3,'0'))*1000000n:0n);}
    function respondProblem(){const d=respondDemand;if(!d)return 'Brak zapotrzebowania.';if(d.problem)return d.problem;const quantity=Number(respondForm.elements.quantity.value),available=state.warehouse[d.code]?.available||0,l=limits[d.code],price=respondPrice();
        document.getElementById('trade-respond-range').textContent=quantity>0&&l?`Dozwolona cena za ${number(quantity)} jedn.: ${rangeText(d.code,quantity)} ROI.`:'';
        if(!Number.isInteger(quantity)||quantity<1)return 'Podaj ilość.';if(quantity>d.remaining)return `Ilość przekracza pozostałe zapotrzebowanie (${number(d.remaining)}).`;if(quantity>available)return `W magazynie masz ${number(available)} jedn. tego towaru.`;
        if(price==null||price<=0n)return 'Podaj łączną cenę.';if(price<1000000n)return 'Najniższa cena oferty to 1 MLN ROI.';if(l&&(price<BigInt(l.min)*BigInt(quantity)||price>BigInt(l.max)*BigInt(quantity)))return 'Cena poza dozwolonym zakresem.';return null;}
    function updateRespond(){const problem=respondProblem();respondForm.querySelector('button[type="submit"]').disabled=!!problem;document.getElementById('trade-respond-error').textContent=problem&&!respondDemand?.problem?problem:'';}
    respondForm.oninput=updateRespond;
    function demandSummary(d,parent){const head=make('h3');const flag=make('img');flag.src=d.flag;flag.alt='Flaga: '+d.country;flag.className='trade-offer-flag';flag.onerror=()=>flag.remove();head.append(flag,make('span',`${d.country} · zapotrzebowanie #${d.id}`));parent.append(head);cargoList({[d.code]:d.remaining},parent);
        const note=make('p',d.remaining<d.quantity?`Pozostało ${number(d.remaining)} z ${number(d.quantity)} jedn. · ważne do ${dateTime(d.expiresAt)} (Entenda)`:`Ważne do ${dateTime(d.expiresAt)} (Entenda)`);note.className='trade-demand-meta';parent.append(note);}
    function respond(d){respondDemand=d;respondForm.reset();const summary=document.getElementById('trade-respond-summary');summary.replaceChildren();demandSummary(d,summary);
        const available=state.warehouse[d.code]?.available||0;const stock=make('p',`W Twoim magazynie: ${number(available)} jedn.`);stock.className='trade-demand-meta';summary.append(stock);
        respondForm.elements.quantity.value=String(Math.max(1,Math.min(d.remaining,available)));const blocked=document.getElementById('trade-respond-blocked');blocked.hidden=!d.problem;blocked.textContent=d.problem||'';
        for(const input of respondForm.querySelectorAll('input:not([type=radio])'))input.disabled=!!d.problem;document.getElementById('trade-respond-error').textContent='';updateRespond();respondDialog.showModal();}
    respondForm.onsubmit=async event=>{event.preventDefault();const button=respondForm.querySelector('button[type="submit"]'),problemNode=document.getElementById('trade-respond-error');button.disabled=true;
        try{const problem=respondProblem();if(problem)throw new Error(problem);await post({action:'demand_offer',demand_id:respondDemand.id,quantity:Number(respondForm.elements.quantity.value),price:respondPrice().toString()});
            respondDialog.close();status.textContent='Oferta złożona — towar zarezerwowano w magazynie do decyzji państwa zgłaszającego.';await refresh();}
        catch(exc){problemNode.textContent=exc.message;button.disabled=false;}};
    function renderResponses(){const d=(state.demands||[]).find(item=>item.id===responsesDemandId&&item.own);const list=document.getElementById('trade-responses-list'),summary=document.getElementById('trade-responses-summary');list.replaceChildren();summary.replaceChildren();
        if(!d){list.append(make('p','Zapotrzebowanie jest już zamknięte.'));return;}demandSummary(d,summary);
        if(!d.responses.length){list.append(make('p','Brak ofert — państwa nie odpowiedziały jeszcze na to zapotrzebowanie.'));return;}
        for(const r of d.responses){const row=make('section');row.className='trade-response-row';const head=make('div');head.className='trade-response-head';const flag=make('img');flag.src=r.flag;flag.alt='Flaga: '+r.seller;flag.className='trade-offer-flag';flag.onerror=()=>flag.remove();
            head.append(flag,make('strong',r.seller),make('span',`oferta #${r.id}`));const facts=make('p');facts.className='trade-response-facts';facts.append(make('span',`Ilość: ${number(r.quantity)}`),make('strong',money(r.price)));row.append(head,facts);
            if(r.problem){const p=make('p',r.problem);p.className='trade-demand-blocked';row.append(p);}
            const actions=make('div');actions.className='commerce-actions';const reject=make('button','Odrzuć');reject.type='button';reject.className='trade-secondary';const accept=make('button','Przyjmij i wybierz dostawę');accept.type='button';accept.disabled=!!r.problem;
            reject.onclick=async()=>{reject.disabled=true;try{await post({action:'demand_reject',offer_id:r.id});status.textContent=`Oferta #${r.id} odrzucona — ${r.seller} otrzyma powiadomienie.`;await refresh();renderResponses();}catch(exc){document.getElementById('trade-responses-error').textContent=exc.message;reject.disabled=false;}};
            accept.onclick=()=>{responsesDialog.close();buy({id:r.id,cargo:r.cargo,price:r.price,demandId:d.id});};
            actions.append(reject,accept);row.append(actions);list.append(row);}}
    function showResponses(id){responsesDemandId=id;document.getElementById('trade-responses-error').textContent='';renderResponses();responsesDialog.showModal();}

    // ---------- 4 Dec 2026: filtry rynku — rodzaj (oferty sprzedaży / zapotrzebowania) i towar (lista z ikonami) ----------
    const filters={kind:'all',good:''};
    try{const saved=JSON.parse(sessionStorage.getItem('trade-filters')||'{}');if(['all','offers','demands'].includes(saved.kind))filters.kind=saved.kind;if(saved.good&&config.resources[saved.good])filters.good=saved.good;}catch(exc){}
    const filterBar=document.getElementById('trade-filters');
    function saveFilters(){try{sessionStorage.setItem('trade-filters',JSON.stringify(filters));}catch(exc){}}
    function matchesGood(codes){return !filters.good||codes.includes(filters.good);}
    const showDemands=()=>filters.kind!=='offers',showOffers=()=>filters.kind!=='demands';
    const kindBox=make('div');kindBox.className='trade-filter-kind';kindBox.setAttribute('role','group');kindBox.setAttribute('aria-label','Rodzaj');
    for(const [value,text] of [['all','Wszystkie'],['offers','Oferty sprzedaży'],['demands','Zapotrzebowania']]){const button=make('button',text);button.type='button';button.dataset.kind=value;button.onclick=()=>{filters.kind=value;saveFilters();updateFilterBar();render();};kindBox.append(button);}
    const goodBox=make('div');goodBox.className='trade-filter-good';
    const goodLabel=make('span','Towar');goodLabel.className='trade-filter-label';goodLabel.id='trade-filter-good-label';
    const goodButton=make('button');goodButton.type='button';goodButton.className='trade-filter-good-button';goodButton.setAttribute('aria-haspopup','listbox');goodButton.setAttribute('aria-expanded','false');goodButton.setAttribute('aria-labelledby','trade-filter-good-label trade-filter-good-button');goodButton.id='trade-filter-good-button';
    const goodList=make('ul');goodList.className='trade-filter-good-list';goodList.setAttribute('role','listbox');goodList.setAttribute('aria-labelledby','trade-filter-good-label');goodList.tabIndex=-1;goodList.hidden=true;
    function optionContent(code){const parts=[];if(code){const icon=make('img');icon.src=config.resources[code].icon;icon.alt='';parts.push(icon,make('span',config.resources[code].label));}else{const icon=make('span','▦');icon.className='trade-filter-all-icon';icon.setAttribute('aria-hidden','true');parts.push(icon,make('span','Wszystkie towary'));}return parts;}
    const goodCodes=['',...ordered];
    for(const code of goodCodes){const item=make('li');item.setAttribute('role','option');item.dataset.good=code;item.id='trade-filter-good-'+(code||'all');item.append(...optionContent(code));item.onclick=()=>chooseGood(code);goodList.append(item);}
    function setActive(item){goodList.querySelectorAll('[data-active]').forEach(node=>delete node.dataset.active);if(item){item.dataset.active='1';goodList.setAttribute('aria-activedescendant',item.id);item.scrollIntoView({block:'nearest'});}}
    function openGoods(){goodList.hidden=false;goodButton.setAttribute('aria-expanded','true');setActive(goodList.querySelector(`[data-good="${filters.good}"]`));goodList.focus();}
    function closeGoods(focus=true){goodList.hidden=true;goodButton.setAttribute('aria-expanded','false');if(focus)goodButton.focus();}
    function chooseGood(code){filters.good=code;saveFilters();closeGoods();updateFilterBar();render();}
    goodButton.onclick=()=>goodList.hidden?openGoods():closeGoods();
    goodButton.onkeydown=event=>{if(['ArrowDown','ArrowUp'].includes(event.key)){event.preventDefault();openGoods();}};
    goodList.onkeydown=event=>{const items=[...goodList.children],index=items.findIndex(item=>item.dataset.active);
        if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();setActive(items[Math.max(0,Math.min(items.length-1,index+(event.key==='ArrowDown'?1:-1)))]);}
        else if(event.key==='Home'||event.key==='End'){event.preventDefault();setActive(items[event.key==='Home'?0:items.length-1]);}
        else if(event.key==='Enter'||event.key===' '){event.preventDefault();if(index>=0)chooseGood(items[index].dataset.good);}
        else if(event.key==='Escape'||event.key==='Tab'){if(event.key==='Escape')event.preventDefault();closeGoods(event.key==='Escape');}};
    document.addEventListener('click',event=>{if(!goodList.hidden&&!goodBox.contains(event.target))closeGoods(false);});
    goodBox.append(goodLabel,goodButton,goodList);
    const reset=make('button','Wyczyść filtry');reset.type='button';reset.className='trade-filter-reset';reset.onclick=()=>{filters.kind='all';filters.good='';saveFilters();updateFilterBar();render();};
    const summary=make('span');summary.className='trade-filter-summary';summary.setAttribute('role','status');
    if(filterBar)filterBar.append(kindBox,goodBox,reset,summary);
    function updateFilterBar(){kindBox.querySelectorAll('button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.kind===filters.kind)));
        goodButton.replaceChildren(...optionContent(filters.good),Object.assign(make('span','▾'),{className:'trade-filter-caret'}));
        goodList.querySelectorAll('[role=option]').forEach(item=>item.setAttribute('aria-selected',String(item.dataset.good===filters.good)));
        reset.hidden=filters.kind==='all'&&!filters.good;}
    updateFilterBar();
    function renderDemands(container){for(const d of state.demands||[]){if(!showDemands()||!matchesGood([d.code]))continue;const card=make('section');card.className='commerce-card trade-demand-card'+(d.own?' trade-demand-own':'');const badge=make('span',d.own?'Twoje zapotrzebowanie':'Zapotrzebowanie');badge.className='trade-offer-badge trade-demand-badge';card.append(badge);demandSummary(d,card);
            if(d.own){const count=d.responses.length;const open=make('button',`Oferty (${count})`);open.type='button';open.className='trade-demand-responses'+(count?' trade-demand-has-responses':'');open.onclick=()=>showResponses(d.id);
                const cancel=make('button','Wycofaj zapotrzebowanie');cancel.type='button';cancel.className='trade-secondary';cancel.onclick=async()=>{if(!confirm('Wycofać zapotrzebowanie? Złożone oferty wrócą do oferujących.'))return;cancel.disabled=true;try{await post({action:'demand_cancel',demand_id:d.id});await refresh();}catch(exc){error.textContent=exc.message;cancel.disabled=false;}};card.append(open,cancel);}
            else if(d.myResponse){const mine=make('p',`Twoja oferta #${d.myResponse.id}: ${number(d.myResponse.quantity)} jedn. za ${money(d.myResponse.price)} — czeka na decyzję.`);mine.className='trade-demand-mine';const withdraw=make('button','Wycofaj ofertę');withdraw.type='button';withdraw.className='trade-secondary';
                withdraw.onclick=async()=>{withdraw.disabled=true;try{await post({action:'cancel',offer_id:d.myResponse.id});status.textContent='Oferta wycofana — towar wrócił do magazynu.';await refresh();}catch(exc){error.textContent=exc.message;withdraw.disabled=false;}};card.append(mine,withdraw);}
            else{const offer=make('button','Złóż ofertę');offer.type='button';offer.onclick=()=>respond(d);if(d.problem)offer.title=d.problem;card.append(offer);}
            container.append(card);}
        if(openDemand&&(state.demands||[]).some(d=>d.id===openDemand&&d.own)){const id=openDemand;openDemand=null;setTimeout(()=>showResponses(id),0);}else if(openDemand){openDemand=null;}}

    // ---------- opłaty portowe, cło lądowe, dostęp do portów ----------
    const tariffForm=document.getElementById('trade-tariff');tariffForm.onsubmit=async event=>{event.preventDefault();const button=tariffForm.querySelector('button');button.disabled=true;try{await post({action:'tariff',rate:tariffForm.elements.rate.value});status.textContent='Stawka portowa została zapisana.';await refresh();}catch(exc){error.textContent=exc.message;}finally{button.disabled=false;}};
    const customsForm=document.getElementById('trade-customs');if(customsForm)customsForm.onsubmit=async event=>{event.preventDefault();const button=customsForm.querySelector('button');button.disabled=true;try{await post({action:'customs',rate:customsForm.elements.rate.value});document.getElementById('trade-tariff-feedback').textContent='Cło lądowe zostało zapisane.';await refresh();}catch(exc){document.getElementById('trade-tariff-feedback').textContent=exc.message;}finally{button.disabled=false;}};
    const accessForm=document.getElementById('trade-port-access');
    const blockedCountries=document.getElementById('trade-port-blocked-countries');
    for(const [id,name] of Object.entries(config.countries)){if(Number(id)===config.countryId)continue;const label=make('label'),input=make('input');input.type='checkbox';input.value=id;input.name='blocked_country';label.append(input,document.createTextNode(name));blockedCountries.append(label);}
    accessForm.onsubmit=async event=>{event.preventDefault();const button=accessForm.querySelector('button');button.disabled=true;try{await post({action:'port_access',block_foreign:accessForm.elements.block_foreign.checked,blocked_countries:[...blockedCountries.querySelectorAll('input:checked:not(:disabled)')].map(input=>Number(input.value))});document.getElementById('trade-port-access-status').textContent='Zapisano dostęp do portów.';await refresh();}catch(exc){document.getElementById('trade-port-access-status').textContent=exc.message;}finally{button.disabled=false;}};
    const shipmentsDialog=document.getElementById('trade-shipments-dialog');document.getElementById('trade-shipments-open').onclick=()=>shipmentsDialog.showModal();document.getElementById('trade-shipments-close').onclick=()=>shipmentsDialog.close();shipmentsDialog.addEventListener('click',event=>{if(event.target===shipmentsDialog)shipmentsDialog.close();});
    const portFeesDialog=document.getElementById('trade-port-fees-dialog');document.getElementById('trade-port-fees-open').onclick=()=>portFeesDialog.showModal();document.getElementById('trade-port-fees-close').onclick=()=>portFeesDialog.close();

    // ---------- mapa: miasta, koleje, porty, lotniska, transporty ----------
    let map=null,portLayer=null,shipLayer=null,routeLayer=null,shipMarkers=new Map();
    const latlng=p=>[p[1],p[0]];
    function gameTime(){return anchor+(performance.now()-realAnchor)*state.timeMultiplier;}
    function transportIcon(ship,mode){
        if(mode==='land')return L.divIcon({html:window.GameTradeNavigation.trainSymbol(ship),className:'',iconSize:[28,28],iconAnchor:[14,14]});
        const symbol=make('div');symbol.className='trade-ship-icon'+(mode==='air'?' trade-air-icon':'');const image=make('img');image.src=mode==='air'?config.airIcon:config.shipIcon;image.alt=mode==='air'?'Samolot towarowy':'Statek handlowy';symbol.append(image);
        const flag=make('img');flag.src=ship.flag;flag.alt='Kraj wysyłki';flag.className='trade-origin-flag';symbol.append(flag);
        const life=make('progress');life.className='map-health-bar';life.max=100;life.value=ship.health;window.GameHealth?.paint(life,ship.health);symbol.append(life);
        return L.divIcon({html:symbol,className:'',iconSize:[34,34],iconAnchor:[17,17]});}
    function transportTitle(ship,mode){return `${mode==='land'?'Pociąg towarowy':mode==='air'?'Samolot towarowy':'Statek handlowy'}: ${ship.seller} → ${ship.buyer} · ${SPEEDS[mode]} km/h Entendy`;}
    function drawMap(){if(!map)return;portLayer.clearLayers();shipLayer.clearLayers();shipMarkers.clear();
        for(const [id,port] of Object.entries(state.ports)){L.circleMarker(latlng(port.position),{radius:6,color:'#fff',weight:1.5,fillColor:port.allowed?'#1E3A5F':'#95a3b8',fillOpacity:1}).bindTooltip(make('span',`${port.name} — ${port.country} · opłata ${port.rate}%${port.allowed?'':' (niedostępny dla Twojego państwa)'}`),{className:'commerce-tooltip world-tooltip'}).addTo(portLayer);}
        for(const airport of Object.values(state.airports||{})){const box=make('div');box.className='trade-airport-icon'+(airport.own?' trade-airport-own':'');const img=make('img');img.src=config.airIcon;img.alt='';box.append(img);L.marker(latlng(airport.position),{icon:L.divIcon({html:box,className:'',iconSize:[20,20],iconAnchor:[-4,10]})}).bindTooltip(make('span',`${airport.name} — ${airport.country}${airport.own?' (własne lotnisko)':''}`),{className:'commerce-tooltip world-tooltip'}).addTo(portLayer);}
        const now=gameTime();
        for(const ship of state.shipments){if(ship.sunk||ship.health<=0||ship.delivered||Date.parse(ship.arrivesAt)<=now)continue;const point=window.GameTradeNavigation.position(ship,now);if(!point)continue;
            const marker=L.marker(latlng(point),{icon:L.divIcon({html:make('div'),className:''}),zIndexOffset:1000}).addTo(shipLayer);
            const mode=window.GameTradeNavigation.syncIcon(marker,ship,now,m=>transportIcon(ship,m));marker.bindTooltip(()=>transportTitle(ship,window.GameTradeNavigation.mode(ship,gameTime())),{className:'commerce-tooltip world-tooltip'});
            marker.tradeRoute=L.polyline((ship.route||[ship.source,ship.target]).map(latlng),{color:ship.own?'#86d2f3':'#7199b3',weight:ship.own?2:1,dashArray:'5 7',opacity:.65,interactive:false}).addTo(shipLayer);shipMarkers.set(ship.id,marker);}}
    function drawStatic(){
        const rails=L.layerGroup().addTo(map);for(const line of config.rails||[]){if(line.path?.length<2)continue;const coords=line.path.map(latlng);L.polyline(coords,{color:'#4a3b2a',weight:3,opacity:.85,interactive:false}).addTo(rails);L.polyline(coords,{color:'#f3e6cf',weight:1,dashArray:'3 4',opacity:.9}).bindTooltip(make('span','Linia kolejowa: '+line.name),{className:'commerce-tooltip world-tooltip',sticky:true}).addTo(rails);}
        if(config.citiesUrl)fetch(config.citiesUrl).then(r=>{if(!r.ok)throw new Error();return r.json();}).then(data=>{L.geoJSON(data,{coordsToLatLng:p=>L.latLng(p[1],p[0]),pointToLayer:(feature,ll)=>L.circleMarker(ll,{radius:2,color:'#22301f',weight:.6,fillColor:'#fff',fillOpacity:.9,className:'trade-city-dot'}),
            onEachFeature:(feature,layer)=>{const name=feature.properties?.miasto_nazwa||feature.properties?.nazwa;if(name)layer.bindTooltip(make('span',name),{className:'commerce-tooltip world-tooltip'});}}).addTo(map);portLayer.bringToFront?.();}).catch(()=>{});}
    function render(){const routeProblem=state.tradeProblem||'',routeNote=document.getElementById('trade-route-problem');if(routeNote){routeNote.hidden=!routeProblem;routeNote.textContent=routeProblem;}offerForm.querySelector('button[type="submit"]').disabled=!!routeProblem;const demandOpen=document.getElementById('trade-demand-open');demandOpen.disabled=!!routeProblem;demandOpen.title=routeProblem;   // 4 Dec 2026: bez drogi dostawy nie ma handlu
        accessForm.hidden=!state.ownPorts;if(!accessForm.contains(document.activeElement)){accessForm.elements.block_foreign.checked=state.portAccess.block_foreign;for(const input of blockedCountries.querySelectorAll('input')){const protectedCountry=(state.alliedCountryIds||[]).includes(Number(input.value));input.disabled=protectedCountry;input.checked=!protectedCountry&&state.portAccess.blocked_countries.includes(Number(input.value));input.closest('label').title=protectedCountry?'Tranzyt dla sojuszników i partnerów pozostaje dostępny.':'';}}
        document.getElementById('trade-reserve').textContent=money(state.reserve);document.getElementById('trade-market-count').textContent=state.offers.length;document.getElementById('trade-delivery-count').textContent=state.shipments.filter(ship=>ship.own&&!ship.delivered&&!ship.sunk).length;updateOffer();
        for(const input of offerForm.querySelectorAll('[data-cargo]')){const available=state.warehouse[input.dataset.cargo].available;input.max=available;const label=input.closest('label');label.querySelector('.trade-cargo-count').textContent=`Dostępne: ${number(available)}`;label.title=config.resources[input.dataset.cargo].label+` — dostępne: ${number(available)}`+(limits[input.dataset.cargo]?` · cena 1 jedn.: ${rangeText(input.dataset.cargo)} ROI`:'');}
        if(document.activeElement!==tariffForm.elements.rate)tariffForm.elements.rate.value=state.ownTariff;tariffForm.hidden=!state.ownPorts;document.getElementById('trade-no-port').textContent=state.ownPorts?'':'Nie masz własnych portów — opłatę portową ustalają właściciele portów.';
        if(customsForm&&document.activeElement!==customsForm.elements.rate)customsForm.elements.rate.value=state.customs||'0';
        const offers=document.getElementById('trade-offers');offers.replaceChildren();renderDemands(offers);if(responsesDialog.open)renderResponses();for(const offer of state.offers){if(!showOffers()||!matchesGood(Object.keys(offer.cargo||{})))continue;const card=make('section');card.className='commerce-card trade-offer-card'+(offer.own?' trade-offer-own':'');const heading=make('h3');const flag=make('img');flag.src=offer.flag;flag.alt='Flaga: '+offer.seller;flag.className='trade-offer-flag';flag.onerror=()=>flag.remove();heading.append(flag,make('span',`${offer.seller} · #${offer.id}`));card.append(heading);cargoList(offer.cargo,card);const price=make('strong',money(offer.price));price.className='trade-offer-price';const badge=make('span',offer.own?'Twoja oferta':'Oferta sprzedaży');badge.className='trade-offer-badge';card.prepend(badge);card.append(price,make('p',`Magazyn sprzedającego: ${offer.warehouse||'—'}`));if(offer.expiresAt){const expiry=make('p',`${offer.own?'Automatyczne wycofanie':'Oferta ważna do'}: ${dateTime(offer.expiresAt)} (Entenda)`);expiry.className='trade-offer-expiry';card.append(expiry);}if(!offer.own&&offer.usable===false){const note=make('p',offer.blockedReason||'Oferta niedostępna.');note.className='trade-offer-blocked';card.append(note);}const button=make('button',offer.own?'Wycofaj ofertę':'Kup pakiet');button.type='button';if(!offer.own&&offer.usable===false){button.disabled=true;button.title=offer.blockedReason||'';}button.onclick=offer.own?async()=>{button.disabled=true;try{await post({action:'cancel',offer_id:offer.id});await refresh();}catch(exc){error.textContent=exc.message;button.disabled=false;}}:()=>buy(offer);card.append(button);offers.append(card);}const shown=offers.children.length,total=state.offers.length+(state.demands||[]).length,filtered=filters.kind!=='all'||!!filters.good;
        summary.textContent=filtered?`Widoczne: ${shown} z ${total}`:'';
        if(!shown)offers.append(make('p',filtered&&total?'Brak ofert i zapotrzebowań spełniających wybrane filtry.':'Brak dostępnych ofert.'));
        const shipments=document.getElementById('trade-shipments');shipments.replaceChildren();for(const ship of state.shipments.filter(ship=>ship.own)){const card=make('section');card.className='commerce-card';card.append(make('h3',`${ship.seller} → ${ship.buyer}`));cargoList(ship.cargo,card);
            const modes=ship.legs?.length?[...new Set(ship.legs.map(leg=>MODE_LABELS[leg.mode]))].join(' + '):ship.transport==='air'?'Transport lotniczy':ship.transport==='land'?'Transport lądowy':'Transport morski';
            card.append(make('p',modes),make('p',ship.sunk?'Statek zatopiony — ładunek został utracony.':ship.delivered?'Dostarczono (Entenda): '+(ship.deliveredAt?dateTime(ship.deliveredAt):'brak daty'):'Planowany odbiór (Entenda): '+dateTime(ship.arrivesAt)));if(!ship.delivered&&!ship.sunk){const progress=make('progress');progress.max=100;progress.dataset.ship=ship.id;card.append(progress);}shipments.append(card);}
        const shipmentCount=shipments.children.length;document.getElementById('trade-shipments-count').textContent=`(${shipmentCount})`;if(!shipmentCount)shipments.append(make('p','Brak dostaw.'));drawMap();}
    async function refresh(){if(refreshing)return;refreshing=true;try{const response=await fetch(config.stateUrl,{credentials:'same-origin',cache:'no-store'});if(!response.ok)throw new Error('Nie udało się odświeżyć handlu.');state=await response.json();anchor=Date.parse(state.gameNow);realAnchor=performance.now();render();}catch(exc){error.textContent=exc.message;}finally{refreshing=false;}}
    if(window.L){map=L.map('trade-map',{crs:L.CRS.Simple,minZoom:-10,maxZoom:8,zoomSnap:.25,attributionControl:false});map.setView([0,0],0);
        fetch(config.regionsUrl).then(response=>{if(!response.ok)throw new Error();return response.json();}).then(data=>{const layer=L.geoJSON(data,{coordsToLatLng:point=>L.latLng(point[1],point[0]),style:{color:'#7d9178',weight:.6,fillColor:'#B8C9B0',fillOpacity:1},interactive:false}).addTo(map);layer.bringToBack();if(layer.getBounds().isValid())map.fitBounds(layer.getBounds(),{padding:[20,20],maxZoom:4});}).catch(()=>document.getElementById('trade-map-status').textContent='Nie udało się wczytać mapy.');
        drawStatic();routeLayer=L.layerGroup().addTo(map);portLayer=L.layerGroup().addTo(map);shipLayer=L.layerGroup().addTo(map);window.GameWarehouse?.marker(map,config.warehouseMarker,{tooltipClass:'commerce-tooltip world-tooltip'});
        if(window.ResizeObserver)new ResizeObserver(()=>map.invalidateSize()).observe(map.getContainer());}
    else document.getElementById('trade-map-status').textContent='Mapa jest niedostępna.';
    render();setInterval(()=>{if(!document.hidden&&!dialog.open&&!portFeesDialog.open&&!demandDialog.open&&!respondDialog.open)refresh();},5000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
    function animate(){const now=gameTime();for(const ship of state.shipments){const marker=shipMarkers.get(ship.id);if(marker){if(now>=Date.parse(ship.arrivesAt)){marker.remove();marker.tradeRoute?.remove();shipMarkers.delete(ship.id);}else{const p=window.GameTradeNavigation.position(ship,now);if(p)marker.setLatLng(latlng(p));window.GameTradeNavigation.syncIcon(marker,ship,now,m=>transportIcon(ship,m));}}const progress=document.querySelector(`[data-ship="${ship.id}"]`);if(progress)progress.value=Math.max(0,Math.min(100,(now-Date.parse(ship.startsAt))/(Date.parse(ship.arrivesAt)-Date.parse(ship.startsAt))*100));}requestAnimationFrame(animate);}requestAnimationFrame(animate);
})();
