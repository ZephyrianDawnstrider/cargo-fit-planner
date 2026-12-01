(() => {
  'use strict';
  const draftKey = 'cargo-fit-single-draft-v1';
  const copyKey = 'cargo-fit-multi-copy-v1';
  const multiKey = 'cargo-fit-multi-draft-v2';
  const legacyMultiKey = 'cargo-fit-multi-draft-v1';
  const maxBytes = 262144;
  const byteLength = value => new TextEncoder().encode(value).length;
  const read = key => {
    try { return sessionStorage.getItem(key); } catch (_) { return null; }
  };
  const write = (key, value, limit = maxBytes) => {
    if (byteLength(value) > limit) throw new Error('This cargo list is too large to carry between planners.');
    try { sessionStorage.setItem(key, value); }
    catch (_) { throw new Error('This browser could not save a cargo draft in this tab. Your current list is unchanged.'); }
  };
  const params = new URLSearchParams(window.location.search);
  const copyButton = document.getElementById('copy-cargo-to-multi');
  if (copyButton) {
    const feedback = document.getElementById('planner-draft-feedback');
    function saveDraft() {
      const rows = [...rowBody.rows].map(row => Object.fromEntries(columns.map(field => {
        const el = row.querySelector(`[data-field="${field}"]`);
        return [field, booleanColumns.includes(field) ? String(el.checked) : el.value];
      })));
      write(draftKey, JSON.stringify({rows, mode: sourceMode.value, unit: dimensionUnit.value, csv: csvEditor.value,
        selectedCsv:sourceMode.value==='csv'&&activeCsv!==csvEditor.value?activeCsv:undefined,
        road:{cap:roadCap.value,reference:roadRef.value,reconfirm:restoredRoadCap}}));
    }
    copyButton.addEventListener('click', () => {
      feedback.textContent = '';
      try {
        const manifest = packingCsv();
        if (!manifest.trim()) throw new Error('Add cargo or load a CSV before copying.');
        saveDraft();
        write(copyKey, manifest);
        window.location.assign(copyButton.dataset.destination);
      } catch (error) {
        feedback.textContent = error.message;
      }
    });
    for (const link of document.querySelectorAll('[data-preserve-single-draft]')) {
      link.addEventListener('click', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        try { saveDraft(); }
        catch (error) { event.preventDefault(); feedback.textContent = error.message; }
      });
    }
    if (params.get('restore') === 'single' && !document.getElementById('submitted-result')) {
      const raw = read(draftKey);
      if (!raw) return;
      try {
        const draft = JSON.parse(raw);
        if (!Array.isArray(draft.rows) || draft.rows.length > 100 ||
            !['mm','cm','m'].includes(draft.unit) || !['csv','manual'].includes(draft.mode) ||
            typeof draft.csv !== 'string' || !draft.rows.every(row => row &&
              columns.every(field => typeof row[field] === 'string' || (field === 'hs_code' && row[field] === undefined)))) return;
        renderDimensionUnit(draft.unit);
        setManualRows(draft.rows);
        csvEditor.value = draft.csv;
        if (draft.mode === 'csv') setCsvMode('Your single-container CSV draft was restored.',
          typeof draft.selectedCsv==='string'?draft.selectedCsv:draft.csv);
        const road=draft.road;
        const hasRoad=road&&typeof road.cap==='string'&&typeof road.reference==='string'&&(road.cap||road.reference||road.reconfirm===true);
        if(hasRoad)restoreRoadDraft(road.cap,road.reference);
        feedback.textContent = hasRoad
          ? 'Single-container draft restored. Confirm or remove the road cap before packing.'
          : 'Your single-container cargo draft was restored. Plan again to get results.';
      } catch (_) { feedback.textContent = 'This tab could not restore the saved cargo draft.'; }
    }
    return;
  }
  const target = document.getElementById('multi-copy-csv');
  const feedback = document.getElementById('planner-draft-feedback');
  if (!target || !feedback) return;
  const returnLinks = document.querySelectorAll('[data-preserve-multi-draft]');
  const fields = document.getElementById('multi-plan-form')?.elements;
  const equipment = fields?.namedItem('container_id');
  const maxContainers = fields?.namedItem('max_containers');
  const watcher = fields?.namedItem('packing_watch');
  const shipmentMode = fields?.namedItem('mix_cost_scope');
  const validShipmentMode = value => ['road','sea','both'].includes(value);
  function readMultiDraft() {
    const raw = read(multiKey);
    if (raw !== null) {
      try {
        const saved = JSON.parse(raw);
        if (saved && typeof saved.manifest === 'string' && byteLength(saved.manifest) <= maxBytes) return saved;
      } catch (_) { /* an invalid saved value is not restored */ }
    }
    const legacy = read(legacyMultiKey);
    return legacy !== null && byteLength(legacy) <= maxBytes ? {manifest:legacy} : null;
  }
  function restoreSettings(saved) {
    if (equipment && [...equipment.options].some(option => option.value === saved.containerId)) equipment.value = saved.containerId;
    if (maxContainers && typeof saved.maxContainers === 'string' &&
        (saved.maxContainers === '' || Number.isFinite(Number(saved.maxContainers)))) maxContainers.value = saved.maxContainers;
    if (watcher && typeof saved.watch === 'boolean') watcher.checked = saved.watch;
    // The lane UI reads the restored radio group when its script starts below this one.
    if (shipmentMode && validShipmentMode(saved.shipmentMode)) shipmentMode.value = saved.shipmentMode;
  }
  if (params.get('demo') !== 'loading') for (const returnLink of returnLinks) {
    returnLink.addEventListener('click', event => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      try {
        if (byteLength(target.value) > maxBytes) throw new Error('This cargo list is too large to carry between planners.');
        write(multiKey, JSON.stringify({manifest:target.value, containerId:equipment?.value,
          maxContainers:maxContainers?.value, watch:watcher?.checked,
          shipmentMode:validShipmentMode(shipmentMode?.value) ? shipmentMode.value : undefined}), maxBytes * 6 + 1024);
      }
      catch (error) { event.preventDefault(); feedback.textContent = error.message; }
    });
  }
  const copying = params.get('from') === 'single';
  const restoring = params.get('restore') === 'multi';
  if ((!copying && !restoring) || document.getElementById('multi-submitted-result')) return;
  const saved = readMultiDraft();
  const manifest = copying ? read(copyKey) : saved?.manifest ?? null;
  if (manifest !== null && byteLength(manifest) <= maxBytes) {
    const savedMulti = copying ? saved?.manifest ?? null : null;
    if (savedMulti !== null && savedMulti !== manifest && byteLength(savedMulti) <= maxBytes &&
        !window.confirm('Replace the saved multi-container cargo list with cargo copied from the single-container planner? Choose Cancel to keep your saved list.')) {
      target.value = savedMulti;
      restoreSettings(saved);
      target.dispatchEvent(new Event('input', {bubbles: true}));
      feedback.textContent = 'Copy canceled. Your saved multi-container cargo list was kept.';
      return;
    }
    target.value = manifest;
    if (restoring && !copying) restoreSettings(saved);
    target.dispatchEvent(new Event('input', {bubbles: true}));
    feedback.textContent = copying
      ? 'Cargo copied from the single-container planner. Select Plan containers to get an automatic plan. Only the cargo list was copied, not the road cap or other settings.'
      : 'Your multi-container draft was restored. Review measured dimensions, allowances, shipment details and quote before planning; those fields were not saved.';
  } else if (copying) {
    target.value = '';
    feedback.textContent = 'No copied cargo is available in this tab. Paste your cargo CSV or return to the single-container planner.';
  }
})();
