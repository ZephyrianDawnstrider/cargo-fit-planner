(() => {
  'use strict';
  const draftKey = 'cargo-fit-single-draft-v1';
  const copyKey = 'cargo-fit-multi-copy-v1';
  const multiKey = 'cargo-fit-multi-draft-v1';
  const maxBytes = 262144;
  const byteLength = value => new TextEncoder().encode(value).length;
  const read = key => {
    try { return sessionStorage.getItem(key); } catch (_) { return null; }
  };
  const write = (key, value) => {
    if (byteLength(value) > maxBytes) throw new Error('This cargo list is too large to carry between planners.');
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
      write(draftKey, JSON.stringify({rows, mode: sourceMode.value, unit: dimensionUnit.value, csv: csvEditor.value}));
    }
    copyButton.addEventListener('click', () => {
      feedback.textContent = '';
      try {
        const manifest = sourceMode.value === 'csv' ? csvEditor.value : manualCsv();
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
              columns.every(field => typeof row[field] === 'string'))) return;
        dimensionUnit.value = draft.unit;
        dimensionUnit.dataset.previous = draft.unit;
        setManualRows(draft.rows);
        csvEditor.value = draft.csv;
        if (draft.mode === 'csv') setCsvMode('Your single-container CSV draft was restored.');
        feedback.textContent = 'Your single-container cargo draft was restored. Plan again to get results.';
      } catch (_) { feedback.textContent = 'This tab could not restore the saved cargo draft.'; }
    }
    return;
  }
  const target = document.getElementById('multi-copy-csv');
  const feedback = document.getElementById('planner-draft-feedback');
  if (!target || !feedback) return;
  const returnLink = document.querySelector('[data-preserve-multi-draft]');
  if (returnLink && params.get('demo') !== 'loading') {
    returnLink.addEventListener('click', event => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      try { write(multiKey, target.value); }
      catch (error) { event.preventDefault(); feedback.textContent = error.message; }
    });
  }
  const copying = params.get('from') === 'single';
  const restoring = params.get('restore') === 'multi';
  if ((!copying && !restoring) || document.getElementById('multi-submitted-result')) return;
  const manifest = read(copying ? copyKey : multiKey);
  if (manifest !== null && byteLength(manifest) <= maxBytes) {
    const savedMulti = copying ? read(multiKey) : null;
    if (savedMulti !== null && savedMulti !== manifest && byteLength(savedMulti) <= maxBytes &&
        !window.confirm('Replace the saved multi-container cargo list with cargo copied from the single-container planner? Choose Cancel to keep your saved list.')) {
      target.value = savedMulti;
      target.dispatchEvent(new Event('input', {bubbles: true}));
      feedback.textContent = 'Copy canceled. Your saved multi-container cargo list was kept.';
      return;
    }
    target.value = manifest;
    target.dispatchEvent(new Event('input', {bubbles: true}));
    feedback.textContent = copying
      ? 'Cargo copied from the single-container planner. Choose equipment and settings, then select Plan containers. Only the cargo list was copied.'
      : 'Your multi-container cargo draft was restored. Choose settings and plan again for results.';
  } else if (copying) {
    target.value = '';
    feedback.textContent = 'No copied cargo is available in this tab. Paste your cargo CSV or return to the single-container planner.';
  }
})();
