(() => {
  const form=document.getElementById('multi-plan-form');
  const mode=document.getElementById('fx_mode'), token=document.getElementById('ecb_snapshot');
  const url='{% url "multi-ecb-reference" %}';
  const legs=[
    {leg:'road',name:'road_local_per_usd',code:document.getElementById('mix_currency')},
    {leg:'sea',name:'sea_display_per_usd',code:document.getElementById('sea_display_currency')},
  ].map(leg=>({...leg,field:document.getElementById(leg.name),status:document.getElementById(leg.leg+'-fx-prefill'),auto:false,revision:0}));

  const currency=leg=>leg.code.value.trim().toUpperCase();
  const scope=()=>form.elements?.namedItem('mix_cost_scope')?.value||'both';
  const eligible=leg=>(scope()==='both'||scope()===leg.leg) && mode.value==='ecb' && /^[A-Z]{3}$/.test(currency(leg)) && currency(leg)!=='USD';
  let pending=null;
  function rates() {
    if (!pending) {
      pending=fetch(url,{credentials:'same-origin',headers:{Accept:'application/json'}})
        .then(r=>r.ok?r.json():null).catch(()=>null);
    }
    return pending;
  }
  function apply(leg,rate,date) {
    leg.auto=true;
    leg.field.value=rate;
    // Display the reference in the editable field without sending it as a manual rate.
    leg.field.removeAttribute('name');
    leg.status.textContent='ECB daily reference · as of '+date+'. Edit to override.';
  }
  function clear(leg) {
    if (leg.auto) leg.field.value='';
    leg.auto=false;
    leg.field.setAttribute('name',leg.name);
    leg.status.textContent='';
  }
  async function prefill(leg) {
    if (!eligible(leg) || leg.field.value && !leg.auto) return;
    const revision=leg.revision, code=currency(leg);
    const data=await rates();
    if (revision!==leg.revision || !eligible(leg) || currency(leg)!==code || (leg.field.value&&!leg.auto)) return;
    if (!data?.available || !Object.hasOwn(data.rates,code)) {
      clear(leg);leg.status.textContent='ECB reference unavailable for '+code+'. Enter a dated manual rate.';
      return;
    }
    // Both automatic inputs use the same dated public snapshot.
    if (token.value!==data.snapshot) for (const other of legs) {
      if (other!==leg && other.auto) {
        if (eligible(other)&&Object.hasOwn(data.rates,currency(other))) apply(other,data.rates[currency(other)],data.date);
        else clear(other);
      }
    }
    token.value=data.snapshot;
    apply(leg,data.rates[code],data.date);
  }
  for (const leg of legs) {
    const seeded=leg.field.dataset.referenceRate;
    if (seeded && token.value && eligible(leg) && !leg.field.value) apply(leg,seeded,leg.field.dataset.referenceDate);
    else if (!leg.field.value) prefill(leg);
    let prior=currency(leg);
    leg.code.addEventListener('input',()=>{
      if (currency(leg)===prior) return;
      prior=currency(leg);
      leg.revision++;
      clear(leg);
      // The existing billing/currency-change handler clears the former native rate.
      queueMicrotask(()=>prefill(leg));
    });
    leg.field.addEventListener('input',()=>{
      leg.revision++;
      leg.auto=false;
      leg.field.setAttribute('name',leg.name);
      leg.status.textContent=leg.field.value?'Manual override · enter its date.':'';
    });
    form.querySelector('[data-refill-fx="'+leg.leg+'"]').addEventListener('click',()=>{
      if (mode.value!=='ecb') {leg.status.textContent='Select the ECB reference source first.';return;}
      if (!eligible(leg)) {leg.status.textContent='Choose a non-USD currency first.';return;}
      leg.revision++;
      mode.dispatchEvent(new Event('input',{bubbles:true}));
      clear(leg);leg.field.value='';pending=null;
      prefill(leg);
    });
  }
  form.addEventListener('change',event=>{
    if (event.target.name==='mix_cost_scope') for (const leg of legs) {
      leg.revision++;
      if (!eligible(leg)) clear(leg);
      else prefill(leg);
    }
  });
  mode.addEventListener('change',()=>{
    if (mode.value!=='ecb') token.value='';
    for (const leg of legs) {
      leg.revision++;
      if (mode.value!=='ecb') clear(leg);
      else prefill(leg);
    }
  });
})();
