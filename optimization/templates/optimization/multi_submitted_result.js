(() => {
  'use strict';
  const form = document.getElementById('multi-plan-form');
  const result = document.getElementById('multi-submitted-result');
  const notice = document.getElementById('multi-draft-notice');
  const exportForms = result.querySelectorAll('.exports form');
  let needsRepack = false;

  function invalidate(event) {
    if (needsRepack || !event.target.matches('textarea[name], select[name], input[name]:not([type=hidden])')) return;
    needsRepack = true;
    // Stop any animation and remove all plans, coordinates and exports from view.
    for (const pause of result.querySelectorAll('[data-pause]')) if (!pause.disabled) pause.click();
    for (const button of result.querySelectorAll('.exports button')) button.disabled = true;
    result.hidden = true;
    notice.hidden = false;
    document.getElementById('multi-draft-status').textContent =
      'Inputs changed. The previous packing plan is hidden. Repack to update placements, the loading preview and exports.';
  }

  form.addEventListener('input', invalidate);
  form.addEventListener('change', invalidate);
  for (const exportForm of exportForms) {
    exportForm.addEventListener('submit', event => {
      if (needsRepack) event.preventDefault();
    }, true);
  }
})();

(() => {
  'use strict';
  const compare = document.getElementById('multi-size-compare');
  if (!compare || !globalThis.crypto?.subtle) return;
  const form = document.getElementById('multi-plan-form');
  const size = form.elements.namedItem('container_id');
  const target = document.getElementById('multi-size-target');
  const button = document.getElementById('multi-size-run');
  const status = document.getElementById('multi-size-status');
  const baseline = document.getElementById('multi-size-baseline');
  const summary = document.getElementById('multi-size-baseline-summary');
  const summaryData = document.getElementById('multi-size-metrics').dataset;
  const storageKey = 'cargo-fit.multi-size-compare.v1';
  const initialSize = size.value;
  // Use the rendered submitted form snapshot, never retaining cargo or references in storage.
  function workload() {
    return JSON.stringify(Array.from(new FormData(form)).filter(([name]) =>
      name !== 'csrfmiddlewaretoken' && name !== 'container_id'));
  }
  const initialWorkload = workload();
  async function fingerprint(salt, fields) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(salt + fields));
    return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('');
  }
  function render(data) {
    summary.textContent = `${data.equipment} · ${data.used} candidate containers · ${data.placed} units in layouts · ${data.remaining} remaining · ${data.weight} kg / ${data.volume} m³ in candidate layouts`;
    baseline.hidden = false;
  }
  let pending;
  try {
    pending = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
    sessionStorage.removeItem(storageKey);
    compare.hidden = false;
  } catch (_) { return; }
  let dirty = false;
  let switchingSize = false;
  let comparing = false;
  function onEdit(event) {
    if (!event.target.matches('textarea[name], select[name], input[name]:not([type=hidden])')) return;
    dirty = true;
    baseline.hidden = true;
    compare.hidden = true;
    if (!switchingSize) {
      try { sessionStorage.removeItem(storageKey); } catch (_) { /* storage unavailable */ }
    }
  }
  form.addEventListener('input', onEdit);
  form.addEventListener('change', onEdit);
  if (pending?.target === initialSize && pending?.source !== initialSize && pending.summary) {
    fingerprint(pending.salt, initialWorkload).then(hash => {
      if (!dirty && hash === pending.hash) render(pending.summary);
    }).catch(() => {});
  }
  button.addEventListener('click', async () => {
    if (comparing || dirty || !target.value || size.value !== initialSize || workload() !== initialWorkload || !form.reportValidity()) return;
    // Keep keyboard focus during async preparation, including if it fails.
    comparing = true;
    button.setAttribute('aria-disabled', 'true');
    status.textContent = 'Preparing comparison…';
    const nextSize = target.value;
    try {
      const salt = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
      const hash = await fingerprint(salt, initialWorkload);
      if (dirty || workload() !== initialWorkload || size.value !== initialSize || nextSize !== target.value) return;
      const fields = ['equipment', 'used', 'placed', 'remaining', 'weight', 'volume'];
      const old = Object.fromEntries(fields.map(field => [field, summaryData[field]]));
      sessionStorage.setItem(storageKey, JSON.stringify({salt, hash, source: initialSize, target: nextSize, summary: old}));
      size.value = nextSize;
      // Reuse the existing stale-result guard; its event listener runs before ours.
      switchingSize = true;
      size.dispatchEvent(new Event('change', {bubbles: true}));
      switchingSize = false;
      render(old);
      form.requestSubmit();
    } catch (_) {
      status.textContent = 'This tab could not keep the previous summary. You can still choose a size and repack normally.';
    } finally {
      comparing = false;
      button.removeAttribute('aria-disabled');
    }
  });
})();
