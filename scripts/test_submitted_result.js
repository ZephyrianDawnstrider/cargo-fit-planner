const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../optimization/templates/optimization/submitted_result.js'), 'utf8');
function harness({packed = true} = {}) {
  const entry = new Map(), observed = new Map(), forms = [new Map(), new Map()];
  const buttons = [{disabled: false}, {disabled: false}];
  const snapshot = {
    hidden: false,
    querySelectorAll: selector => selector === '.export-form button'
      ? buttons : forms.map(f => ({addEventListener: (type, fn) => f.set(type, fn)})),
  };
  const notice = {hidden: true}, status = {}, title = {}, rowBody = {}, allocations = {};
  const panels = [{hidden: false}, {hidden: false}];
  const sandbox = {
    markDraftChanged: () => {}, rowBody,
    document: {
      getElementById: id => ({
        'submitted-result': packed ? snapshot : null, 'draft-result-notice': notice,
        'draft-result-status': status, 'result-title': title, 'allocation-rows': allocations,
      })[id],
      querySelector: () => ({addEventListener: (type, fn) => entry.set(type, fn)}),
      querySelectorAll: () => panels,
    },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(target, options) {
        assert.deepEqual({...options}, {childList: true});
        observed.set(target, this.callback);
      }
    },
  };
  vm.runInNewContext(source, sandbox);
  const edit = (type, selector) => entry.get(type)({target: {matches: union => union.includes(selector)}});
  const exportPrevented = () => forms.map(form => {
    let prevented = false;
    form.get('submit')({preventDefault: () => {prevented = true;}});
    return prevented;
  });
  function assertStale() {
    assert.equal(notice.hidden, false);
    assert.match(status.textContent, /Inputs changed.*Pack again/);
    assert.match(title.textContent, /needs an update/);
    assert.equal(snapshot.hidden, true);
    assert.deepEqual(panels.map(p => p.hidden), [true, true]);
    assert.deepEqual(buttons.map(b => b.disabled), [true, true]);
    assert.deepEqual(exportPrevented(), [true, true]);
  }
  return {entry, observed, rowBody, allocations, notice, snapshot, edit, exportPrevented, assertStale, sandbox};
}

test('submitted result starts exportable; unrelated actions do not dirty it', () => {
  const page = harness();
  page.edit('input', '#scene-zoom');
  page.edit('change', '#dimension-unit');
  assert.deepEqual(page.exportPrevented(), [false, false]);
  assert.equal(page.snapshot.hidden, false);
  assert.equal(page.notice.hidden, true);
});

test('manifest, equipment, allowances, reservation and shipment inputs hide stale results', () => {
  for (const [type, selector] of [
    ['input', '#cargo-rows :is(input,select)'], ['change', '#container-selector'],
    ['input', '#custom-profile :is(input,select)'], ['change', '#allowances-enabled'],
    ['input', '[id^="allowance-"]:is(input,select)'], ['change', '#allocation-enabled'],
    ['input', '#allocation-rows :is(input,select)'], ['input', ':is(input,select)[form="cargo-form"]'],
  ]) {
    const page = harness();
    page.edit(type, selector);
    page.assertStale();
  }
});

test('row-list changes and completed CSV edits also dirty the result', () => {
  for (const field of ['rowBody', 'allocations', 'csv']) {
    const page = harness();
    if (field === 'csv') page.sandbox.markDraftChanged();
    else page.observed.get(page[field])();
    page.assertStale();
  }
});

test('failed/local-invalid repack never re-enables actions; failed POST has no result guard', () => {
  const page = harness();
  page.edit('input', '#cargo-rows :is(input,select)');
  page.edit('input', '#cargo-rows :is(input,select)');
  page.assertStale();
  const failed = harness({packed: false});
  failed.sandbox.markDraftChanged();
  assert.equal(failed.entry.size, 0);
  assert.equal(failed.notice.hidden, true);
  assert.deepEqual(harness().exportPrevented(), [false, false]);
});
