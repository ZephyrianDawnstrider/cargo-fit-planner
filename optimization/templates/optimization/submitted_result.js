  // A successful pack is a submitted snapshot, not a live preview of the editor.
  // Once an input changes, a successful repack is the only way to restore actions.
  const submittedResult=document.getElementById('submitted-result');
  if(submittedResult){
    const draftNotice=document.getElementById('draft-result-notice');
    let resultIsStale=false;
    markDraftChanged=()=>{
      if(resultIsStale)return;
      resultIsStale=true;
      submittedResult.hidden=true;
      document.getElementById('result-title').textContent='2. Packing result needs an update';
      for(const panel of document.querySelectorAll('[data-submitted-result]'))panel.hidden=true;
      for(const button of submittedResult.querySelectorAll('.export-form button'))button.disabled=true;
      draftNotice.hidden=false;
      document.getElementById('draft-result-status').textContent='Inputs changed. The previous packing result is hidden. Pack again to update the plan, preview and exports.';
    };

    const watchedInputs='#cargo-rows :is(input,select), #container-selector, #custom-profile :is(input,select), [id^="allowance-"]:is(input,select), #allowances-enabled, #allocation-enabled, #allocation-rows :is(input,select), :is(input,select)[form="cargo-form"]';
    for(const type of ['input','change']){
      document.querySelector('.entry-panel').addEventListener(type,event=>{
        if(event.target.matches(watchedInputs))markDraftChanged();
      });
    }
    const rowChanges=new MutationObserver(markDraftChanged);
    for(const rows of [rowBody,document.getElementById('allocation-rows')]){
      rowChanges.observe(rows,{childList:true});
    }
    for(const form of submittedResult.querySelectorAll('.export-form')){
      form.addEventListener('submit',event=>{if(resultIsStale)event.preventDefault();},true);
    }
  }
