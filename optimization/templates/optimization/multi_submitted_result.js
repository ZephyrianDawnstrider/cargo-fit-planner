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
